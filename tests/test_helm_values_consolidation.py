"""Verify cert-manager and prometheus-stack Helm values are single-pass and startup-order tolerant."""
from pathlib import Path
import json
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


def yq_doc(path: Path) -> dict:
    res = subprocess.run(
        ["yq", "-o=json", ".", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return json.loads(res.stdout)


class HelmValuesConsolidationTests(unittest.TestCase):
    def test_overlay_values_files_removed_and_unreferenced(self):
        removed = (
            "k8s/bootstrap/workload-endpoints/https/cert-manager-values.yaml",
            "k8s/apps/monitoring/grafana-authentik-pilot-values.yaml",
            "k8s/apps/monitoring/grafana-victorialogs-values.yaml",
        )
        for rel in removed:
            self.assertFalse((ROOT / rel).exists(), f"obsolete overlay still exists: {rel}")

        basenames = (
            "workload-endpoints/https/cert-manager-values.yaml",
            "grafana-authentik-pilot-values.yaml",
            "grafana-victorialogs-values.yaml",
        )
        for path in (ROOT / "k8s").rglob("*"):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for ref in basenames:
                self.assertNotIn(ref, text, f"{path.relative_to(ROOT)} still references {ref}")

    def test_cert_manager_values_consolidated_and_bootstrap_tolerant(self):
        vals = yq_doc(ROOT / "k8s/bootstrap/secrets/cert-manager-values.yaml")
        self.assertEqual(vals["crds"], {"enabled": True, "keep": True})
        self.assertIn("--issuer-ambient-credentials=true", vals["extraArgs"])
        self.assertIn("--cluster-issuer-ambient-credentials=false", vals["extraArgs"])
        self.assertEqual(
            vals["extraEnv"],
            [
                {
                    "name": "GOOGLE_APPLICATION_CREDENTIALS",
                    "value": "/var/run/secrets/pilot-acme-wif/credential-configuration.json",
                }
            ],
        )
        sources = vals["volumes"][0]["projected"]["sources"]
        cm_source = next(s["configMap"] for s in sources if "configMap" in s)
        self.assertEqual(cm_source, {"name": "pilot-acme-wif", "optional": True})

    def test_prometheus_stack_values_consolidated_with_optional_oidc_secret(self):
        vals = yq_doc(ROOT / "k8s/apps/monitoring/values.yaml")
        self.assertEqual(vals["fullnameOverride"], "prometheus-stack")
        self.assertEqual(
            vals["prometheus"]["prometheusSpec"]["storageSpec"]["volumeClaimTemplate"]["spec"]["storageClassName"],
            "piraeus-replicated",
        )

        grafana = vals["grafana"]
        self.assertEqual(
            grafana["service"],
            {"type": "ClusterIP", "appProtocol": "kubernetes.io/ws"},
        )
        self.assertEqual(
            grafana["envValueFrom"]["GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET"],
            {
                "secretKeyRef": {
                    "name": "grafana-authentik-pilot",
                    "key": "client-secret",
                    "optional": True,
                }
            },
        )
        self.assertEqual(grafana["plugins"], ["victoriametrics-logs-datasource@0.34.0"])
        ini = grafana["grafana.ini"]
        self.assertEqual(ini["server"]["domain"], "grafana.apps.jseba.dev")
        self.assertIs(ini["auth"]["disable_login_form"], False)
        self.assertIs(ini["auth.generic_oauth"]["enabled"], True)
        self.assertEqual(ini["auth.generic_oauth"]["client_id"], "kosmos-grafana-pilot")
        self.assertIs(ini["users"]["viewers_can_edit"], True)
        self.assertEqual(grafana["additionalDataSources"][0]["uid"], "victorialogs")


if __name__ == "__main__":
    unittest.main()
