"""Unit tests for shared OpenTofu wrappers (tofu-common.sh, tofu-gcp, tofu-openbao, tofu-authentik)."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TofuWrapperTests(unittest.TestCase):
    def test_wrapper_scripts_parse_cleanly(self):
        for script in (
            ROOT / "tofu/lib/tofu-common.sh",
            ROOT / "tofu/gcp/tofu.sh",
            ROOT / "tofu/openbao/tofu.sh",
            ROOT / "tofu/authentik/tofu.sh",
        ):
            res = subprocess.run(
                ["bash", "-n", str(script)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res.returncode, 0, f"{script.relative_to(ROOT)}: {res.stderr}")

    def test_openbao_and_authentik_use_shared_aws_kms_state_encryption(self):
        for root_name in ("openbao", "authentik"):
            enc_text = (ROOT / f"tofu/{root_name}/encryption.tf").read_text(encoding="utf-8")
            self.assertIn('key_provider "aws_kms" "state"', enc_text)
            self.assertIn("enforced = true", enc_text)
            ver_text = (ROOT / f"tofu/{root_name}/versions.tf").read_text(encoding="utf-8")
            self.assertIn('backend "s3"', ver_text)
            self.assertIn('bucket       = "sebalabs-tofu-state-530259686333"', ver_text)
            self.assertIn(f'key          = "{root_name}/terraform.tfstate"', ver_text)
            self.assertIn("use_lockfile = true", ver_text)
            var_text = (ROOT / f"tofu/{root_name}/variables.tf").read_text(encoding="utf-8")
            self.assertIn('default     = "alias/sebalabs-tofu-state"', var_text)

    def test_tofu_gcp_wrapper_loads_tfvars_sops_and_respects_overrides(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            mod_dir = tmp / "tofu/gcp"
            lib_dir = tmp / "tofu/lib"
            bin_dir = tmp / "bin"
            mod_dir.mkdir(parents=True)
            lib_dir.mkdir(parents=True)
            bin_dir.mkdir()
            shutil.copy2(ROOT / "tofu/lib/tofu-common.sh", lib_dir / "tofu-common.sh")
            shutil.copy2(ROOT / "tofu/gcp/tofu.sh", mod_dir / "tofu.sh")
            (mod_dir / "tfvars.sops.json").write_text(
                json.dumps(
                    {
                        "state_kms_key": "projects/p/locations/global/keyRings/r/cryptoKeys/k",
                        "project_id": "proj-from-sops",
                        "artifact_secrets": ["kosmos-a-omni-template"],
                        "seaweedfs_custodian_member": None,
                    }
                ),
                encoding="utf-8",
            )
            (bin_dir / "sops").write_text(
                """#!/bin/sh
set -eu
for last; do :; done
cat "$last"
""",
                encoding="utf-8",
            )
            (bin_dir / "tofu").write_text(
                """#!/bin/sh
