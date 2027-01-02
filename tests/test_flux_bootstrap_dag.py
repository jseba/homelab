"""Validate Flux keyless AWS IRSA OCIRepository, Cosign verification, Wave 1-4 DAG acyclicity, and Layer-0/Layer-1 isolation."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
FLUX_DIR = ROOT / "k8s/bootstrap/flux-system"
ARGOCD_DIR = ROOT / "k8s/bootstrap/argocd"
TOFU_AWS_ADMIN = ROOT / "tofu/aws-admin"

EXPECTED_OCI_URL = (
    "oci://530259686333.dkr.ecr.us-west-2.amazonaws.com/"
    "sebalabs/gitops-manifests"
)
EXPECTED_FLUX_ROLE_ARN = (
    "arn:aws:iam::530259686333:role/sebalabs-k8s-flux-source-controller"
)
LAYER0_NAMESPACES = {
    "flux-system",
    "argocd",
    "kube-system",
    "openbao",
    "openbao-admin",
    "external-secrets",
    "cert-manager",
    "piraeus-datastore",
    "cluster-secrets",
    "workload-gateway",
    "cnpg-system",
    "kured",
}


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


class FluxBootstrapDagAndBoundaryTests(unittest.TestCase):
    def test_tofu_aws_federates_flux_source_controller_readonly_on_gitops_manifests(self):
        oidc_text = (TOFU_AWS_ADMIN / "oidc.tf").read_text(encoding="utf-8")
        self.assertIn(
            'flux_source_controller = "system:serviceaccount:flux-system:source-controller"',
            oidc_text,
        )

        ecr_text = (TOFU_AWS_ADMIN / "ecr.tf").read_text(encoding="utf-8")
        self.assertIn('name               = "sebalabs-k8s-flux-source-controller"', ecr_text)
        self.assertIn("local.k8s_subjects.flux_source_controller", ecr_text)
        self.assertIn('"ecr:BatchGetImage"', ecr_text)
        self.assertIn('"ecr:GetDownloadUrlForLayer"', ecr_text)

    def test_flux_controllers_are_minimal_digest_pinned_hardened_and_irsa_wired(self):
        docs = yq_docs(FLUX_DIR / "controllers.yaml")
        deployments = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "Deployment"}
        self.assertEqual(set(deployments.keys()), {"source-controller", "kustomize-controller"})

        total_mem_mi = 0
        for name, dep in deployments.items():
            pod_spec = dep["spec"]["template"]["spec"]
            self.assertIs(pod_spec["securityContext"]["runAsNonRoot"], True)
            self.assertEqual(pod_spec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
            c = pod_spec["containers"][0]
            self.assertIn("@sha256:", c["image"], f"{name} must be digest-pinned")
            self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])
            mem_req = c["resources"]["requests"]["memory"]
            self.assertTrue(mem_req.endswith("Mi"))
            total_mem_mi += int(mem_req[:-2])

        self.assertLessEqual(total_mem_mi, 128, "Flux minimal controllers should stay <= 128Mi requested RAM")

        # source-controller mounts projected AWS STS token and IRSA env vars (zero GCP WIF).
        sc_pod = deployments["source-controller"]["spec"]["template"]["spec"]
        sc_env = {e["name"]: e.get("value") for e in sc_pod["containers"][0]["env"]}
        self.assertEqual(sc_env["AWS_REGION"], "us-west-2")
        self.assertEqual(sc_env["AWS_ROLE_ARN"], EXPECTED_FLUX_ROLE_ARN)
        self.assertEqual(sc_env["AWS_WEB_IDENTITY_TOKEN_FILE"], "/var/run/secrets/aws/token")
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", sc_env)
        vols = {v["name"]: v for v in sc_pod["volumes"]}
        token_src = vols["aws-token"]["projected"]["sources"][0]["serviceAccountToken"]
        self.assertEqual(token_src["audience"], "sts.amazonaws.com")
        self.assertFalse((FLUX_DIR / "gcp-wif.yaml").exists())

    def test_flux_network_policies_default_deny_and_scope_world_egress_to_source_controller(self):
        docs = yq_docs(FLUX_DIR / "network-policy.yaml")
        nps = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "NetworkPolicy"}
        cnps = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "CiliumNetworkPolicy"}

        self.assertEqual(nps["flux-default-deny"]["spec"]["podSelector"], {})
        self.assertEqual(nps["flux-default-deny"]["spec"]["ingress"], [])
        self.assertEqual(nps["flux-default-deny"]["spec"]["egress"], [])

        ecr_cnp = cnps["flux-source-controller-ecr-egress"]
        self.assertEqual(ecr_cnp["spec"]["endpointSelector"]["matchLabels"], {"app": "source-controller"})
        self.assertEqual(ecr_cnp["spec"]["egress"][0]["toEntities"], ["world"])
        self.assertEqual(ecr_cnp["spec"]["egress"][0]["toPorts"][0]["ports"][0]["port"], "443")

        api_cnp = cnps["flux-kube-apiserver-egress"]
        self.assertEqual(api_cnp["spec"]["egress"][0]["toEntities"], ["kube-apiserver"])

    def test_oci_repository_uses_pod_level_aws_provider_and_kms_cosign_verification(self):
        docs = yq_docs(FLUX_DIR / "oci-repository.yaml")
        self.assertEqual(len(docs), 1)
        oci = docs[0]
        self.assertEqual(oci["apiVersion"], "source.toolkit.fluxcd.io/v1")
        self.assertEqual(oci["kind"], "OCIRepository")
        self.assertEqual(oci["metadata"]["name"], "homelab-manifests")
        spec = oci["spec"]
        self.assertEqual(spec["provider"], "aws")
        self.assertEqual(spec["url"], EXPECTED_OCI_URL)
        self.assertEqual(spec["ref"], {"tag": "main"})
        self.assertNotIn("secretRef", spec)
        self.assertNotIn("serviceAccountName", spec)

        verify = spec["verify"]
        self.assertEqual(verify["provider"], "cosign")
        self.assertEqual(verify["secretRef"], {"name": "gitops-cosign-public-key"})
        self.assertNotIn("matchOIDCIdentity", verify)

        pub_docs = yq_docs(FLUX_DIR / "cosign-public-key.yaml")
        self.assertEqual(len(pub_docs), 1)
        pub = pub_docs[0]
        self.assertEqual(pub["kind"], "Secret")
        self.assertEqual(pub["metadata"]["name"], "gitops-cosign-public-key")
        self.assertEqual(pub["metadata"]["namespace"], "flux-system")
        pem = pub["stringData"]["cosign.pub"]
        self.assertIn("-----BEGIN PUBLIC KEY-----", pem)
        self.assertNotIn("PRIVATE KEY", pem)

    def test_flux_wave_dag_is_acyclic_ordered_and_scoped_strictly_to_k8s_bootstrap(self):
        docs = yq_docs(FLUX_DIR / "waves.yaml")
        ks = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "Kustomization"}
        expected_order = [
            "bootstrap-secrets-tls-operators",
            "bootstrap-secrets-tls",
            "bootstrap-piraeus-operator",
            "bootstrap-piraeus",
            "bootstrap-core-runtime",
            "bootstrap-operators",
            "bootstrap-operators-argocd",
        ]
        self.assertEqual(list(ks.keys()), expected_order)

        deps_map: dict[str, list[str]] = {}
        for name, doc in ks.items():
            spec = doc["spec"]
            self.assertEqual(doc["apiVersion"], "kustomize.toolkit.fluxcd.io/v1")
            self.assertIs(spec["prune"], True)
            self.assertIs(spec["wait"], True)
            self.assertEqual(spec["sourceRef"], {"kind": "OCIRepository", "name": "homelab-manifests"})
            self.assertTrue(
                spec["path"].startswith("./k8s/bootstrap/"),
                f"Flux wave {name} must stay within k8s/bootstrap/, got {spec['path']}",
            )
            rel_path = ROOT / spec["path"].removeprefix("./")
            self.assertTrue((rel_path / "kustomization.yaml").is_file(), f"missing kustomization in {rel_path}")
            self.assertGreater(len(spec.get("healthChecks") or []), 0, f"{name} missing healthChecks")
            deps = [d["name"] for d in (spec.get("dependsOn") or [])]
            for dep in deps:
                self.assertIn(dep, ks, f"{name} dependsOn unknown Kustomization {dep}")
            deps_map[name] = deps

        resolved: list[str] = []
        remaining = {k: set(v) for k, v in deps_map.items()}
        while remaining:
            ready = sorted(k for k, v in remaining.items() if not v)
            self.assertTrue(ready, f"cycle detected in Flux dependsOn DAG: {remaining}")
            for node in ready:
                resolved.append(node)
                del remaining[node]
                for v in remaining.values():
                    v.discard(node)
        self.assertEqual(resolved, expected_order)

    def test_argocd_handoff_isolates_layer0_namespaces_and_targets_k8s_apps_only(self):
        oci_docs = yq_docs(ARGOCD_DIR / "secrets/repo-oci.yaml")
        gen = next(d for d in oci_docs if d.get("kind") == "ECRAuthorizationToken")
        es = next(d for d in oci_docs if d.get("kind") == "ExternalSecret")
        self.assertEqual(gen["spec"]["region"], "us-west-2")
        self.assertEqual(gen["spec"]["auth"]["jwt"]["serviceAccountRef"], {"name": "eso-aws"})
        self.assertEqual(es["spec"]["target"]["template"]["data"]["type"], "oci")
        self.assertEqual(es["spec"]["target"]["template"]["data"]["url"], EXPECTED_OCI_URL)

        default_proj = yq_docs(ARGOCD_DIR / "projects/default.yaml")[0]
        self.assertEqual(default_proj["spec"]["sourceRepos"], [])
        self.assertEqual(default_proj["spec"]["destinations"], [])

        core_proj = yq_docs(ARGOCD_DIR / "projects/core-services.yaml")[0]
        self.assertEqual(core_proj["spec"]["sourceRepos"], [EXPECTED_OCI_URL])
        dests = core_proj["spec"]["destinations"]
        allowed_ns = {d["namespace"] for d in dests if not d["namespace"].startswith("!")}
        denied_ns = {d["namespace"][1:] for d in dests if d["namespace"].startswith("!")}

        self.assertEqual(allowed_ns & LAYER0_NAMESPACES, set(), "Argo CD must not target any Layer-0 namespace")
        self.assertTrue(
            LAYER0_NAMESPACES.issubset(denied_ns),
            f"core-services AppProject missing explicit denies for: {sorted(LAYER0_NAMESPACES - denied_ns)}",
        )

        apps = yq_docs(ARGOCD_DIR / "applications/k8s-apps.yaml")
        self.assertEqual(len(apps), 10)
        for app in apps:
            self.assertEqual(app["kind"], "Application")
            self.assertEqual(app["spec"]["project"], "core-services")
            self.assertEqual(app["spec"]["source"]["repoURL"], EXPECTED_OCI_URL)
            self.assertTrue(
                app["spec"]["source"]["path"].startswith("k8s/apps/"),
                f"Argo CD Application {app['metadata']['name']} must target k8s/apps/, got {app['spec']['source']['path']}",
            )
            self.assertNotIn(app["spec"]["destination"]["namespace"], LAYER0_NAMESPACES)

    @unittest.skipUnless(shutil.which("kubectl"), "kubectl not installed")
    def test_kustomize_builds_cleanly_for_flux_system_and_all_four_waves(self):
        targets = [
            FLUX_DIR,
            ROOT / "k8s/bootstrap/waves/wave1-secrets-tls-operators",
            ROOT / "k8s/bootstrap/waves/wave1-secrets-tls",
            ROOT / "k8s/bootstrap/waves/wave2-piraeus-operator",
            ROOT / "k8s/bootstrap/waves/wave2-piraeus",
            ROOT / "k8s/bootstrap/waves/wave3-core-runtime",
            ROOT / "k8s/bootstrap/waves/wave4-operators",
            ROOT / "k8s/bootstrap/waves/wave4-operators-argocd",
        ]
        for target in targets:
            with self.subTest(target=str(target.relative_to(ROOT))):
                res = subprocess.run(
                    ["kubectl", "kustomize", str(target)],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(res.returncode, 0, f"kubectl kustomize failed for {target}: {res.stderr}")
                self.assertTrue(res.stdout.strip(), f"empty kustomize render for {target}")

    def test_kured_gates_reboots_on_etcd_apiserver_and_piraeus_alerts(self):
        docs = yq_docs(ROOT / "k8s/bootstrap/kured/daemonset.yaml")
        ds = next(d for d in docs if d.get("kind") == "DaemonSet")
        cmd = set(ds["spec"]["template"]["spec"]["containers"][0]["command"])
        for required_flag in (
            "--reboot-sentinel=/proc/1/root/run/reboot-required",
            "--concurrency=1",
            "--prometheus-url=http://prometheus-stack-prometheus.monitoring.svc.cluster.local:9090",
            "--alert-filter-match-only",
            "--alert-filter-regexp=^(etcd|Etcd|KubeAPIServer|Piraeus|Linstor).*",
            "--alert-firing-only",
        ):
            self.assertIn(required_flag, cmd)


if __name__ == "__main__":
    unittest.main()
