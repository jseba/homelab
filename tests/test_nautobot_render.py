"""Validate Nautobot GitOps manifests (AWS ESO/ECR/S3, Route 53 issuers, monitoring, and kustomize)."""
import ast
import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NAUTOBOT_DIR = ROOT / "k8s/apps/nautobot"


def load_yaml_docs(path: Path) -> list[dict]:
    result = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    )
    return json.loads(result.stdout)


class NautobotManifestTests(unittest.TestCase):
    def test_nautobot_rendered_config_uses_aws_secrets_ecr_and_s3(self):
        rc = NAUTOBOT_DIR / "rendered-config"
        for retired in (
            NAUTOBOT_DIR / "render.sh",
            NAUTOBOT_DIR / "deploy.sh",
            NAUTOBOT_DIR / "gar-pull-secret.yaml",
            rc / "gar-pull-secret.yaml",
            rc / "backup-adc.yaml",
            rc / "restore-adc.yaml",
        ):
            self.assertFalse(retired.exists(), f"retired GCP Nautobot file still exists: {retired}")

        store = next(d for d in load_yaml_docs(rc / "secret-store.yaml") if d.get("kind") == "SecretStore")
        self.assertEqual(store["metadata"]["name"], "eso-aws")
        self.assertEqual(store["spec"]["provider"]["aws"]["service"], "SecretsManager")
        self.assertEqual(store["spec"]["provider"]["aws"]["region"], "us-west-2")

        ecr_docs = load_yaml_docs(rc / "ecr-pull-secret.yaml")
        gen = next(d for d in ecr_docs if d.get("kind") == "ECRAuthorizationToken")
        es = next(d for d in ecr_docs if d.get("kind") == "ExternalSecret")
        self.assertEqual(gen["spec"]["region"], "us-west-2")
        self.assertEqual(es["metadata"]["name"], "nautobot-ecr-pull")
        self.assertIn("530259686333.dkr.ecr.us-west-2.amazonaws.com", es["spec"]["target"]["template"]["data"][".dockerconfigjson"])

        obj_store = load_yaml_docs(rc / "object-store.yaml")[0]
        self.assertEqual(
            obj_store["spec"]["configuration"]["destinationPath"],
            "s3://sebalabs-k8s-nautobot-backups-530259686333/postgres",
        )
        self.assertTrue(obj_store["spec"]["configuration"]["s3Credentials"]["inheritFromIAMRole"])
        self.assertNotIn("googleCredentials", obj_store["spec"]["configuration"])

        restore_store = load_yaml_docs(rc / "restore-object-store.yaml")[0]
        self.assertEqual(
            restore_store["spec"]["configuration"]["destinationPath"],
            "s3://sebalabs-k8s-nautobot-backups-530259686333/postgres",
        )
        self.assertTrue(restore_store["spec"]["configuration"]["s3Credentials"]["inheritFromIAMRole"])

        pg = load_yaml_docs(rc / "postgres.yaml")[0]
        self.assertEqual(
            pg["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            "sts.amazonaws.com",
        )
        self.assertEqual(pg["spec"]["plugins"][0]["parameters"]["serverName"], "nautobot-db-g2")

    def test_nautobot_values_edge_issuers_and_monitoring_contracts(self):
        values = load_yaml_docs(NAUTOBOT_DIR / "values.yaml")[0]
        img = values["nautobot"]["image"]
        self.assertEqual(img["registry"], "530259686333.dkr.ecr.us-west-2.amazonaws.com")
        self.assertEqual(img["repository"], "sebalabs/nautobot")
        self.assertTrue(img["digest"].startswith("sha256:"))
        self.assertEqual(img["pullSecrets"], ["nautobot-ecr-pull"])

        issuers = load_yaml_docs(NAUTOBOT_DIR / "edge/issuers.yaml")
        self.assertEqual(len(issuers), 2)
        for issuer in issuers:
            dns01 = issuer["spec"]["acme"]["solvers"][0]["dns01"]
            self.assertEqual(dns01["route53"]["region"], "us-west-2")
            self.assertEqual(dns01["route53"]["hostedZoneID"], "Z007954423FUHXI9D1JD9")
            self.assertNotIn("cloudDNS", dns01)

        ast.parse((NAUTOBOT_DIR / "monitoring/check.py").read_text(encoding="utf-8"))
        rules_doc = load_yaml_docs(NAUTOBOT_DIR / "monitoring/rules.yaml")[0]
        alert_names = {rule["alert"] for rule in rules_doc["spec"]["groups"][0]["rules"]}
        self.assertEqual(
            alert_names,
            {
                "NautobotWebUnavailable",
                "NautobotCeleryWorkerUnavailable",
                "NautobotCeleryBeatUnavailable",
                "NautobotHTTPSCheckFailed",
                "NautobotBackupFailed",
                "NautobotBackupMissingOrStale",
                "NautobotWALArchivingStalled",
                "NautobotJobFailed",
            },
        )

    @unittest.skipUnless(shutil.which("kubectl"), "kubectl not installed")
    def test_nautobot_kustomize_builds_cleanly(self):
        res = subprocess.run(
            ["kubectl", "kustomize", str(NAUTOBOT_DIR)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.strip())


if __name__ == "__main__":
    unittest.main()