env | grep '^TF_VAR_' | sort || true
""",
                encoding="utf-8",
            )
            (bin_dir / "sops").chmod(0o755)
            (bin_dir / "tofu").chmod(0o755)

            base_env = {k: v for k, v in os.environ.items() if not k.startswith("TF_VAR_")}
            base_env["PATH"] = f"{bin_dir}:{base_env.get('PATH', '')}"
            base_env["TMPDIR"] = "/tmp"

            res_val = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "validate"],
                env=base_env,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res_val.returncode, 0, res_val.stderr)
            self.assertEqual(res_val.stdout.strip(), "")

            override_env = dict(base_env, TF_VAR_project_id="override-proj")
            res_init = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "init"],
                env=override_env,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res_init.returncode, 0, res_init.stderr)
            lines = dict(line.split("=", 1) for line in res_init.stdout.strip().splitlines())
            self.assertEqual(lines["TF_VAR_state_kms_key"], "projects/p/locations/global/keyRings/r/cryptoKeys/k")
            self.assertEqual(lines["TF_VAR_project_id"], "override-proj")
            self.assertEqual(lines["TF_VAR_artifact_secrets"], '["kosmos-a-omni-template"]')
            self.assertNotIn("TF_VAR_seaweedfs_custodian_member", lines)

    def test_openbao_and_authentik_wrappers_manage_port_forwards_and_tokens(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            (tmp / "tofu/lib").mkdir(parents=True)
            (tmp / "tofu/openbao").mkdir(parents=True)
            (tmp / "tofu/authentik").mkdir(parents=True)
            (tmp / "k8s/bootstrap/secrets").mkdir(parents=True)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()

            shutil.copy2(ROOT / "tofu/lib/tofu-common.sh", tmp / "tofu/lib/tofu-common.sh")
            shutil.copy2(ROOT / "tofu/openbao/tofu.sh", tmp / "tofu/openbao/tofu.sh")
            shutil.copy2(ROOT / "tofu/authentik/tofu.sh", tmp / "tofu/authentik/tofu.sh")
            (tmp / "k8s/bootstrap/secrets/openbao-ca.pem").write_text("DUMMY-CA\n", encoding="utf-8")
            (tmp / "tofu/openbao/tfvars.sops.json").write_text(
                json.dumps({"state_kms_key": "projects/p/locations/global/keyRings/r/cryptoKeys/openbao"}),
                encoding="utf-8",
            )
            (tmp / "tofu/authentik/state-key.sops.yaml").write_text("dummy-passphrase\n", encoding="utf-8")

            events_log = tmp / "events.log"
            pids_log = tmp / "pf.pids"

            (bin_dir / "kubectl").write_text(
                f"""#!/bin/sh
set -eu
for arg in "$@"; do
  if [ "$arg" = "port-forward" ]; then
    echo "$$" >> "{pids_log}"
    case "$*" in
      *0:8200*) echo "Forwarding from 127.0.0.1:48200 -> 8200" ;;
      *0:80*) echo "Forwarding from 127.0.0.1:48080 -> 80" ;;
      *) echo "Forwarding from 127.0.0.1:49999 -> 1" ;;
    esac
    trap 'exit 0' TERM INT
    while :; do sleep 30 & wait $!; done
  fi
done
echo "kubectl:$*" >> "{events_log}"
echo "fake-jwt"
""",
                encoding="utf-8",
            )
            (bin_dir / "bao").write_text(
                f"""#!/bin/sh
set -eu
echo "bao:$*" >> "{events_log}"
case "$*" in
  *auth/kubernetes/login*) echo '{{"auth":{{"client_token":"short-lived-bao-token"}}}}' ;;
  *kv*get*) echo '{{"data":{{"data":{{"token":"authentik-api-token"}}}}}}' ;;
  *token*revoke*) exit 0 ;;
esac
""",
                encoding="utf-8",
            )
            (bin_dir / "sops").write_text(
                """#!/bin/sh
set -eu
for last; do :; done
cat "$last"
""",
                encoding="utf-8",
            )
            (bin_dir / "tofu").write_text(
                """#!/bin/sh
