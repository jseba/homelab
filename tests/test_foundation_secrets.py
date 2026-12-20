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
            ROOT / "k8s/apps/nautobot/render.sh",
            ROOT / "k8s/apps/nautobot/deploy.sh",
            ROOT / "k8s/bootstrap/secrets/openbao-backup.sh",
            ROOT / "k8s/bootstrap/secrets/google-cas-issuer-post-render/post-render.sh",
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
        self.assertRegex(
            fed_text,
            r'workload_gateway_eso\s+=\s+"system:serviceaccount:workload-gateway:eso-gcpsm"',
        )
        self.assertIn("local.subjects.workload_gateway_eso,", fed_text)

    def test_eso_manifests_track_active_alias(self):
        # 1. ACME account keys in workload-gateway
        acme_docs = yq_docs(ROOT / "k8s/bootstrap/workload-endpoints/https/acme-accounts.yaml")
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
        self.assertFalse((ROOT / "k8s/bootstrap/secrets/tls-versions.json").exists())
        piraeus_docs = yq_docs(ROOT / "k8s/bootstrap/secrets/bootstrap-external-secrets.yaml")
        self.assertEqual(len(piraeus_docs), 2)
        for doc in piraeus_docs:
            self.assertEqual(doc["spec"]["dataFrom"][0]["extract"]["version"], "active")

        # 3. Authentik signing key
        auth_doc = yq_docs(ROOT / "k8s/bootstrap/secrets/authentik-signing-key.yaml")[0]
        self.assertEqual(auth_doc["spec"]["data"][0]["remoteRef"]["version"], "active")

        # 4. Nautobot secret key
        naut_doc = yq_docs(ROOT / "k8s/apps/nautobot/secret-key.yaml")[0]
        self.assertEqual(naut_doc["spec"]["data"][0]["remoteRef"]["version"], "active")
        naut_versions = json.loads((ROOT / "k8s/apps/nautobot/secret-versions.json").read_text(encoding="utf-8"))
        self.assertNotIn("secret_key_version", naut_versions)

    def test_openbao_and_google_stores_are_directly_deployable(self):
        expected_project = "project-1ddac4e9-eb29-4bf1-b5b"
        expected_audience = (
            "//iam.googleapis.com/projects/194267936710/"
            "locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes"
        )

        openbao_text = (ROOT / "k8s/bootstrap/secrets/openbao-values.yaml").read_text(encoding="utf-8")
        self.assertNotIn("RENDER_REQUIRED", openbao_text)
        openbao_values = yq_docs(ROOT / "k8s/bootstrap/secrets/openbao-values.yaml")[0]
        self.assertEqual(openbao_values["server"]["dataStorage"]["storageClass"], "piraeus-replicated")
        volumes = {v["name"]: v for v in openbao_values["server"]["volumes"]}
        self.assertEqual(
            volumes["google-token"]["projected"]["sources"][0]["serviceAccountToken"]["audience"],
            expected_audience,
        )
        self.assertEqual(volumes["trust"]["configMap"]["name"], "openbao-ca")
        raft_cfg = openbao_values["server"]["ha"]["raft"]["config"]
        for expected_line in (
            'credentials = "/openbao/wif/credential-configuration.json"',
            f'project = "{expected_project}"',
            'region = "global"',
            'key_ring = "kosmos-a-secrets"',
            'crypto_key = "openbao-seal"',
        ):
            self.assertIn(expected_line, raft_cfg)

        store_expectations = [
            (ROOT / "k8s/bootstrap/secrets/google-stores.yaml", {"openbao", "piraeus-datastore"}),
            (ROOT / "k8s/bootstrap/secrets/authentik-store.yaml", {"authentik"}),
        ]
        for path, expected_namespaces in store_expectations:
            stores = [d for d in yq_docs(path) if d.get("kind") == "SecretStore"]
            self.assertEqual({s["metadata"]["namespace"] for s in stores}, expected_namespaces)
            for store in stores:
                gcpsm = store["spec"]["provider"]["gcpsm"]
                self.assertEqual(gcpsm["projectID"], expected_project)
                wif = gcpsm["auth"]["workloadIdentityFederation"]
                self.assertEqual(wif["audience"], expected_audience)
                self.assertEqual(wif["serviceAccountRef"]["audiences"], [expected_audience])

        for path, ns, name in (
            (ROOT / "k8s/bootstrap/secrets/operators/google-cas-issuer-wif.yaml", "cert-manager", "google-cas-issuer-wif"),
            (ROOT / "k8s/bootstrap/secrets/openbao-gcp-wif.yaml", "openbao", "openbao-gcp-wif"),
        ):
            docs = yq_docs(path)
            self.assertEqual(len(docs), 1)
            cm = docs[0]
            self.assertEqual(cm["kind"], "ConfigMap")
            self.assertEqual(cm["metadata"]["namespace"], ns)
            self.assertEqual(cm["metadata"]["name"], name)
            cred_cfg = json.loads(cm["data"]["credential-configuration.json"])
            self.assertEqual(cred_cfg["type"], "external_account")
            self.assertEqual(cred_cfg["audience"], expected_audience)
            self.assertEqual(cred_cfg["credential_source"]["file"], "/var/run/secrets/google/token")
            self.assertNotIn("service_account_impersonation_url", cred_cfg)

        self.assertNotIn(
            "create-cred-config",
            (ROOT / "k8s/bootstrap/secrets/README.md").read_text(encoding="utf-8"),
        )

        # google-cas-issuer post-renderer defaults WIF_AUDIENCE when unset and fails closed on mismatch.
        post_renderer = ROOT / "k8s/bootstrap/secrets/google-cas-issuer-post-render/post-render.sh"
        sample_deploy = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: google-cas-issuer
  namespace: cert-manager
