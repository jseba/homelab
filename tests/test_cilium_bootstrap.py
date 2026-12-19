"""Verify Cilium and Gateway API bootstrap manifests and render contracts."""
from pathlib import Path
import json
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
CILIUM_DIR = ROOT / "k8s/bootstrap/cilium"


def yq_doc(path: Path) -> dict:
    res = subprocess.run(
        ["yq", "-o=json", ".", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return json.loads(res.stdout)


class CiliumBootstrapTests(unittest.TestCase):
    def test_render_script_parses_cleanly_and_uses_output_dir(self):
        script = CILIUM_DIR / "render.sh"
        res = subprocess.run(
            ["bash", "-n", str(script)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        text = script.read_text(encoding="utf-8")
        self.assertIn("--output-dir", text)
        self.assertIn("PRIVATE KEY", text)
        self.assertIn('select(.kind == "Secret")', text)
        self.assertNotIn("omni/patches/cilium", text)

    def test_retired_omni_tree_and_checked_in_blobs_removed(self):
        self.assertFalse((ROOT / "omni").exists(), "retired omni/ directory must be removed")
        for obsolete in (
            CILIUM_DIR / "rendered.yaml",
            CILIUM_DIR / "gateway-api-crds-core.yaml",
            CILIUM_DIR / "gateway-api-crds-extra.yaml",
            CILIUM_DIR / "workload-endpoints-values.yaml",
            CILIUM_DIR / "monitoring-values.yaml",
            CILIUM_DIR / "storage-vlan-240.yaml",
        ):
            self.assertFalse(obsolete.exists(), f"obsolete file still present: {obsolete}")

    def test_cilium_values_use_canonical_kube_vip_endpoint_and_vlan_240_bypass(self):
        values = yq_doc(CILIUM_DIR / "values.yaml")
        self.assertTrue(values["kubeProxyReplacement"])
        self.assertEqual(values["k8sServiceHost"], "k8s.int.jseba.dev")
        self.assertEqual(values["k8sServicePort"], 6443)
        self.assertEqual(values["devices"], "!ens6f1np1.240 !eno1np0.240")
        self.assertTrue(values["forceDeviceDetection"])
        self.assertEqual(values["bpf"]["vlanBypass"], [240])
        self.assertFalse(values["bpf"]["autoMount"]["enabled"])
        self.assertFalse(values["cgroup"]["autoMount"]["enabled"])
        self.assertTrue(values["l2announcements"]["enabled"])
        self.assertTrue(values["gatewayAPI"]["enabled"])
        self.assertFalse(values["gatewayAPI"]["gatewayClass"]["create"])
        self.assertTrue(values["hubble"]["enabled"])
        self.assertTrue(values["hubble"]["tls"]["enabled"])
        self.assertEqual(values["hubble"]["tls"]["auto"]["method"], "cronJob")
        self.assertTrue(values["prometheus"]["enabled"])
        self.assertTrue(values["operator"]["prometheus"]["enabled"])
        self.assertEqual(values["k8sClientRateLimit"], {"qps": 20, "burst": 40})

        envoy_mounts = {m["name"]: m for m in values["envoy"]["extraHostPathMounts"]}
        self.assertIn("bpf-maps", envoy_mounts)
        self.assertEqual(envoy_mounts["bpf-maps"]["hostPath"], "/sys/fs/bpf")


if __name__ == "__main__":
    unittest.main()