env | grep -E '^(VAULT_|TF_VAR_|TF_ENCRYPTION=)' | sort || true
""",
                encoding="utf-8",
            )
            for tool in ("kubectl", "bao", "sops", "tofu"):
                (bin_dir / tool).chmod(0o755)

            base_env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("TF_VAR_", "VAULT_", "BAO_", "TF_ENCRYPTION"))
            }
            base_env["PATH"] = f"{bin_dir}:{base_env.get('PATH', '')}"
            base_env["TMPDIR"] = "/tmp"

            # 1. tofu/openbao validate skips SOPS and OpenBao port-forward
            res_val = subprocess.run(
                ["bash", str(tmp / "tofu/openbao/tofu.sh"), "validate"],
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_val.returncode, 0, res_val.stderr)
            self.assertEqual(res_val.stdout.strip(), "")
            self.assertFalse(events_log.exists())

            # 2. tofu/openbao plan uses openbao-tofu, connects directly to https://openbao.apps.jseba.dev, revokes token
            res_plan = subprocess.run(
                ["bash", str(tmp / "tofu/openbao/tofu.sh"), "plan"],
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_plan.returncode, 0, res_plan.stderr)
            plan_env = dict(line.split("=", 1) for line in res_plan.stdout.strip().splitlines())
            self.assertEqual(plan_env["VAULT_ADDR"], "https://openbao.apps.jseba.dev")
            self.assertNotIn("VAULT_CACERT", plan_env)
            self.assertEqual(plan_env["VAULT_TOKEN"], "short-lived-bao-token")
            self.assertEqual(plan_env["TF_VAR_state_kms_key"], "projects/p/locations/global/keyRings/r/cryptoKeys/openbao")
            events = events_log.read_text(encoding="utf-8")
            self.assertIn("role=openbao-tofu ", events)
            self.assertIn("bao:token revoke -self", events)

            # 3. tofu/openbao apply automatically uses openbao-tofu-apply
            events_log.unlink()
            res_apply = subprocess.run(
                ["bash", str(tmp / "tofu/openbao/tofu.sh"), "apply"],
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
            self.assertIn("role=openbao-tofu-apply ", events_log.read_text(encoding="utf-8"))

            # 4. tofu/authentik plan with AUTHENTIK_TOFU_PORT_FORWARD=1 uses https://openbao.apps.jseba.dev and forwards Authentik
            events_log.unlink()
            res_auth = subprocess.run(
                ["bash", str(tmp / "tofu/authentik/tofu.sh"), "plan"],
                env=dict(base_env, AUTHENTIK_TOFU_PORT_FORWARD="1"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_auth.returncode, 0, res_auth.stderr)
            auth_env = dict(line.split("=", 1) for line in res_auth.stdout.strip().splitlines())
            self.assertEqual(auth_env["VAULT_ADDR"], "https://openbao.apps.jseba.dev")
            self.assertNotIn("VAULT_CACERT", auth_env)
            self.assertEqual(auth_env["VAULT_TOKEN"], "short-lived-bao-token")
            self.assertEqual(auth_env["TF_VAR_authentik_token"], "authentik-api-token")
            self.assertEqual(auth_env["TF_VAR_authentik_url"], "http://127.0.0.1:48080")
            self.assertIn("bao:token revoke -self", events_log.read_text(encoding="utf-8"))

            for pid_str in pids_log.read_text(encoding="utf-8").splitlines():
                pid = int(pid_str)
                with self.assertRaises(ProcessLookupError, msg=f"leaked port-forward PID {pid}"):
                    os.kill(pid, 0)

    def test_tofu_gcp_fail_closed_live_jwks_check(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            mod_dir = tmp / "tofu/gcp"
            lib_dir = tmp / "tofu/lib"
            bin_dir = tmp / "bin"
            mod_dir.mkdir(parents=True)
            lib_dir.mkdir(parents=True)
            bin_dir.mkdir()
            shutil.copy2(ROOT / "tofu/lib/tofu-common.sh", lib_dir / "tofu-common.sh")
            shutil.copy2(ROOT / "tofu/gcp/tofu.sh", mod_dir / "tofu.sh")

            old_jwks = json.dumps({"keys": [{"kty": "RSA", "kid": "old-kid", "n": "aaa", "e": "AQAB"}]})
            new_jwks = json.dumps({"keys": [{"e": "AQAB", "n": "bbb", "kid": "new-kid", "kty": "RSA"}]})
            old_jwks_reordered = json.dumps(
                {"keys": [{"e": "AQAB", "n": "aaa", "kid": "old-kid", "kty": "RSA"}]},
                indent=2,
            )

            (mod_dir / "tfvars.sops.json").write_text(
                json.dumps(
                    {
                        "state_kms_key": "projects/p/locations/global/keyRings/r/cryptoKeys/k",
                        "project_id": "proj-from-sops",
                        "kubernetes_issuer": "https://[fd00::1]:10000",
                        "kubernetes_jwks_json": old_jwks,
                    }
                ),
                encoding="utf-8",
            )
            (bin_dir / "sops").write_text(
                "#!/bin/sh\nset -eu\nfor last; do :; done\ncat \"$last\"\n",
                encoding="utf-8",
            )
            (bin_dir / "tofu").write_text(
                "#!/bin/sh\necho \"TOFU_RAN:$*\"\n",
                encoding="utf-8",
            )
            (bin_dir / "kubectl").write_text(
                """#!/bin/sh
