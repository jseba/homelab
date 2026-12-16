"""Verify in-tree Cilium and Gateway API bootstrap manifests and render contracts."""
from pathlib import Path
import json
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
CILIUM_DIR = ROOT / "omni/cilium"
CILIUM_PATCHES = ROOT / "omni/patches/cilium"
CLUSTER_YAML = ROOT / "omni/cluster.yaml"
CLUSTER_SH = ROOT / "omni/scripts/cluster.sh"


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return [d for d in json.loads(res.stdout) if isinstance(d, dict)]


class CiliumBootstrapTests(unittest.TestCase):
    def test_render_script_and_cluster_script_parse_cleanly(self):
        for script in (CILIUM_DIR / "render.sh", CLUSTER_SH):
            res = subprocess.run(
                ["bash", "-n", str(script)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_cluster_sh_is_offline_from_gsm(self):
        text = CLUSTER_SH.read_text()
        self.assertNotIn("gcloud", text)
        self.assertNotIn("kosmos-a-cilium-render", text)
        self.assertNotIn("kosmos-a-omni-template", text)

    def test_cluster_yaml_orders_gateway_api_crds_before_cilium(self):
        cluster_doc = next(d for d in yq_docs(CLUSTER_YAML) if d.get("kind") == "Cluster")
        manifests = cluster_doc["kubernetes"]["manifests"]
        self.assertEqual(
            [(m["name"], m["file"], m["mode"]) for m in manifests],
            [
                ("gateway-api-crds-core", "omni/patches/cilium/gateway-api-crds-core.yaml", "one-time"),
                ("gateway-api-crds-extra", "omni/patches/cilium/gateway-api-crds-extra.yaml", "one-time"),
                ("cilium", "omni/patches/cilium/rendered.yaml", "one-time"),
            ],
        )

    def test_gateway_api_crd_groups_are_sized_safely_and_complete(self):
        core_path = CILIUM_PATCHES / "gateway-api-crds-core.yaml"
        extra_path = CILIUM_PATCHES / "gateway-api-crds-extra.yaml"
        # Stay well below etcd's 1.5 MiB object ceiling.
        self.assertLess(core_path.stat().st_size, 800_000)
        self.assertLess(extra_path.stat().st_size, 800_000)

        crd_names = {
            d["metadata"]["name"]
            for p in (core_path, extra_path)
            for d in yq_docs(p)
            if d.get("kind") == "CustomResourceDefinition"
        }
        for required in (
            "gatewayclasses.gateway.networking.k8s.io",
            "gateways.gateway.networking.k8s.io",
            "httproutes.gateway.networking.k8s.io",
            "referencegrants.gateway.networking.k8s.io",
            "grpcroutes.gateway.networking.k8s.io",
            "tlsroutes.gateway.networking.k8s.io",
            "backendtlspolicies.gateway.networking.k8s.io",
        ):
            self.assertIn(required, crd_names)

    def test_rendered_cilium_has_no_secrets_and_all_bootstrap_settings(self):
        rendered_path = CILIUM_PATCHES / "rendered.yaml"
        raw = rendered_path.read_text()
        self.assertNotIn("PRIVATE KEY", raw)

        docs = yq_docs(rendered_path)
        self.assertEqual([d for d in docs if d.get("kind") == "Secret"], [])

        # Hubble TLS generated and rotated in-cluster via certgen Job + CronJob.
        jobs = [d for d in docs if d.get("kind") == "Job"]
        cronjobs = [d for d in docs if d.get("kind") == "CronJob"]
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0]["metadata"]["name"].startswith("hubble-generate-certs-"))
        self.assertEqual([c["metadata"]["name"] for c in cronjobs], ["hubble-generate-certs"])

        cm = next(
            d for d in docs if d.get("kind") == "ConfigMap" and d["metadata"]["name"] == "cilium-config"
        )
        data = cm["data"]
        self.assertEqual(data["devices"], "!ens6f1np1.240 !eno1np0.240")
        self.assertEqual(data["force-device-detection"], "true")
        self.assertEqual(data["vlan-bpf-bypass"], "240")
        self.assertEqual(data["enable-gateway-api"], "true")
        self.assertEqual(data["enable-l2-announcements"], "true")
        self.assertEqual(data["enable-hubble"], "true")
        self.assertEqual(data["hubble-disable-tls"], "false")
        self.assertEqual(data["prometheus-serve-addr"], ":9962")
        self.assertEqual(data["operator-prometheus-serve-addr"], ":9963")
        self.assertEqual(data["k8s-client-qps"], "20")
        self.assertEqual(data["k8s-client-burst"], "40")

        envoy_ds = next(
            d for d in docs if d.get("kind") == "DaemonSet" and d["metadata"]["name"] == "cilium-envoy"
        )
        envoy_vol_names = {v["name"] for v in envoy_ds["spec"]["template"]["spec"]["volumes"]}
        self.assertIn("bpf-maps", envoy_vol_names)

    def test_obsolete_overlay_and_nodeconfig_files_removed(self):
        for obsolete in (
            CILIUM_DIR / "workload-endpoints-values.yaml",
            CILIUM_DIR / "monitoring-values.yaml",
            CILIUM_DIR / "storage-vlan-240.yaml",
        ):
            self.assertFalse(obsolete.exists(), f"obsolete file still present: {obsolete}")
