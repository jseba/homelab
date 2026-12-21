"""Validate Flux keyless GCP WIF OCIRepository, Wave 1-4 DAG acyclicity, and Layer-0/Layer-1 isolation."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
FLUX_DIR = ROOT / "k8s/bootstrap/flux-system"
ARGOCD_DIR = ROOT / "k8s/bootstrap/argocd"
TOFU_GCP = ROOT / "tofu/gcp"

EXPECTED_WIF_AUDIENCE = (
    "//iam.googleapis.com/projects/194267936710/"
    "locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes"
)
EXPECTED_OCI_URL = (
    "oci://us-central1-docker.pkg.dev/project-1ddac4e9-eb29-4bf1-b5b/"
    "kosmos-gitops/homelab-manifests"
)
LAYER0_NAMESPACES = {
    "flux-system",
    "argocd",
    "kube-system",
    "openbao",
    "openbao-admin",
    "external-secrets",
    "cert-manager",
    "trust-manager",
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
    def test_tofu_gcp_federates_flux_source_controller_readonly_on_kosmos_gitops(self):
        fed_text = (TOFU_GCP / "federation.tf").read_text(encoding="utf-8")
        self.assertIn(
            'flux_source_controller = "system:serviceaccount:flux-system:source-controller"',
            fed_text,
        )
        self.assertIn("local.subjects.flux_source_controller,", fed_text)

        oci_text = (TOFU_GCP / "gitops-oci.tf").read_text(encoding="utf-8")
        self.assertIn('resource "google_artifact_registry_repository_iam_member" "gitops_flux_source_controller_reader"', oci_text)
        self.assertIn('role       = "roles/artifactregistry.reader"', oci_text)
        self.assertIn("member     = local.principals.flux_source_controller", oci_text)

    def test_flux_controllers_are_minimal_digest_pinned_hardened_and_wif_wired(self):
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

        # source-controller mounts projected GCP WIF token and non-secret credential config matching audience.
        sc_pod = deployments["source-controller"]["spec"]["template"]["spec"]
        sc_env = {e["name"]: e.get("value") for e in sc_pod["containers"][0]["env"]}
        self.assertEqual(
            sc_env["GOOGLE_APPLICATION_CREDENTIALS"],
            "/var/run/secrets/google-wif/credential-configuration.json",
        )
        vols = {v["name"]: v for v in sc_pod["volumes"]}
        token_src = vols["google-token"]["projected"]["sources"][0]["serviceAccountToken"]
        self.assertEqual(token_src["audience"], EXPECTED_WIF_AUDIENCE)

        wif_cm = yq_docs(FLUX_DIR / "gcp-wif.yaml")[0]
        wif_cfg = json.loads(wif_cm["data"]["credential-configuration.json"])
        self.assertEqual(wif_cfg["type"], "external_account")
        self.assertEqual(wif_cfg["audience"], EXPECTED_WIF_AUDIENCE)
        self.assertEqual(wif_cfg["credential_source"]["file"], "/var/run/secrets/google/token")
        self.assertNotIn("service_account_impersonation_url", wif_cfg)

    def test_flux_network_policies_default_deny_and_scope_world_egress_to_source_controller(self):
        docs = yq_docs(FLUX_DIR / "network-policy.yaml")
        nps = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "NetworkPolicy"}
        cnps = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "CiliumNetworkPolicy"}

        self.assertEqual(nps["flux-default-deny"]["spec"]["podSelector"], {})
        self.assertEqual(nps["flux-default-deny"]["spec"]["ingress"], [])
        self.assertEqual(nps["flux-default-deny"]["spec"]["egress"], [])

        gar_cnp = cnps["flux-source-controller-gar-egress"]
        self.assertEqual(gar_cnp["spec"]["endpointSelector"]["matchLabels"], {"app": "source-controller"})
        self.assertEqual(gar_cnp["spec"]["egress"][0]["toEntities"], ["world"])
        self.assertEqual(gar_cnp["spec"]["egress"][0]["toPorts"][0]["ports"][0]["port"], "443")

        api_cnp = cnps["flux-kube-apiserver-egress"]
        self.assertEqual(api_cnp["spec"]["egress"][0]["toEntities"], ["kube-apiserver"])

    def test_oci_repository_uses_pod_level_gcp_provider_without_secret_ref_or_sa_name(self):
        docs = yq_docs(FLUX_DIR / "oci-repository.yaml")
        self.assertEqual(len(docs), 1)
        oci = docs[0]
        self.assertEqual(oci["apiVersion"], "source.toolkit.fluxcd.io/v1")
        self.assertEqual(oci["kind"], "OCIRepository")
        self.assertEqual(oci["metadata"]["name"], "homelab-manifests")
        spec = oci["spec"]
        self.assertEqual(spec["provider"], "gcp")
        self.assertEqual(spec["url"], EXPECTED_OCI_URL)
        self.assertEqual(spec["ref"], {"tag": "main"})
        # Critical Agent Note: omit secretRef and serviceAccountName when using pod-level WIF.
        self.assertNotIn("secretRef", spec)
        self.assertNotIn("serviceAccountName", spec)

    def test_flux_wave_dag_is_acyclic_ordered_and_scoped_strictly_to_k8s_bootstrap(self):
        docs = yq_docs(FLUX_DIR / "waves.yaml")
        ks = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "Kustomization"}
        expected_order = [
            "bootstrap-secrets-tls-operators",
            "bootstrap-trust-manager",
            "bootstrap-secrets-tls",
            "bootstrap-piraeus-operator",
            "bootstrap-piraeus",
            "bootstrap-core-runtime",
            "bootstrap-operators",
            "bootstrap-operators-argocd",
        ]
        self.assertEqual(list(ks.keys()), expected_order)

        # Verify topological DAG acyclicity via Kahn's algorithm and exact linear wave dependencies.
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

        # Verify zero cycles (every node resolves in topological sort).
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
        # Verify ESO GCRAccessToken + ExternalSecret for Argo CD OCI pull matches WIF audience & GAR URL.
        oci_docs = yq_docs(ARGOCD_DIR / "secrets/repo-oci.yaml")
        gen = next(d for d in oci_docs if d.get("kind") == "GCRAccessToken")
        es = next(d for d in oci_docs if d.get("kind") == "ExternalSecret")
        wif = gen["spec"]["auth"]["workloadIdentityFederation"]
        self.assertEqual(wif["audience"], EXPECTED_WIF_AUDIENCE)
        self.assertEqual(wif["serviceAccountRef"]["audiences"], [EXPECTED_WIF_AUDIENCE])
        self.assertEqual(
            wif["gcpServiceAccountEmail"],
            "kosmos-argocd-gar-reader@project-1ddac4e9-eb29-4bf1-b5b.iam.gserviceaccount.com",
        )
        self.assertEqual(es["spec"]["target"]["template"]["data"]["type"], "oci")
        self.assertEqual(es["spec"]["target"]["template"]["data"]["url"], EXPECTED_OCI_URL)

        # Verify default AppProject is locked empty.
        default_proj = yq_docs(ARGOCD_DIR / "projects/default.yaml")[0]
        self.assertEqual(default_proj["spec"]["sourceRepos"], [])
        self.assertEqual(default_proj["spec"]["destinations"], [])

        # Verify core-services AppProject explicitly denies EVERY Layer-0 namespace.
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

        # Verify every root Argo CD Application targets k8s/apps/ (never k8s/bootstrap/) and uses OCI URL.
        apps = yq_docs(ARGOCD_DIR / "applications/k8s-apps.yaml")
        self.assertEqual(len(apps), 6)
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
            ROOT / "k8s/bootstrap/waves/wave1-trust-manager",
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