set -eu
if [ "${FAKE_KUBECTL_FAIL:-0}" = "1" ]; then
  echo "Unable to connect to the server" >&2
  exit 1
fi
case "$*" in
  */.well-known/openid-configuration*) printf '{"issuer":"%s"}\n' "${FAKE_LIVE_ISSUER}" ;;
  */openid/v1/jwks*) printf '%s\n' "${FAKE_LIVE_JWKS}" ;;
  *) exit 1 ;;
esac
""",
                encoding="utf-8",
            )
            for tool in ("sops", "tofu", "kubectl"):
                (bin_dir / tool).chmod(0o755)

            base_env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("TF_VAR_", "GCP_TOFU_SKIP_LIVE_JWKS_CHECK"))
            }
            base_env["PATH"] = f"{bin_dir}:{base_env.get('PATH', '')}"
            base_env["TMPDIR"] = "/tmp"
            base_env["FAKE_LIVE_ISSUER"] = "https://[fd00::1]:10000"
            base_env["FAKE_LIVE_JWKS"] = old_jwks_reordered

            # 1. Matching issuer + semantically identical JWKS (different whitespace/key order) passes.
            res_ok = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            self.assertIn("TOFU_RAN:", res_ok.stdout)

            # 2. Rotated live JWKS fails closed with refresh guidance.
            res_jwks_mismatch = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "apply"],
                env=dict(base_env, FAKE_LIVE_JWKS=new_jwks),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_jwks_mismatch.returncode, 0)
            self.assertIn("kubernetes_jwks_json mismatch", res_jwks_mismatch.stderr)
            self.assertIn("just gcp-refresh-jwks", res_jwks_mismatch.stderr)
            self.assertNotIn("TOFU_RAN:", res_jwks_mismatch.stdout)

            # 3. Issuer mismatch fails closed.
            res_issuer_mismatch = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=dict(base_env, FAKE_LIVE_ISSUER="https://[fd00::2]:10000"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_issuer_mismatch.returncode, 0)
            self.assertIn("kubernetes_issuer mismatch", res_issuer_mismatch.stderr)

            # 4. Unreachable cluster fails closed.
            res_offline = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=dict(base_env, FAKE_KUBECTL_FAIL="1"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_offline.returncode, 0)
            self.assertIn("fail-closed", res_offline.stderr)

            # 5. Caller TF_VAR_kubernetes_jwks_json override matching live cluster passes.
            res_override = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=dict(base_env, FAKE_LIVE_JWKS=new_jwks, TF_VAR_kubernetes_jwks_json=new_jwks),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_override.returncode, 0, res_override.stderr)
            self.assertIn("TOFU_RAN:", res_override.stdout)

            # 6. Explicit offline escape hatch warns loudly and proceeds.
            res_skip = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=dict(base_env, FAKE_KUBECTL_FAIL="1", GCP_TOFU_SKIP_LIVE_JWKS_CHECK="1"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_skip.returncode, 0, res_skip.stderr)
            self.assertIn("WARNING: skipping live Kubernetes OIDC issuer/JWKS verification", res_skip.stderr)
            self.assertIn("TOFU_RAN:", res_skip.stdout)

    def test_gcp_refresh_jwks_updates_only_oidc_fields_and_is_idempotent(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            stage_gcp = tmp / "tofu/gcp"
            bin_dir = tmp / "bin"
            stage_gcp.mkdir(parents=True)
            bin_dir.mkdir()
            shutil.copy2(ROOT / ".sops.yaml", tmp / ".sops.yaml")
            shutil.copy2(ROOT / "tofu/gcp/encrypt-secret.sh", stage_gcp / "encrypt-secret.sh")

            old_jwks = json.dumps({"keys": [{"kty": "RSA", "kid": "old-kid", "n": "aaa", "e": "AQAB"}]})
            new_jwks = json.dumps({"keys": [{"kty": "RSA", "kid": "new-kid", "n": "bbb", "e": "AQAB"}]})

            tfvars_path = stage_gcp / "tfvars.sops.json"
            initial_tfvars = {
                "state_kms_key": "projects/p/locations/global/keyRings/r/cryptoKeys/k",
                "project_id": "proj-1",
                "kubernetes_issuer": "https://[fd00::1]:10000",
                "kubernetes_jwks_json": old_jwks,
                "omni_operator_member": "user:op@example.com",
            }
            tfvars_path.write_text(json.dumps(initial_tfvars), encoding="utf-8")

            # Fake sops that passes JSON through on decrypt and uses real sops on encrypt,
            # so we can verify both payload preservation and real age encryption.
            real_sops = shutil.which("sops")
            self.assertIsNotNone(real_sops)
            (bin_dir / "sops").write_text(
                f"""#!/bin/sh
