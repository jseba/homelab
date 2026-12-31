"""Unit tests for SOPS -> OpenTofu write-only AWS Secrets Manager -> ESO AWSCURRENT foundation secrets."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOFU_AWS_ADMIN = ROOT / "tofu/aws-admin"
TOFU_AWS = ROOT / "tofu/aws"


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
            ROOT / "tofu/bootstrap-aws-state.sh",
            TOFU_AWS_ADMIN / "tofu.sh",
            TOFU_AWS_ADMIN / "encrypt-secret.sh",
            TOFU_AWS / "tofu.sh",
            ROOT / "tofu/openbao/tofu.sh",
            ROOT / "tofu/authentik/tofu.sh",
            ROOT / "k8s/bootstrap/secrets/openbao-backup.sh",
        ):
            res = subprocess.run(
                ["bash", "-n", str(script)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res.returncode, 0, f"{script.name}: {res.stderr}")

    def test_gcp_root_and_legacy_scripts_retired(self):
        for retired in (
            "tofu/gcp",
            "tofu/bootstrap-state-bucket.sh",
            "k8s/bootstrap/argocd/encrypt-repo-secret.sh",
        ):
            self.assertFalse((ROOT / retired).exists(), f"retired GCP artifact still exists: {retired}")

    def test_eso_manifests_track_awscurrent(self):
        # 1. ACME account keys in workload-gateway (AWS Secrets Manager AWSCURRENT)
        acme_docs = yq_docs(ROOT / "k8s/bootstrap/workload-endpoints/https/acme-accounts.yaml")
        stores = [d for d in acme_docs if d.get("kind") == "SecretStore"]
        self.assertEqual(len(stores), 1)
        self.assertEqual(stores[0]["metadata"]["namespace"], "workload-gateway")
        self.assertEqual(stores[0]["metadata"]["name"], "eso-aws")

        acme_es = {
            d["metadata"]["name"]: d
            for d in acme_docs
            if d.get("kind") == "ExternalSecret"
        }
        self.assertEqual(
            set(acme_es.keys()),
            {"pilot-lets-encrypt-staging-account", "pilot-lets-encrypt-account"},
        )
        expected_aws = {
            "pilot-lets-encrypt-staging-account": "sebalabs/k8s/acme-account-staging",
            "pilot-lets-encrypt-account": "sebalabs/k8s/acme-account-prod",
        }
        for name, secret_key in expected_aws.items():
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
                            "key": secret_key,
                            "property": "tls.key",
                            "version": "AWSCURRENT",
                            "decodingStrategy": "None",
                        },
                    }
                ],
            )

        # 2. Piraeus internal TLS
        self.assertFalse((ROOT / "k8s/bootstrap/secrets/tls-versions.json").exists())
        piraeus_docs = yq_docs(ROOT / "k8s/bootstrap/secrets/bootstrap-external-secrets.yaml")
        self.assertEqual(len(piraeus_docs), 2)
        for doc in piraeus_docs:
            self.assertEqual(doc["spec"]["dataFrom"][0]["extract"]["version"], "AWSCURRENT")

        # 3. Authentik signing key
        auth_doc = yq_docs(ROOT / "k8s/bootstrap/secrets/authentik-signing-key.yaml")[0]
        self.assertEqual(auth_doc["spec"]["data"][0]["remoteRef"]["version"], "AWSCURRENT")

        # 4. Nautobot secret key (rendered GitOps config)
        naut_doc = yq_docs(ROOT / "k8s/apps/nautobot/rendered-config/secret-key.yaml")[0]
        self.assertEqual(naut_doc["spec"]["data"][0]["remoteRef"]["version"], "AWSCURRENT")

    def test_openbao_and_aws_stores_are_directly_deployable(self):
        openbao_text = (ROOT / "k8s/bootstrap/secrets/openbao-values.yaml").read_text(encoding="utf-8")
        self.assertNotIn("RENDER_REQUIRED", openbao_text)
        openbao_values = yq_docs(ROOT / "k8s/bootstrap/secrets/openbao-values.yaml")[0]
        self.assertEqual(openbao_values["server"]["dataStorage"]["storageClass"], "piraeus-replicated")
        volumes = {v["name"]: v for v in openbao_values["server"]["volumes"]}
        self.assertEqual(
            volumes["aws-token"]["projected"]["sources"][0]["serviceAccountToken"]["audience"],
            "sts.amazonaws.com",
        )
        self.assertEqual(volumes["tls"]["secret"]["secretName"], "openbao-tls")
        raft_cfg = openbao_values["server"]["ha"]["raft"]["config"]
        for expected_line in (
            'seal "awskms"',
            'region = "us-west-2"',
            'kms_key_id = "2dd1fa57-4ebf-440a-8082-ddfa0822739a"',
        ):
            self.assertIn(expected_line, raft_cfg)

        store_expectations = [
            (ROOT / "k8s/bootstrap/secrets/aws-stores.yaml", {"openbao", "piraeus-datastore"}),
            (ROOT / "k8s/bootstrap/secrets/authentik-store.yaml", {"authentik"}),
        ]
        for path, expected_namespaces in store_expectations:
            stores = [d for d in yq_docs(path) if d.get("kind") == "SecretStore"]
            self.assertEqual({s["metadata"]["namespace"] for s in stores}, expected_namespaces)
            for store in stores:
                aws_cfg = store["spec"]["provider"]["aws"]
                self.assertEqual(aws_cfg["service"], "SecretsManager")
                self.assertEqual(aws_cfg["region"], "us-west-2")
                self.assertEqual(aws_cfg["auth"]["jwt"]["serviceAccountRef"], {"name": "eso-aws"})

        for retired in (
            "k8s/bootstrap/secrets/google-stores.yaml",
            "k8s/bootstrap/secrets/openbao-gcp-wif.yaml",
            "k8s/bootstrap/secrets/openbao-cas.yaml",
            "k8s/bootstrap/secrets/operators/google-cas-issuer.yaml",
            "k8s/bootstrap/secrets/operators/google-cas-issuer-wif.yaml",
        ):
            self.assertFalse((ROOT / retired).exists(), f"retired GCP manifest still exists: {retired}")

    def test_openbao_uses_letsencrypt_route53_without_trust_manager(self):
        for retired in (
            "k8s/bootstrap/secrets/openbao-ca.pem",
            "k8s/bootstrap/secrets/openbao-trust.yaml",
            "k8s/bootstrap/secrets/trust-manager-values.yaml",
            "k8s/bootstrap/secrets/trust-manager/trust-manager.yaml",
        ):
            self.assertFalse((ROOT / retired).exists(), f"retired trust-manager file still exists: {retired}")

        tls_docs = yq_docs(ROOT / "k8s/bootstrap/secrets/openbao-tls.yaml")
        cert = next(d for d in tls_docs if d.get("kind") == "Certificate")
        self.assertEqual(cert["metadata"]["name"], "openbao-tls")
        self.assertEqual(cert["spec"]["dnsNames"], ["openbao.apps.jseba.dev"])
        prod_issuer = next(
            d for d in tls_docs if d.get("kind") == "Issuer" and d["metadata"]["name"] == "openbao-lets-encrypt"
        )
        self.assertEqual(
            prod_issuer["spec"]["acme"]["solvers"][0]["dns01"]["route53"]["hostedZoneID"],
            "Z007954423FUHXI9D1JD9",
        )

    def test_authentik_manifests_are_directly_deployable(self):
        expected_bucket = "sebalabs-k8s-authentik-backups-530259686333"

        for removed in (
            "k8s/apps/authentik/render.sh",
            "k8s/apps/authentik/cnpg-backup-patch.yaml",
            "k8s/apps/authentik/cnpg-restore-patch.yaml",
            "k8s/apps/authentik/backup-credentials.yaml",
        ):
            self.assertFalse((ROOT / removed).exists(), f"{removed} should be removed")

        backup_docs = yq_docs(ROOT / "k8s/apps/authentik/backup.yaml")
        stores = {
            d["metadata"]["namespace"]: d
            for d in backup_docs
            if d.get("kind") == "ObjectStore"
        }
        self.assertEqual(set(stores.keys()), {"authentik", "authentik-restore"})
        for ns, store in stores.items():
            self.assertEqual(
                store["spec"]["configuration"]["destinationPath"],
                f"s3://{expected_bucket}/postgres",
            )
            self.assertTrue(store["spec"]["configuration"]["s3Credentials"]["inheritFromIAMRole"])
            env = {e["name"]: e["value"] for e in store["spec"]["instanceSidecarConfiguration"]["env"]}
            self.assertEqual(env["AWS_REGION"], "us-west-2")
            self.assertEqual(env["AWS_WEB_IDENTITY_TOKEN_FILE"], "/projected/aws/token")
            self.assertIn("arn:aws:iam::530259686333:role/sebalabs-k8s-authentik-", env["AWS_ROLE_ARN"])
        self.assertEqual(stores["authentik"]["spec"].get("retentionPolicy"), "30d")
        self.assertNotIn("retentionPolicy", stores["authentik-restore"]["spec"])
        scheduled = [d for d in backup_docs if d.get("kind") == "ScheduledBackup"]
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0]["metadata"]["name"], "authentik-daily")

        pg = yq_docs(ROOT / "k8s/apps/authentik/postgres.yaml")[0]
        self.assertEqual(pg["spec"]["storage"]["storageClass"], "piraeus-local-flash")
        self.assertEqual(
            pg["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            "sts.amazonaws.com",
        )
        self.assertEqual(pg["spec"]["plugins"][0]["name"], "barman-cloud.cloudnative-pg.io")
        self.assertTrue(pg["spec"]["plugins"][0]["isWALArchiver"])
        self.assertEqual(pg["spec"]["plugins"][0]["parameters"]["serverName"], "authentik-db-g2")
        self.assertEqual(pg["spec"]["postgresql"]["parameters"]["archive_timeout"], "5min")

        pg_restore = yq_docs(ROOT / "k8s/apps/authentik/postgres-restore.yaml")[0]
        self.assertEqual(pg_restore["spec"]["storage"]["storageClass"], "piraeus-local-flash")
        self.assertEqual(
            pg_restore["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            "sts.amazonaws.com",
        )
        self.assertEqual(pg_restore["spec"]["bootstrap"]["recovery"]["source"], "authentik-db")
        self.assertEqual(
            pg_restore["spec"]["externalClusters"][0]["plugin"]["name"],
            "barman-cloud.cloudnative-pg.io",
        )
        self.assertEqual(
            pg_restore["spec"]["externalClusters"][0]["plugin"]["parameters"]["serverName"],
            "authentik-db-g2",
        )

        smoke = yq_docs(ROOT / "k8s/apps/authentik/backup-smoke.yaml")[0]
        pod_spec = smoke["spec"]["template"]["spec"]
        smoke_env = {e["name"]: e.get("value") for e in pod_spec["containers"][0]["env"]}
        self.assertEqual(smoke_env["AWS_REGION"], "us-west-2")
        self.assertEqual(smoke_env["BACKUP_BUCKET"], expected_bucket)
        self.assertEqual(
            pod_spec["volumes"][0]["projected"]["sources"][0]["serviceAccountToken"]["audience"],
            "sts.amazonaws.com",
        )

    def test_cnpg_clusters_use_generation_suffixed_barman_server_names(self):
        cases = [
            (ROOT / "k8s/apps/authentik/postgres.yaml", "authentik-db", "authentik-db-g2"),
            (ROOT / "k8s/apps/nautobot/rendered-config/postgres.yaml", "nautobot-db", "nautobot-db-g2"),
            (ROOT / "k8s/apps/seaweedfs/postgres.yaml", "seaweedfs-db", "seaweedfs-db-g2"),
            (ROOT / "k8s/apps/forgejo/postgres.yaml", "forgejo-db", "forgejo-db-g1"),
            (ROOT / "k8s/apps/woodpecker/postgres.yaml", "woodpecker-db", "woodpecker-db-g1"),
        ]
        for path, cluster_name, expected_server in cases:
            doc = yq_docs(path)[0]
            server_name = doc["spec"]["plugins"][0]["parameters"].get("serverName")
            self.assertEqual(server_name, expected_server, f"{path} unexpected serverName")
            self.assertRegex(
                server_name,
                rf"^{re.escape(cluster_name)}-g[1-9][0-9]*$",
                f"{path} serverName must carry a generation suffix distinct from {cluster_name}",
            )

    @unittest.skipUnless(
        shutil.which("sops") and shutil.which("age-plugin-se") and shutil.which("age-plugin-yubikey"),
        "requires sops with macOS Secure Enclave and YubiKey age plugins",
    )
    def test_aws_encrypt_secret_helper_validates_inputs_and_encrypts_with_sops(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            stage_aws = tmp / "tofu/aws-admin"
            stage_aws.mkdir(parents=True)
            shutil.copy2(ROOT / ".sops.yaml", tmp / ".sops.yaml")
            shutil.copy2(TOFU_AWS_ADMIN / "encrypt-secret.sh", stage_aws / "encrypt-secret.sh")
            helper = stage_aws / "encrypt-secret.sh"

            env = dict(os.environ, SKIP_DECRYPT_VERIFY="1", TMPDIR="/tmp")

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
            enc = json.loads((stage_aws / "authentik-signing-key.sops.json").read_text(encoding="utf-8"))
            self.assertIn("AUTHENTIK_SECRET_KEY", enc)
            self.assertTrue(enc["AUTHENTIK_SECRET_KEY"].startswith("ENC[AES256_GCM,"))
            sops_cfg = (ROOT / ".sops.yaml").read_text(encoding="utf-8")
            expected_recipients = set(re.findall(r"age1[0-9a-z]+", sops_cfg.split("creation_rules:", 1)[1]))
            self.assertEqual({e["recipient"] for e in enc["sops"]["age"]}, expected_recipients)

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
            acme_enc = json.loads((stage_aws / "acme-account-staging.sops.json").read_text(encoding="utf-8"))
            self.assertTrue(acme_enc["tls.key"].startswith("ENC[AES256_GCM,"))

    def test_committed_aws_sops_files_are_encrypted_for_all_recipients(self):
        expected = {
            "acme-account-staging.sops.json": ["tls.key"],
            "acme-account-prod.sops.json": ["tls.key"],
            "linstor-controller-internal-tls.sops.json": ["ca.crt", "tls.crt", "tls.key"],
            "linstor-satellite-internal-tls.sops.json": ["ca.crt", "tls.crt", "tls.key"],
            "authentik-signing-key.sops.json": ["AUTHENTIK_SECRET_KEY"],
            "nautobot-secret-key.sops.json": ["NAUTOBOT_SECRET_KEY"],
            "tfvars.sops.json": ["kubernetes_jwks_json", "state_kms_key_id"],
        }
        sops_cfg = (ROOT / ".sops.yaml").read_text(encoding="utf-8")
        expected_recipients = set(re.findall(r"age1[0-9a-z]+", sops_cfg.split("creation_rules:", 1)[1]))
        self.assertGreaterEqual(len(expected_recipients), 3)

        for filename, expected_keys in expected.items():
            path = TOFU_AWS_ADMIN / filename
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


if __name__ == "__main__":
    unittest.main()
