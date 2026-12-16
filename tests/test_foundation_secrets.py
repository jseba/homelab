"""Unit tests for SOPS -> OpenTofu write-only GSM -> ESO active alias foundation secrets."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOFU_GCP = ROOT / "tofu/gcp"


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return json.loads(res.stdout)


class FoundationSecretsTests(unittest.TestCase):
    def test_scripts_parse_cleanly(self):
        for script in (
            ROOT / "tofu/lib/tofu-common.sh",
            TOFU_GCP / "tofu.sh",
            TOFU_GCP / "encrypt-secret.sh",
            ROOT / "tofu/openbao/tofu.sh",
            ROOT / "tofu/authentik/tofu.sh",
            ROOT / "omni/authentik/render.sh",
            ROOT / "omni/nautobot/render.sh",
            ROOT / "omni/nautobot/deploy.sh",
            ROOT / "omni/secrets/openbao-backup.sh",
        ):
            res = subprocess.run(
                ["bash", "-n", str(script)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res.returncode, 0, f"{script.name}: {res.stderr}")

    def test_tofu_gcp_ephemeral_variables_and_write_only_pattern(self):
        vars_text = (TOFU_GCP / "variables.tf").read_text(encoding="utf-8")
        for var_name in (
            "argocd_repo_github_app_json",
            "acme_account_staging_json",
            "acme_account_prod_json",
            "linstor_controller_internal_tls_json",
            "linstor_satellite_internal_tls_json",
            "authentik_signing_key",
            "nautobot_secret_key",
        ):
            pattern = (
                rf'variable\s+"{re.escape(var_name)}"\s*\{{'
                rf'[^}}]*sensitive\s*=\s*true[^}}]*ephemeral\s*=\s*true[^}}]*default\s*=\s*null'
            )
            self.assertRegex(vars_text, pattern, f"{var_name} must be sensitive, ephemeral, default=null")

        for tf_file in ("argocd.tf", "acme.tf", "secrets.tf", "authentik.tf", "nautobot.tf"):
            text = (TOFU_GCP / tf_file).read_text(encoding="utf-8")
            self.assertIn("secret_data_wo", text, f"{tf_file} missing secret_data_wo")
            self.assertIn("filesha256(", text, f"{tf_file} missing filesha256 version trigger")
            self.assertIn('deletion_policy = "ABANDON"', text, f"{tf_file} must retain prior versions")
            self.assertIn("ignore_changes = [version_aliases]", text, f"{tf_file} must ignore version_aliases")
            self.assertIn('--update-version-aliases=\\"active=$SECRET_VERSION\\"', text, f"{tf_file} missing active alias update")

        fed_text = (TOFU_GCP / "federation.tf").read_text(encoding="utf-8")
        self.assertIn('workload_gateway_eso = "system:serviceaccount:workload-gateway:eso-gcpsm"', fed_text)
        self.assertIn("local.subjects.workload_gateway_eso,", fed_text)

    def test_eso_manifests_track_active_alias(self):
        # 1. ACME account keys in workload-gateway
        acme_docs = yq_docs(ROOT / "omni/workload-endpoints/https/acme-accounts.yaml")
        stores = [d for d in acme_docs if d.get("kind") == "SecretStore"]
        self.assertEqual(len(stores), 1)
        self.assertEqual(stores[0]["metadata"]["namespace"], "workload-gateway")
        self.assertEqual(stores[0]["metadata"]["name"], "eso-gcpsm")

        acme_es = {
            d["metadata"]["name"]: d
            for d in acme_docs
            if d.get("kind") == "ExternalSecret"
        }
        self.assertEqual(
            set(acme_es.keys()),
            {"pilot-lets-encrypt-staging-account", "pilot-lets-encrypt-account"},
        )
        expected_gsm = {
            "pilot-lets-encrypt-staging-account": "kosmos-a-acme-account-staging",
            "pilot-lets-encrypt-account": "kosmos-a-acme-account-prod",
        }
        for name, gsm_key in expected_gsm.items():
            es = acme_es[name]
            self.assertEqual(es["metadata"]["namespace"], "workload-gateway")
            self.assertEqual(es["spec"]["target"]["name"], name)
            self.assertEqual(es["spec"]["target"]["creationPolicy"], "Orphan")
            self.assertEqual(es["spec"]["target"]["deletionPolicy"], "Retain")
            self.assertEqual(
                es["spec"]["data"],
                [
                    {
                        "secretKey": "tls.key",
                        "remoteRef": {
                            "key": gsm_key,
                            "property": "tls.key",
                            "version": "active",
                            "decodingStrategy": "None",
                        },
                    }
                ],
            )

        # 2. Piraeus internal TLS
        self.assertFalse((ROOT / "omni/secrets/tls-versions.json").exists())
        piraeus_docs = yq_docs(ROOT / "omni/secrets/bootstrap-external-secrets.yaml")
        self.assertEqual(len(piraeus_docs), 2)
        for doc in piraeus_docs:
            self.assertEqual(doc["spec"]["dataFrom"][0]["extract"]["version"], "active")

        # 3. Authentik signing key
        auth_doc = yq_docs(ROOT / "omni/secrets/authentik-signing-key.yaml")[0]
        self.assertEqual(auth_doc["spec"]["data"][0]["remoteRef"]["version"], "active")

        # 4. Nautobot secret key
        naut_doc = yq_docs(ROOT / "omni/nautobot/secret-key.yaml")[0]
        self.assertEqual(naut_doc["spec"]["data"][0]["remoteRef"]["version"], "active")
        naut_versions = json.loads((ROOT / "omni/nautobot/secret-versions.json").read_text(encoding="utf-8"))
        self.assertNotIn("secret_key_version", naut_versions)

    def test_authentik_render_defaults_to_active_and_rejects_latest(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            base_env = dict(
                os.environ,
                GCP_PROJECT="project-1ddac4e9-eb29-4bf1-b5b",
                WIF_AUDIENCE="//iam.googleapis.com/projects/194267936710/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes",
                AUTHENTIK_BACKUP_BUCKET="kosmos-a-authentik-backups-194267936710",
            )
            base_env.pop("AUTHENTIK_SECRET_VERSION", None)

            out = tmp / "default"
            res = subprocess.run(
                ["bash", str(ROOT / "omni/authentik/render.sh"), str(out)],
                cwd=ROOT,
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = yq_docs(out / "signing-key.yaml")[0]
            self.assertEqual(doc["spec"]["data"][0]["remoteRef"]["version"], "active")

            bad_env = dict(base_env, AUTHENTIK_SECRET_VERSION="latest")
            res_bad = subprocess.run(
                ["bash", str(ROOT / "omni/authentik/render.sh"), str(tmp / "bad")],
                cwd=ROOT,
                env=bad_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_bad.returncode, 0)

    def test_encrypt_secret_helper_validates_inputs_and_encrypts_with_sops(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            stage_gcp = tmp / "tofu/gcp"
            stage_gcp.mkdir(parents=True)
            shutil.copy2(ROOT / ".sops.yaml", tmp / ".sops.yaml")
            shutil.copy2(TOFU_GCP / "encrypt-secret.sh", stage_gcp / "encrypt-secret.sh")
            helper = stage_gcp / "encrypt-secret.sh"

            env = dict(os.environ, SKIP_DECRYPT_VERIFY="1", TMPDIR="/tmp")

            # Valid 128-hex key encrypts cleanly into SOPS JSON with age recipients.
            good_hex = tmp / "good.key"
            good_hex.write_text("a" * 128, encoding="utf-8")
            res = subprocess.run(
                ["bash", str(helper), "authentik-signing-key", str(good_hex)],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            enc = json.loads((stage_gcp / "authentik-signing-key.sops.json").read_text(encoding="utf-8"))
            self.assertIn("AUTHENTIK_SECRET_KEY", enc)
            self.assertTrue(enc["AUTHENTIK_SECRET_KEY"].startswith("ENC[AES256_GCM,"))
            sops_cfg = (ROOT / ".sops.yaml").read_text(encoding="utf-8")
            expected_recipients = set(re.findall(r"age1[0-9a-z]+", sops_cfg.split("creation_rules:", 1)[1]))
            self.assertEqual({e["recipient"] for e in enc["sops"]["age"]}, expected_recipients)

            # Reject short hex key and key with trailing newline.
            for bad_val in ("a" * 127, "a" * 128 + "\n", "g" * 128):
                bad_hex = tmp / "bad.key"
                bad_hex.write_text(bad_val, encoding="utf-8")
                res_bad = subprocess.run(
                    ["bash", str(helper), "nautobot-secret-key", str(bad_hex)],
                    cwd=tmp,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertNotEqual(res_bad.returncode, 0)

            # Reject RSA-2048 for ACME account key, accept RSA-3072.
            rsa2048 = tmp / "rsa2048.pem"
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(rsa2048)],
                check=True,
                capture_output=True,
                timeout=15,
            )
            res_2048 = subprocess.run(
                ["bash", str(helper), "acme-staging", str(rsa2048)],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_2048.returncode, 0)

            rsa3072 = tmp / "rsa3072.pem"
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(rsa3072)],
                check=True,
                capture_output=True,
                timeout=15,
            )
            res_3072 = subprocess.run(
                ["bash", str(helper), "acme-staging", str(rsa3072)],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res_3072.returncode, 0, res_3072.stderr)
            acme_enc = json.loads((stage_gcp / "acme-account-staging.sops.json").read_text(encoding="utf-8"))
            self.assertTrue(acme_enc["tls.key"].startswith("ENC[AES256_GCM,"))

    def test_committed_sops_files_are_encrypted_for_all_recipients(self):
        expected = {
            "argocd-repo-github-app.sops.json": ["githubAppID", "githubAppInstallationID", "githubAppPrivateKey"],
            "acme-account-staging.sops.json": ["tls.key"],
            "acme-account-prod.sops.json": ["tls.key"],
            "linstor-controller-internal-tls.sops.json": ["ca.crt", "tls.crt", "tls.key"],
            "linstor-satellite-internal-tls.sops.json": ["ca.crt", "tls.crt", "tls.key"],
            "authentik-signing-key.sops.json": ["AUTHENTIK_SECRET_KEY"],
            "nautobot-secret-key.sops.json": ["NAUTOBOT_SECRET_KEY"],
        }
        sops_cfg = (ROOT / ".sops.yaml").read_text(encoding="utf-8")
        expected_recipients = set(re.findall(r"age1[0-9a-z]+", sops_cfg.split("creation_rules:", 1)[1]))
        self.assertGreaterEqual(len(expected_recipients), 3)

        for filename, expected_keys in expected.items():
            path = TOFU_GCP / filename
            self.assertTrue(path.is_file(), f"missing SOPS secret file: {path}")
            data = json.loads(path.read_text(encoding="utf-8"))
            keys = sorted(k for k in data if k != "sops")
            self.assertEqual(keys, sorted(expected_keys), f"unexpected keys in {filename}")
            for k in expected_keys:
                self.assertIsInstance(data[k], str)
                self.assertTrue(
                    data[k].startswith("ENC[AES256_GCM,"),
                    f"{filename} key {k} is not SOPS-encrypted!",
                )
            recipients = {entry["recipient"] for entry in data["sops"]["age"]}
            self.assertEqual(recipients, expected_recipients, f"{filename} recipient mismatch")

        tfvars_path = TOFU_GCP / "tfvars.sops.json"
        self.assertTrue(tfvars_path.is_file(), "missing tofu/gcp/tfvars.sops.json")
        tfvars_data = json.loads(tfvars_path.read_text(encoding="utf-8"))
        expected_tfvars_keys = [
            "artifact_secrets",
            "authentik_custodian_member",
            "kubernetes_issuer",
            "kubernetes_jwks_json",
            "nautobot_custodian_member",
            "omni_operator_member",
            "project_id",
            "state_kms_key",
        ]
        self.assertEqual(sorted(k for k in tfvars_data if k != "sops"), expected_tfvars_keys)
        for k in expected_tfvars_keys:
            val = tfvars_data[k]
            if isinstance(val, list):
                self.assertTrue(
                    all(isinstance(item, str) and item.startswith("ENC[AES256_GCM,") for item in val),
                    f"tfvars.sops.json list {k} contains unencrypted element",
                )
            else:
                self.assertIsInstance(val, str)
                self.assertTrue(
                    val.startswith("ENC[AES256_GCM,"),
                    f"tfvars.sops.json key {k} is not SOPS-encrypted!",
                )
        tfvars_recipients = {entry["recipient"] for entry in tfvars_data["sops"]["age"]}
        self.assertEqual(tfvars_recipients, expected_recipients)


if __name__ == "__main__":
    unittest.main()