set -eu
for arg in "$@"; do
  if [ "$arg" = "--decrypt" ]; then
    for last; do :; done
    cat "$last"
    exit 0
  fi
done
exec "{real_sops}" "$@"
""",
                encoding="utf-8",
            )
            (bin_dir / "kubectl").write_text(
                """#!/bin/sh
set -eu
case "$*" in
  */.well-known/openid-configuration*) printf '{"issuer":"%s"}\n' "${FAKE_LIVE_ISSUER}" ;;
  */openid/v1/jwks*) printf '%s\n' "${FAKE_LIVE_JWKS}" ;;
  *) exit 1 ;;
esac
""",
                encoding="utf-8",
            )
            for tool in ("sops", "kubectl"):
                (bin_dir / tool).chmod(0o755)

            base_env = dict(
                os.environ,
                PATH=f"{bin_dir}:{os.environ.get('PATH', '')}",
                TMPDIR="/tmp",
                SKIP_DECRYPT_VERIFY="1",
                FAKE_LIVE_ISSUER="https://[fd00::1]:10000",
                FAKE_LIVE_JWKS=old_jwks,
            )

            # 1. No-op when issuer + JWKS already match.
            res_noop = subprocess.run(
                ["bash", str(stage_gcp / "encrypt-secret.sh"), "refresh-jwks", "sebalabs-kosmos-a"],
                cwd=tmp,
                env=base_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res_noop.returncode, 0, res_noop.stderr)
            self.assertIn("already matches live cluster", res_noop.stdout)
            self.assertEqual(json.loads(tfvars_path.read_text(encoding="utf-8")), initial_tfvars)

            # 2. Invalid/empty live JWKS fails closed without modifying tfvars.sops.json.
            res_bad = subprocess.run(
                ["bash", str(stage_gcp / "encrypt-secret.sh"), "refresh-jwks", "sebalabs-kosmos-a"],
                cwd=tmp,
                env=dict(base_env, FAKE_LIVE_JWKS='{"keys":[]}'),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(res_bad.returncode, 0)
            self.assertEqual(json.loads(tfvars_path.read_text(encoding="utf-8")), initial_tfvars)

            # 3. Changed issuer/JWKS re-encrypts tfvars.sops.json for all .sops.yaml age recipients,
            # preserving every non-OIDC key.
            res_upd = subprocess.run(
                ["bash", str(stage_gcp / "encrypt-secret.sh"), "refresh-jwks", "sebalabs-kosmos-a"],
                cwd=tmp,
                env=dict(base_env, FAKE_LIVE_ISSUER="https://[fd00::9]:10000", FAKE_LIVE_JWKS=new_jwks),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res_upd.returncode, 0, res_upd.stderr)
            self.assertIn("new-kid", res_upd.stdout)
            enc = json.loads(tfvars_path.read_text(encoding="utf-8"))
            self.assertEqual(
                sorted(k for k in enc if k != "sops"),
                sorted(initial_tfvars.keys()),
            )
            for k in initial_tfvars:
                self.assertTrue(enc[k].startswith("ENC[AES256_GCM,"), f"{k} not encrypted")
            sops_cfg = (ROOT / ".sops.yaml").read_text(encoding="utf-8")
            expected_recipients = set(re.findall(r"age1[0-9a-z]+", sops_cfg.split("creation_rules:", 1)[1]))
            self.assertEqual({e["recipient"] for e in enc["sops"]["age"]}, expected_recipients)


if __name__ == "__main__":
    unittest.main()
