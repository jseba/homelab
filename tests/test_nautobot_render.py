"""Validate k8s/apps/nautobot/render.sh and the embedded WIF smoke-check logic offline."""
import ast
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest


ROOT = Path(__file__).resolve().parents[1]
RENDER_SCRIPT = ROOT / "k8s" / "apps" / "nautobot" / "render.sh"
PROJECT_ID = "project-1ddac4e9-eb29-4bf1-b5b"
PROJECT_NUMBER = "194267936710"
WIF_AUDIENCE = (
    f"//iam.googleapis.com/projects/{PROJECT_NUMBER}"
    "/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes"
)
BACKUP_BUCKET = f"kosmos-a-nautobot-backups-{PROJECT_NUMBER}"


def load_yaml_docs(path: Path) -> list[dict]:
    result = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    )
    return json.loads(result.stdout)


class NautobotRenderTests(unittest.TestCase):
    def run_render(self, output_dir: Path, **overrides) -> subprocess.CompletedProcess:
        env = dict(
            os.environ,
            GCP_PROJECT=PROJECT_ID,
            WIF_AUDIENCE=WIF_AUDIENCE,
            NAUTOBOT_BACKUP_BUCKET=BACKUP_BUCKET,
        )
        env.pop("NAUTOBOT_SECRET_VERSION", None)
        env.pop("NAUTOBOT_OIDC_SECRET_VERSION", None)
        env.pop("NAUTOBOT_GAR_READER_EMAIL", None)
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return subprocess.run(
            ["bash", str(RENDER_SCRIPT), str(output_dir)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_renders_all_manifests_with_pinned_numeric_secret_version(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out = tmp / "rendered"
        result = self.run_render(
            out,
            NAUTOBOT_SECRET_VERSION="3",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        expected_files = {
            "secret-store.yaml",
            "gar-pull-secret.yaml",
            "secret-key.yaml",
            "oidc-secret.yaml",
            "backup-adc.yaml",
            "restore-adc.yaml",
            "object-store.yaml",
            "restore-object-store.yaml",
            "scheduled-backup.yaml",
            "cnpg-backup-patch.yaml",
            "cnpg-restore-patch.yaml",
            "backup-smoke.yaml",
            "restore-smoke.yaml",
        }
        self.assertEqual({p.name for p in out.iterdir()}, expected_files)

        gar_docs = load_yaml_docs(out / "gar-pull-secret.yaml")
        self.assertEqual(len(gar_docs), 2)
        gar_token, gar_pull = gar_docs
        self.assertEqual(gar_token["kind"], "GCRAccessToken")
        self.assertEqual(gar_token["metadata"]["namespace"], "nautobot")
        self.assertEqual(gar_token["spec"]["projectID"], PROJECT_ID)
        gar_wif = gar_token["spec"]["auth"]["workloadIdentityFederation"]
        self.assertEqual(gar_wif["audience"], WIF_AUDIENCE)
        self.assertEqual(
            gar_wif["gcpServiceAccountEmail"],
            f"kosmos-nautobot-gar-reader@{PROJECT_ID}.iam.gserviceaccount.com",
        )
        self.assertEqual(gar_wif["serviceAccountRef"]["name"], "eso-gcpsm")
        self.assertEqual(gar_pull["kind"], "ExternalSecret")
        self.assertEqual(
            gar_pull["spec"]["target"]["template"]["type"],
            "kubernetes.io/dockerconfigjson",
        )

        oidc_docs = load_yaml_docs(out / "oidc-secret.yaml")
        self.assertEqual(len(oidc_docs), 5)
        oidc_store = next(d for d in oidc_docs if d.get("kind") == "SecretStore")
        self.assertEqual(oidc_store["metadata"]["name"], "openbao-oidc")
        self.assertEqual(oidc_store["metadata"]["namespace"], "nautobot")
        self.assertEqual(oidc_store["spec"]["provider"]["vault"]["path"], "oidc")
        self.assertEqual(
            oidc_store["spec"]["provider"]["vault"]["auth"]["kubernetes"]["role"],
            "eso-openbao-nautobot",
        )
        oidc_secret = next(d for d in oidc_docs if d.get("kind") == "ExternalSecret")
        self.assertEqual(oidc_secret["metadata"]["name"], "nautobot-oidc")
        self.assertEqual(oidc_secret["metadata"]["namespace"], "nautobot")
        self.assertEqual(oidc_secret["spec"]["secretStoreRef"]["name"], "openbao-oidc")
        self.assertEqual(
            oidc_secret["spec"]["data"][0],
            {
                "secretKey": "NAUTOBOT_OIDC_CLIENT_SECRET",
                "remoteRef": {
                    "key": "nautobot",
                    "property": "client_secret",
                    "decodingStrategy": "None",
                },
            },
        )

        store_docs = load_yaml_docs(out / "secret-store.yaml")
        self.assertEqual(len(store_docs), 4)
        secret_store = store_docs[3]
        self.assertEqual(secret_store["metadata"]["namespace"], "nautobot")
        gcpsm = secret_store["spec"]["provider"]["gcpsm"]
        self.assertEqual(gcpsm["projectID"], PROJECT_ID)
        wif = gcpsm["auth"]["workloadIdentityFederation"]
        self.assertEqual(wif["audience"], WIF_AUDIENCE)
        self.assertEqual(wif["serviceAccountRef"]["name"], "eso-gcpsm")
        self.assertEqual(wif["serviceAccountRef"]["audiences"], [WIF_AUDIENCE])

        ext_secret = load_yaml_docs(out / "secret-key.yaml")[0]
        self.assertEqual(ext_secret["metadata"]["name"], "nautobot-secret-key")
        self.assertEqual(ext_secret["metadata"]["namespace"], "nautobot")
        self.assertEqual(ext_secret["spec"]["target"]["name"], "nautobot-secret-key")
        data_entry = ext_secret["spec"]["data"][0]
        self.assertEqual(data_entry["secretKey"], "NAUTOBOT_SECRET_KEY")
        self.assertEqual(
            data_entry["remoteRef"],
            {
                "key": "kosmos-a-nautobot-secret-key",
                "version": "3",
                "decodingStrategy": "None",
            },
        )

        for filename, namespace in (
            ("backup-adc.yaml", "nautobot"),
            ("restore-adc.yaml", "nautobot-restore"),
        ):
            adc_doc = load_yaml_docs(out / filename)[0]
            self.assertEqual(adc_doc["metadata"]["name"], "nautobot-backup-adc")
            self.assertEqual(adc_doc["metadata"]["namespace"], namespace)
            creds = json.loads(base64.b64decode(adc_doc["data"]["credentials.json"]))
            self.assertEqual(creds["type"], "external_account")
            self.assertEqual(creds["audience"], WIF_AUDIENCE)
            self.assertEqual(
                creds["credential_source"], {"file": "/projected/google-wif/token"}
            )

        obj_store = load_yaml_docs(out / "object-store.yaml")[0]
        self.assertEqual(obj_store["metadata"]["namespace"], "nautobot")
        self.assertEqual(
            obj_store["spec"]["configuration"]["destinationPath"],
            f"gs://{BACKUP_BUCKET}/postgres",
        )
        self.assertEqual(
            obj_store["spec"]["instanceSidecarConfiguration"]["env"],
            [{"name": "GOOGLE_CLOUD_PROJECT", "value": PROJECT_ID}],
        )
        self.assertEqual(obj_store["spec"]["retentionPolicy"], "30d")

        restore_store = load_yaml_docs(out / "restore-object-store.yaml")[0]
        self.assertEqual(restore_store["metadata"]["namespace"], "nautobot-restore")
        self.assertNotIn("retentionPolicy", restore_store["spec"])

        sched = load_yaml_docs(out / "scheduled-backup.yaml")[0]
        self.assertEqual(sched["metadata"]["namespace"], "nautobot")
        self.assertEqual(sched["spec"]["cluster"]["name"], "nautobot-db")

        backup_patch = load_yaml_docs(out / "cnpg-backup-patch.yaml")[0]
        restore_patch = load_yaml_docs(out / "cnpg-restore-patch.yaml")[0]
        token_src = backup_patch["spec"]["projectedVolumeTemplate"]["sources"][0]
        self.assertEqual(token_src["serviceAccountToken"]["audience"], WIF_AUDIENCE)
        self.assertEqual(
            restore_patch["spec"]["projectedVolumeTemplate"],
            backup_patch["spec"]["projectedVolumeTemplate"],
        )

        backup_smoke = load_yaml_docs(out / "backup-smoke.yaml")[0]
        restore_smoke = load_yaml_docs(out / "restore-smoke.yaml")[0]
        self.assertEqual(backup_smoke["metadata"]["namespace"], "nautobot")
        self.assertEqual(
            backup_smoke["spec"]["template"]["spec"]["serviceAccountName"],
            "nautobot-db",
        )
        self.assertEqual(restore_smoke["metadata"]["namespace"], "nautobot-restore")
        self.assertEqual(
            restore_smoke["metadata"]["generateName"], "nautobot-restore-smoke-"
        )
        self.assertEqual(
            restore_smoke["spec"]["template"]["spec"]["serviceAccountName"],
            "nautobot-db-restore",
        )
        restore_env = {
            item["name"]: item.get("value")
            for item in restore_smoke["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        self.assertEqual(restore_env["GOOGLE_CLOUD_PROJECT"], PROJECT_ID)
        self.assertEqual(restore_env["BACKUP_BUCKET"], BACKUP_BUCKET)
        self.assertEqual(restore_env["SMOKE_MODE"], "restore")

    def test_omits_external_secret_when_version_is_unset(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out = tmp / "rendered"
        result = self.run_render(
            out,
            NAUTOBOT_SECRET_VERSION="",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((out / "secret-key.yaml").exists())
        self.assertTrue((out / "oidc-secret.yaml").exists())
        self.assertTrue((out / "gar-pull-secret.yaml").exists())
        self.assertTrue((out / "backup-smoke.yaml").exists())

    def test_rejects_non_numeric_versions_and_project_number_mismatch(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for idx, overrides in enumerate(
            [
                {"NAUTOBOT_SECRET_VERSION": "latest"},
                {"NAUTOBOT_SECRET_VERSION": "0"},
                {"NAUTOBOT_GAR_READER_EMAIL": "kosmos-nautobot-gar-reader@other-proj.iam.gserviceaccount.com"},
                {"GCP_PROJECT": "INVALID_UPPERCASE"},
                {"NAUTOBOT_BACKUP_BUCKET": "kosmos-a-nautobot-backups-999999999999"},
                {"NAUTOBOT_BACKUP_BUCKET": f"kosmos-a-authentik-backups-{PROJECT_NUMBER}"},
            ]
        ):
            result = self.run_render(tmp / f"bad-{idx}", **overrides)
            self.assertNotEqual(result.returncode, 0, f"Unexpected success for {overrides}")

    def test_nautobot_stack_values_edge_and_monitoring_contracts(self):
        values = load_yaml_docs(ROOT / "k8s" / "apps" / "nautobot" / "values.yaml")[0]
        self.assertFalse(values["postgresql"]["enabled"])
        self.assertFalse(values["redis"]["enabled"])
        self.assertFalse(values["serviceAccount"]["automountServiceAccountToken"])
        nautobot = values["nautobot"]
        self.assertTrue(nautobot["image"]["digest"].startswith("sha256:"))
        self.assertEqual(nautobot["replicaCount"], 1)
        self.assertFalse(nautobot["superUser"]["enabled"])
        self.assertEqual(nautobot["django"]["existingSecret"], "nautobot-secret-key")
        self.assertEqual(nautobot["db"]["host"], "nautobot-db-rw.nautobot.svc.cluster.local")
        self.assertEqual(nautobot["db"]["existingSecret"], "nautobot-db-app")
        self.assertEqual(
            nautobot["extraVolumes"][0]["secret"]["items"],
            [{"key": "ca.crt", "path": "ca.crt"}],
        )
        extra_vars = {item["name"]: item["value"] for item in nautobot["extraVars"]}
        self.assertEqual(extra_vars["NAUTOBOT_LOGIN_REQUIRED"], "True")
        self.assertEqual(extra_vars["PGSSLMODE"], "verify-full")
        parsed_cfg = ast.parse(nautobot["config"])
        top_names = {
            node.name
            for node in parsed_cfg.body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
        }
        self.assertIn("PrometheusMetricsAcceptMiddleware", top_names)
        self.assertIn("assign_default_oidc_readonly", top_names)
        self.assertIn("nautobot_config.assign_default_oidc_readonly", nautobot["config"])

        celery = values["celery"]
        self.assertEqual(celery["replicaCount"], 1)
        celery_secret_refs = {
            item["name"]: item["valueFrom"]["secretKeyRef"]["name"]
            for item in celery["extraEnvVars"]
        }
        self.assertEqual(celery_secret_refs["NAUTOBOT_SECRET_KEY"], "nautobot-secret-key")
        self.assertEqual(celery_secret_refs["NAUTOBOT_OIDC_CLIENT_SECRET"], "nautobot-oidc")
        self.assertEqual(values["workers"]["beat"]["replicaCount"], 1)

        redis_docs = load_yaml_docs(ROOT / "k8s" / "apps" / "nautobot" / "redis.yaml")
        self.assertEqual(len(redis_docs), 2)
        netpol_docs = load_yaml_docs(ROOT / "k8s" / "apps" / "nautobot" / "network-policy.yaml")
        self.assertEqual(len(netpol_docs), 3)

        ast.parse((ROOT / "k8s" / "apps" / "nautobot" / "monitoring" / "check.py").read_text())
        rules_doc = load_yaml_docs(ROOT / "k8s" / "apps" / "nautobot" / "monitoring" / "rules.yaml")[0]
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

        backup_paths_raw = subprocess.run(
            [
                "bash",
                "-ceu",
                r"""
                eval "$(sed -n '/^paths=(/,/^)/p' k8s/bootstrap/secrets/openbao-backup.sh)"
                printf '%s\n' "${paths[@]}"
                """,
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.splitlines()
        self.assertTrue(backup_paths_raw)
        for rel in backup_paths_raw:
            target = ROOT / rel
            self.assertTrue(target.is_file() and not target.is_symlink(), f"Invalid backup path: {rel}")
        expected_nautobot = {
            str(p.relative_to(ROOT))
            for p in (ROOT / "k8s" / "apps" / "nautobot").rglob("*")
            if p.is_file()
        }
        self.assertTrue(expected_nautobot.issubset(set(backup_paths_raw)))

    def test_defaults_from_secret_versions_json_and_deploy_validate_modes(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "GCP_PROJECT",
                "WIF_AUDIENCE",
                "NAUTOBOT_BACKUP_BUCKET",
                "NAUTOBOT_SECRET_VERSION",
                "NAUTOBOT_OIDC_SECRET_VERSION",
                "NAUTOBOT_GAR_READER_EMAIL",
                "NAUTOBOT_CHART_TGZ",
                "NAUTOBOT_DB_BOOTSTRAP",
                "NAUTOBOT_ARCHIVE_SERVER_NAME",
            }
        }
        default_out = tmp / "defaults"
        res = subprocess.run(
            ["bash", str(RENDER_SCRIPT), str(default_out)],
            cwd=ROOT,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((default_out / "secret-key.yaml").exists())
        default_secret_key = load_yaml_docs(default_out / "secret-key.yaml")[0]
        self.assertEqual(default_secret_key["spec"]["data"][0]["remoteRef"]["version"], "active")
        self.assertTrue((default_out / "gar-pull-secret.yaml").exists())

        deploy_script = ROOT / "k8s" / "apps" / "nautobot" / "deploy.sh"
        ok_validate = subprocess.run(
            ["bash", str(deploy_script), "validate"],
            cwd=ROOT,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(ok_validate.returncode, 0, ok_validate.stderr)

        # Recovery mode without a distinct generation-suffixed NAUTOBOT_ARCHIVE_SERVER_NAME must fail closed.
        for bad_server in ("", "nautobot-db", "nautobot-db-g2"):
            bad_env = dict(
                clean_env,
                NAUTOBOT_DB_BOOTSTRAP="recovery",
                NAUTOBOT_ARCHIVE_SERVER_NAME=bad_server,
            )
            bad_res = subprocess.run(
                ["bash", str(deploy_script), "validate"],
                cwd=ROOT,
                env=bad_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(bad_res.returncode, 0)

        rec_env = dict(
            clean_env,
            NAUTOBOT_DB_BOOTSTRAP="recovery",
            NAUTOBOT_ARCHIVE_SERVER_NAME="nautobot-db-g3",
        )
        ok_rec = subprocess.run(
            ["bash", str(deploy_script), "validate"],
            cwd=ROOT,
            env=rec_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(ok_rec.returncode, 0, ok_rec.stderr)

        # Clean-slate initdb mode accepts a fresh generation suffix and rejects legacy un-suffixed nautobot-db.
        bad_initdb_env = dict(
            clean_env,
            NAUTOBOT_DB_BOOTSTRAP="initdb",
            NAUTOBOT_ARCHIVE_SERVER_NAME="nautobot-db",
        )
        bad_initdb = subprocess.run(
            ["bash", str(deploy_script), "validate"],
            cwd=ROOT,
            env=bad_initdb_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertNotEqual(bad_initdb.returncode, 0)

        ok_initdb_env = dict(
            clean_env,
            NAUTOBOT_DB_BOOTSTRAP="initdb",
            NAUTOBOT_ARCHIVE_SERVER_NAME="nautobot-db-g2",
        )
        ok_initdb = subprocess.run(
            ["bash", str(deploy_script), "validate"],
            cwd=ROOT,
            env=ok_initdb_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(ok_initdb.returncode, 0, ok_initdb.stderr)

    def test_postgres_cluster_manifests_merge_cleanly_with_rendered_patches(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out = tmp / "rendered"
        result = self.run_render(out)
        self.assertEqual(result.returncode, 0, result.stderr)

        merged_prod_raw = subprocess.run(
            [
                "yq",
                "eval-all",
                "-o=json",
                "select(fileIndex == 0) * select(fileIndex == 1)",
                str(ROOT / "k8s" / "apps" / "nautobot" / "postgres.yaml"),
                str(out / "cnpg-backup-patch.yaml"),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        prod = json.loads(merged_prod_raw)
        self.assertEqual(prod["metadata"]["name"], "nautobot-db")
        self.assertEqual(prod["metadata"]["namespace"], "nautobot")
        self.assertEqual(prod["spec"]["instances"], 3)
        self.assertFalse(prod["spec"]["enableSuperuserAccess"])
        self.assertEqual(prod["spec"]["storage"]["storageClass"], "piraeus-local-flash")
        self.assertEqual(prod["spec"]["postgresql"]["pg_hba"], ["hostnossl all all all reject"])
        self.assertEqual(prod["spec"]["postgresql"]["parameters"]["archive_timeout"], "5min")
        self.assertEqual(
            prod["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            WIF_AUDIENCE,
        )
        self.assertEqual(
            prod["spec"]["plugins"][0]["parameters"]["barmanObjectName"],
            "nautobot-backups",
        )
        self.assertEqual(
            prod["spec"]["plugins"][0]["parameters"]["serverName"],
            "nautobot-db-g2",
        )

        env = dict(os.environ, BACKUP_ID="20261211T040000", RESTORE_POINT="nautobot_pitr_drill")
        merged_restore_raw = subprocess.run(
            [
                "yq",
                "eval-all",
                "-o=json",
                '(select(fileIndex == 0) * select(fileIndex == 1)) | .spec.bootstrap.recovery.recoveryTarget = {"backupID": strenv(BACKUP_ID), "targetName": strenv(RESTORE_POINT)}',
                str(ROOT / "k8s" / "apps" / "nautobot" / "postgres-restore.yaml"),
                str(out / "cnpg-restore-patch.yaml"),
            ],
            check=True,
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        restore = json.loads(merged_restore_raw)
        self.assertEqual(restore["metadata"]["name"], "nautobot-db-restore")
        self.assertEqual(restore["metadata"]["namespace"], "nautobot-restore")
        self.assertEqual(restore["spec"]["instances"], 1)
        self.assertEqual(restore["spec"]["postgresql"]["pg_hba"], ["hostnossl all all all reject"])
        self.assertEqual(
            restore["spec"]["bootstrap"]["recovery"],
            {
                "database": "nautobot",
                "owner": "nautobot",
                "source": "nautobot-db",
                "recoveryTarget": {
                    "backupID": "20261211T040000",
                    "targetName": "nautobot_pitr_drill",
                },
            },
        )
        self.assertEqual(
            restore["spec"]["externalClusters"][0]["plugin"]["parameters"]["serverName"],
            "nautobot-db-g2",
        )

        net_docs = load_yaml_docs(ROOT / "k8s" / "apps" / "nautobot" / "postgres-network.yaml")
        self.assertEqual(len(net_docs), 3)
        check_doc = load_yaml_docs(ROOT / "k8s" / "apps" / "nautobot" / "postgres-check.yaml")[0]
        self.assertEqual(
            check_doc["spec"]["template"]["metadata"]["labels"],
            {"app.kubernetes.io/name": "nautobot"},
        )
        self.assertEqual(
            check_doc["spec"]["template"]["spec"]["volumes"][0]["secret"]["items"],
            [{"key": "ca.crt", "path": "ca.crt"}],
        )

    def test_embedded_smoke_script_enforces_writer_and_readonly_restore_semantics(self):
        smoke_doc = load_yaml_docs(ROOT / "k8s" / "apps" / "nautobot" / "backup-smoke.yaml")[0]
        script = smoke_doc["spec"]["template"]["spec"]["containers"][0]["args"][0]
        ast.parse(script)

        class FakeForbidden(Exception):
            pass

        objects: dict[str, bytes] = {}
        allow_writes = True

        class FakeBlob:
            def __init__(self, name: str):
                self.name = name

            def upload_from_string(self, data: bytes, if_generation_match: int = 0):
                if not allow_writes:
                    raise FakeForbidden("write denied")
                if if_generation_match == 0 and self.name in objects:
                    raise AssertionError("overwrite attempted")
                objects[self.name] = data

            def download_as_bytes(self) -> bytes:
                return objects[self.name]

        class FakeBucket:
            def exists(self) -> bool:
                return True

            def blob(self, name: str) -> FakeBlob:
                return FakeBlob(name)

            def list_blobs(self, prefix: str):
                return [FakeBlob(k) for k in objects if k.startswith(prefix)]

        class FakeClient:
            def bucket(self, _name: str) -> FakeBucket:
                return FakeBucket()

        google_mod = types.ModuleType("google")
        api_core_mod = types.ModuleType("google.api_core")
        exc_mod = types.ModuleType("google.api_core.exceptions")
        exc_mod.Forbidden = FakeForbidden
        cloud_mod = types.ModuleType("google.cloud")
        storage_mod = types.ModuleType("google.cloud.storage")
        storage_mod.Client = FakeClient

        saved_modules = {
            name: sys.modules.get(name)
            for name in (
                "google",
                "google.api_core",
                "google.api_core.exceptions",
                "google.cloud",
                "google.cloud.storage",
            )
        }
        saved_env = dict(os.environ)
        try:
            sys.modules["google"] = google_mod
            sys.modules["google.api_core"] = api_core_mod
            sys.modules["google.api_core.exceptions"] = exc_mod
            sys.modules["google.cloud"] = cloud_mod
            sys.modules["google.cloud.storage"] = storage_mod

            # 1. Writer smoke mode writes smoke/<pod-uid>.txt.
            os.environ.update(
                BACKUP_BUCKET=BACKUP_BUCKET,
                SMOKE_OBJECT="",
                SMOKE_MODE="backup",
                POD_UID="11111111-2222-3333-4444-555555555555",
            )
            writer_out = io.StringIO()
            with contextlib.redirect_stdout(writer_out):
                exec(compile(script, "backup-smoke.py", "exec"), {})
            self.assertEqual(
                writer_out.getvalue().strip(),
                "smoke/11111111-2222-3333-4444-555555555555.txt",
            )
            self.assertEqual(
                objects["smoke/11111111-2222-3333-4444-555555555555.txt"],
                b"nautobot backup WIF smoke check",
            )

            # 2. Restore smoke mode without a smoke/ object fails closed.
            os.environ.update(SMOKE_MODE="restore", SMOKE_OBJECT="")
            with self.assertRaises(ValueError):
                exec(compile(script, "backup-smoke.py", "exec"), {})

            # 3. Restore smoke mode reads existing object and confirms writes raise Forbidden.
            allow_writes = False
            os.environ.update(
                SMOKE_MODE="restore",
                SMOKE_OBJECT="smoke/11111111-2222-3333-4444-555555555555.txt",
                POD_UID="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            )
            restore_out = io.StringIO()
            with contextlib.redirect_stdout(restore_out):
                exec(compile(script, "backup-smoke.py", "exec"), {})
            self.assertEqual(
                restore_out.getvalue().strip(),
                "Restore identity read succeeded and write was denied",
            )

            # 4. Restore smoke mode raises RuntimeError if restore identity can write.
            allow_writes = True
            os.environ.update(POD_UID="ffffffff-0000-1111-2222-333333333333")
            with self.assertRaises(RuntimeError):
                exec(compile(script, "backup-smoke.py", "exec"), {})
        finally:
            os.environ.clear()
            os.environ.update(saved_env)
            for name, mod in saved_modules.items():
                if mod is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = mod


if __name__ == "__main__":
    unittest.main()