spec:
  template:
    spec:
      serviceAccountName: google-cas-issuer
      containers:
        - name: google-cas-issuer
"""
        clean_env = {k: v for k, v in os.environ.items() if k != "WIF_AUDIENCE"}
        clean_env["TMPDIR"] = "/tmp"
        res_default = subprocess.run(
            ["bash", str(post_renderer)],
            input=sample_deploy,
            cwd=ROOT,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res_default.returncode, 0, res_default.stderr)
        rendered = json.loads(
            subprocess.run(
                ["yq", "-o=json", "."],
                input=res_default.stdout,
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            ).stdout
        )
        pod_spec = rendered["spec"]["template"]["spec"]
        vols = {v["name"]: v for v in pod_spec["volumes"]}
        self.assertEqual(vols["google-cas-issuer-wif"]["configMap"]["name"], "google-cas-issuer-wif")
        self.assertEqual(
            vols["google-token"]["projected"]["sources"][0]["serviceAccountToken"]["audience"],
            expected_audience,
        )
        self.assertEqual(
            pod_spec["containers"][0]["env"],
            [{"name": "GOOGLE_APPLICATION_CREDENTIALS", "value": "/var/run/google-cas-issuer/wif/credential-configuration.json"}],
        )

        res_bad = subprocess.run(
            ["bash", str(post_renderer)],
            input=sample_deploy,
            cwd=ROOT,
            env=dict(clean_env, WIF_AUDIENCE="//iam.googleapis.com/projects/999/locations/global/workloadIdentityPools/other/providers/kubernetes"),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(res_bad.returncode, 0)

    def test_trust_manager_distributes_openbao_ca_bundle_to_labeled_namespaces(self):
        tm_values = yq_docs(ROOT / "k8s/bootstrap/secrets/trust-manager-values.yaml")[0]
        self.assertTrue(tm_values["crds"]["enabled"])
        self.assertTrue(tm_values["crds"]["keep"])
        self.assertFalse(tm_values["defaultPackage"]["enabled"])
        self.assertFalse(tm_values["secretTargets"]["enabled"])
        self.assertEqual(tm_values["app"]["trust"]["namespace"], "trust-manager")

        trust_docs = yq_docs(ROOT / "k8s/bootstrap/secrets/openbao-trust.yaml")
        self.assertEqual(len(trust_docs), 1, "openbao-trust.yaml must define only Bundle/openbao-ca")
        bundle = trust_docs[0]
        self.assertEqual(bundle["apiVersion"], "trust.cert-manager.io/v1alpha1")
        self.assertEqual(bundle["kind"], "Bundle")
        self.assertEqual(bundle["metadata"]["name"], "openbao-ca")
        pinned_ca = (ROOT / "k8s/bootstrap/secrets/openbao-ca.pem").read_text(encoding="utf-8").strip()
        self.assertEqual(bundle["spec"]["sources"][0]["inLine"].strip(), pinned_ca)
        self.assertEqual(bundle["spec"]["target"]["configMap"]["key"], "ca.crt")
        self.assertEqual(
            bundle["spec"]["target"]["namespaceSelector"]["matchLabels"],
            {"k8s.jseba.dev/openbao-ca": "true"},
        )

        expected_labeled_namespaces = [
            (ROOT / "k8s/bootstrap/secrets/operators/namespaces.yaml", "openbao"),
            (ROOT / "k8s/bootstrap/secrets/openbao-identities.yaml", "cluster-secrets"),
            (ROOT / "k8s/apps/authentik/namespaces.yaml", "authentik"),
            (ROOT / "k8s/apps/seaweedfs/namespace.yaml", "seaweedfs"),
            (ROOT / "k8s/apps/monitoring/namespaces.yaml", "monitoring"),
            (ROOT / "k8s/apps/nautobot/namespaces.yaml", "nautobot"),
        ]
        for path, ns_name in expected_labeled_namespaces:
            ns_docs = {
                d["metadata"]["name"]: d
                for d in yq_docs(path)
                if d.get("kind") == "Namespace"
            }
            self.assertIn(ns_name, ns_docs, f"{path} missing Namespace/{ns_name}")
            self.assertEqual(
                ns_docs[ns_name]["metadata"]["labels"]["k8s.jseba.dev/openbao-ca"],
                "true",
                f"Namespace/{ns_name} in {path} missing k8s.jseba.dev/openbao-ca=true",
            )

        tm_ns = {
            d["metadata"]["name"]: d
            for d in yq_docs(ROOT / "k8s/bootstrap/secrets/operators/namespaces.yaml")
            if d.get("kind") == "Namespace"
        }["trust-manager"]
        self.assertEqual(tm_ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
        self.assertNotIn("k8s.jseba.dev/openbao-ca", tm_ns["metadata"]["labels"])

    def test_authentik_manifests_are_directly_deployable(self):
        expected_project = "project-1ddac4e9-eb29-4bf1-b5b"
        expected_bucket = "kosmos-a-authentik-backups-194267936710"
        expected_audience = (
            "//iam.googleapis.com/projects/194267936710/"
            "locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes"
        )

        for removed in (
            "k8s/apps/authentik/render.sh",
            "k8s/apps/authentik/cnpg-backup-patch.yaml",
            "k8s/apps/authentik/cnpg-restore-patch.yaml",
        ):
            self.assertFalse((ROOT / removed).exists(), f"{removed} should be removed")

        creds_docs = yq_docs(ROOT / "k8s/apps/authentik/backup-credentials.yaml")
        self.assertEqual({d["metadata"]["namespace"] for d in creds_docs}, {"authentik", "authentik-restore"})
        for doc in creds_docs:
            self.assertEqual(doc["kind"], "Secret")
            self.assertEqual(doc["metadata"]["name"], "authentik-backup-adc")
            self.assertNotIn("data", doc)
            payload = json.loads(doc["stringData"]["credentials.json"])
            self.assertEqual(payload["type"], "external_account")
            self.assertEqual(payload["audience"], expected_audience)
            self.assertEqual(payload["credential_source"]["file"], "/projected/google-wif/token")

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
                f"gs://{expected_bucket}/postgres",
            )
            env = {e["name"]: e["value"] for e in store["spec"]["instanceSidecarConfiguration"]["env"]}
            self.assertEqual(env["GOOGLE_CLOUD_PROJECT"], expected_project)
        self.assertEqual(stores["authentik"]["spec"].get("retentionPolicy"), "30d")
        self.assertNotIn("retentionPolicy", stores["authentik-restore"]["spec"])
        scheduled = [d for d in backup_docs if d.get("kind") == "ScheduledBackup"]
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0]["metadata"]["name"], "authentik-daily")

        pg = yq_docs(ROOT / "k8s/apps/authentik/postgres.yaml")[0]
        self.assertEqual(pg["spec"]["storage"]["storageClass"], "piraeus-local-flash")
        self.assertEqual(
            pg["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            expected_audience,
        )
        self.assertEqual(pg["spec"]["plugins"][0]["name"], "barman-cloud.cloudnative-pg.io")
        self.assertTrue(pg["spec"]["plugins"][0]["isWALArchiver"])
        self.assertEqual(pg["spec"]["plugins"][0]["parameters"]["serverName"], "authentik-db-g2")
        self.assertEqual(pg["spec"]["postgresql"]["parameters"]["archive_timeout"], "5min")

        pg_restore = yq_docs(ROOT / "k8s/apps/authentik/postgres-restore.yaml")[0]
        self.assertEqual(pg_restore["spec"]["storage"]["storageClass"], "piraeus-local-flash")
        self.assertEqual(
            pg_restore["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            expected_audience,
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
        self.assertEqual(smoke_env["GOOGLE_CLOUD_PROJECT"], expected_project)
        self.assertEqual(smoke_env["BACKUP_BUCKET"], expected_bucket)
        self.assertEqual(
            pod_spec["volumes"][0]["projected"]["sources"][0]["serviceAccountToken"]["audience"],
            expected_audience,
        )

        for readme in ("k8s/bootstrap/secrets/README.md", "k8s/apps/authentik/README.md"):
            text = (ROOT / readme).read_text(encoding="utf-8")
            for stale in ("render.sh", "cnpg-backup-patch", "cnpg-restore-patch", "RENDER_REQUIRED"):
                self.assertNotIn(stale, text, f"stale reference {stale} in {readme}")

    def test_cnpg_clusters_use_generation_suffixed_barman_server_names(self):
        cases = [
            (ROOT / "k8s/apps/authentik/postgres.yaml", "authentik-db", "authentik-db-g2"),
            (ROOT / "k8s/apps/nautobot/cnpg-backup-patch.yaml", "nautobot-db", "nautobot-db-g2"),
            (ROOT / "k8s/apps/seaweedfs/postgres.yaml", "seaweedfs-db", "seaweedfs-db-g2"),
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
