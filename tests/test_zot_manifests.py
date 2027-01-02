"""Validate Project Zot OCI registry manifests and cluster trust-tier guardrail (ADR 0004 / LAB-160)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
ZOT_DIR = ROOT / "k8s/apps/zot"


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return [d for d in json.loads(res.stdout) if isinstance(d, dict)]


class ZotManifestTests(unittest.TestCase):
    def test_namespace_enforces_psa_restricted(self):
        docs = yq_docs(ZOT_DIR / "namespace.yaml")
        self.assertEqual(len(docs), 1)
        ns = docs[0]
        self.assertEqual(ns["kind"], "Namespace")
        self.assertEqual(ns["metadata"]["name"], "zot")
        labels = ns["metadata"]["labels"]
        self.assertEqual(labels["pod-security.kubernetes.io/enforce"], "restricted")
        self.assertEqual(labels["pod-security.kubernetes.io/audit"], "restricted")
        self.assertEqual(labels["pod-security.kubernetes.io/warn"], "restricted")

    def test_workload_is_rootless_digest_pinned_psa_restricted_and_piraeus_backed(self):
        docs = yq_docs(ZOT_DIR / "workload.yaml")
        sa = next(d for d in docs if d.get("kind") == "ServiceAccount")
        self.assertEqual(sa["metadata"]["name"], "zot")
        self.assertIs(sa["automountServiceAccountToken"], False)

        pvc = next(d for d in docs if d.get("kind") == "PersistentVolumeClaim")
        self.assertEqual(pvc["metadata"]["name"], "zot-data")
        self.assertEqual(pvc["spec"]["storageClassName"], "piraeus-replicated")
        self.assertEqual(pvc["spec"]["resources"]["requests"]["storage"], "100Gi")

        dep = next(d for d in docs if d.get("kind") == "Deployment")
        self.assertEqual(dep["spec"]["replicas"], 1)
        self.assertEqual(dep["spec"]["strategy"]["type"], "Recreate")
        pod = dep["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "zot")
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["runAsUser"], 65532)
        self.assertEqual(pod["securityContext"]["runAsGroup"], 65532)
        self.assertEqual(pod["securityContext"]["fsGroup"], 65532)
        self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

        for container in pod["initContainers"] + pod["containers"]:
            self.assertIn("@sha256:", container["image"], f"{container['name']} must be digest-pinned")
            sc = container["securityContext"]
            self.assertIs(sc["allowPrivilegeEscalation"], False)
            self.assertIs(sc["readOnlyRootFilesystem"], True)
            self.assertEqual(sc["capabilities"]["drop"], ["ALL"])

        zot_c = pod["containers"][0]
        self.assertIn("ghcr.io/project-zot/zot-linux-amd64:v2.1.24-nonroot@sha256:", zot_c["image"])
        self.assertEqual(zot_c["args"], ["serve", "/run/zot/config.json"])
        self.assertEqual(zot_c["resources"]["requests"]["memory"], "384Mi")
        self.assertEqual(zot_c["resources"]["limits"]["memory"], "2Gi")
        for probe_name in ("startupProbe", "readinessProbe", "livenessProbe"):
            self.assertEqual(zot_c[probe_name]["httpGet"]["path"], "/metrics")

    def test_zot_config_enforces_tri_modal_auth_cel_immutability_trivy_cosign_and_sync(self):
        docs = yq_docs(ZOT_DIR / "workload.yaml")
        cm = next(d for d in docs if d.get("kind") == "ConfigMap" and d["metadata"]["name"] == "zot-config")
        cfg = json.loads(cm["data"]["config.base.json"])

        # Storage: local HA PVC with dedupe, BoltDB, GC, and 3-tier retention (no S3 driver so Trivy works).
        st = cfg["storage"]
        self.assertEqual(st["rootDirectory"], "/var/lib/zot")
        self.assertIs(st["dedupe"], True)
        self.assertIs(st["remoteCache"], False)
        self.assertNotIn("storageDriver", st)
        self.assertIs(st["gc"], True)
        self.assertEqual(st["gcDelay"], "2h")
        self.assertEqual(st["gcInterval"], "24h")
        ret_by_repo = {p["repositories"][0]: p for p in st["retention"]["policies"]}
        self.assertEqual(set(ret_by_repo.keys()), {"production/**", "branches/**", "cache/**"})
        self.assertIs(ret_by_repo["production/**"]["deleteUntagged"], True)
        self.assertIs(ret_by_repo["branches/**"]["deleteUntagged"], True)
        self.assertIs(ret_by_repo["cache/**"]["deleteUntagged"], False)
        self.assertEqual(ret_by_repo["cache/**"]["keepUntagged"]["pulledWithin"], "720h")

        # Auth: htpasswd + Authentik OpenID + keyless K8s OIDC bearer (no bearer realm so Basic pulls work).
        http_cfg = cfg["http"]
        self.assertEqual(http_cfg["externalUrl"], "https://registry.apps.jseba.dev")
        self.assertEqual(http_cfg["compat"], ["docker2s2"])
        auth = http_cfg["auth"]
        self.assertEqual(auth["htpasswd"]["path"], "/run/secrets/htpasswd/htpasswd")
        self.assertIs(auth["apikey"], True)
        self.assertIs(auth["secureSession"], True)
        self.assertEqual(auth["openid"]["callbackAllowOrigins"], ["https://registry.apps.jseba.dev"])
        oidc_web = auth["openid"]["providers"]["oidc"]
        self.assertEqual(oidc_web["clientid"], "kosmos-zot")
        self.assertEqual(oidc_web["clientsecret"], "__ZOT_OIDC_CLIENT_SECRET__")
        self.assertEqual(oidc_web["issuer"], "https://sso.jseba-auth.dev/application/o/zot/")
        self.assertEqual(oidc_web["claimMapping"]["groups"], "groups")

        bearer = auth["bearer"]
        self.assertNotIn("realm", bearer)
        self.assertNotIn("service", bearer)
        self.assertEqual(len(bearer["oidc"]), 1)
        self.assertEqual(bearer["oidc"][0]["issuer"], "https://oidc.apps.jseba.dev")
        self.assertEqual(bearer["oidc"][0]["audiences"], ["zot"])
        self.assertEqual(bearer["oidc"][0]["claimMapping"]["username"], "claims.sub")

        # Access control: anonymous catalog disabled, metrics anonymous read, zero delete for CI, CEL immutability.
        ac = http_cfg["accessControl"]
        self.assertIs(ac["disableAnonymousCatalog"], True)
        self.assertEqual(ac["metrics"]["anonymousPolicy"], ["read"])
        self.assertEqual(ac["adminPolicy"]["groups"], ["zot-admins", "platform-admins"])

        prod_policies = ac["repositories"]["production/sebalabs/**"]["policies"]
        pub_pol = next(
            p
            for p in prod_policies
            if "system:serviceaccount:woodpecker-registry-publish:oci-publisher" in p.get("users", [])
        )
        self.assertEqual(pub_pol["actions"], ["read", "create", "update"])
        self.assertNotIn("delete", pub_pol["actions"])
        self.assertEqual(
            pub_pol["conditions"][0]["expression"],
            "req.action != 'update' || req.tag == 'main'",
        )

        # branches/sebalabs/** is locked read-only on Day 1.
        for pol in ac["repositories"]["branches/sebalabs/**"]["policies"]:
            self.assertEqual(pol["actions"], ["read"])
        for repo_cfg in ac["repositories"].values():
            self.assertNotIn("anonymousPolicy", repo_cfg)

        # Extensions: embedded Trivy CVE, UI, Cosign trust, metrics, and 6 on-demand pull-through caches.
        ext = cfg["extensions"]
        self.assertIs(ext["search"]["enable"], True)
        self.assertEqual(ext["search"]["cve"]["trivy"]["dbRepository"], "ghcr.io/aquasecurity/trivy-db")
        self.assertIs(ext["ui"]["enable"], True)
        self.assertIs(ext["trust"]["enable"], True)
        self.assertIs(ext["trust"]["cosign"], True)
        self.assertIs(ext["metrics"]["enable"], True)
        self.assertIs(ext["sync"]["enable"], True)

        dests = {
            reg["content"][0]["destination"]: reg
            for reg in ext["sync"]["registries"]
        }
        self.assertEqual(
            set(dests.keys()),
            {
                "/cache/docker.io",
                "/cache/ghcr.io",
                "/cache/gcr.io",
                "/cache/quay.io",
                "/cache/cgr.dev",
                "/cache/registry.k8s.io",
            },
        )
        for dest, reg in dests.items():
            self.assertIs(reg["onDemand"], True, dest)
            self.assertIs(reg["tlsVerify"], True, dest)
            self.assertEqual(reg["content"][0]["prefix"], "**", dest)
            self.assertIs(reg["content"][0]["stripPrefix"], False, dest)

    def test_cosign_public_key_configmap_contains_public_pem_only(self):
        docs = yq_docs(ZOT_DIR / "cosign-public-key.yaml")
        self.assertEqual(len(docs), 1)
        cm = docs[0]
        self.assertEqual(cm["kind"], "ConfigMap")
        self.assertEqual(cm["metadata"]["name"], "zot-cosign-pub")
        self.assertEqual(cm["metadata"]["namespace"], "zot")
        pem = cm["data"]["sebalabs-oci-cosign.pub"]
        self.assertIn("-----BEGIN PUBLIC KEY-----", pem)
        self.assertIn("-----END PUBLIC KEY-----", pem)
        self.assertNotIn("PRIVATE KEY", pem)
        self.assertNotIn("PENDING", pem)

    def test_secrets_scope_cross_namespace_mirror_to_zot_oci_pull_only(self):
        docs = yq_docs(ZOT_DIR / "secrets.yaml")
        role = next(d for d in docs if d.get("kind") == "Role" and d["metadata"]["name"] == "zot-oci-pull-reader")
        secret_rule = next(r for r in role["rules"] if "secrets" in r["resources"])
        self.assertEqual(secret_rule["resourceNames"], ["zot-oci-pull"])

        rb = next(d for d in docs if d.get("kind") == "RoleBinding" and d["metadata"]["name"] == "zot-oci-pull-reader")
        self.assertEqual(
            {(s["namespace"], s["name"]) for s in rb["subjects"]},
            {
                ("woodpecker", "eso-zot-pull-reader"),
                ("woodpecker-runs", "eso-zot-pull-reader"),
                ("woodpecker-gitops-publish", "eso-zot-pull-reader"),
                ("woodpecker-registry-publish", "eso-zot-pull-reader"),
                ("atlantis", "eso-zot-pull-reader"),
            },
        )

    def test_admission_guardrail_blocks_non_production_zot_tiers_outside_woodpecker_runs(self):
        docs = yq_docs(ZOT_DIR / "admission-guardrail.yaml")
        vap = next(d for d in docs if d.get("kind") == "ValidatingAdmissionPolicy")
        binding = next(d for d in docs if d.get("kind") == "ValidatingAdmissionPolicyBinding")

        self.assertEqual(vap["metadata"]["name"], "zot-production-tier-guardrail")
        self.assertEqual(vap["spec"]["failurePolicy"], "Fail")
        vars_by_name = {v["name"]: v["expression"] for v in vap["spec"]["variables"]}
        for field in ("containers", "initContainers", "ephemeralContainers"):
            self.assertIn(field, vars_by_name["allImages"])
        expr = vap["spec"]["validations"][0]["expression"]
        self.assertIn("registry.apps.jseba.dev/production/", expr)
        self.assertIn("registry.apps.jseba.dev/cache/", expr)
        self.assertNotIn("branches/", expr)

        self.assertEqual(binding["spec"]["policyName"], "zot-production-tier-guardrail")
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        ns_exprs = binding["spec"]["matchResources"]["namespaceSelector"]["matchExpressions"]
        self.assertEqual(
            ns_exprs,
            [{"key": "kubernetes.io/metadata.name", "operator": "NotIn", "values": ["woodpecker-runs"]}],
        )

    def test_httproute_network_and_monitoring_manifests(self):
        route = yq_docs(ZOT_DIR / "httproute.yaml")[0]
        self.assertEqual(
            route["spec"]["parentRefs"][0],
            {"name": "private-workloads", "namespace": "workload-gateway", "sectionName": "zot-https"},
        )
        self.assertEqual(route["spec"]["hostnames"], ["registry.apps.jseba.dev"])
        self.assertEqual(route["spec"]["rules"][0]["backendRefs"], [{"name": "zot", "port": 5000}])

        net_docs = yq_docs(ZOT_DIR / "network-policy.yaml")
        self.assertEqual({d["kind"] for d in net_docs}, {"NetworkPolicy", "CiliumNetworkPolicy"})

        mon_docs = yq_docs(ZOT_DIR / "monitoring.yaml")
        sm = next(d for d in mon_docs if d.get("kind") == "ServiceMonitor")
        self.assertEqual(sm["metadata"]["labels"]["release"], "prometheus-stack")
        self.assertEqual(sm["spec"]["endpoints"][0]["path"], "/metrics")

    @unittest.skipUnless(shutil.which("kubectl"), "kubectl not installed")
    def test_kustomize_renders_cleanly(self):
        res = subprocess.run(
            ["kubectl", "kustomize", str(ZOT_DIR)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.strip())


if __name__ == "__main__":
    unittest.main()
