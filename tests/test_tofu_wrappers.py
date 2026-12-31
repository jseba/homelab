"""Unit tests for shared OpenTofu wrappers (tofu-common.sh, tofu-aws, tofu-openbao, tofu-authentik)."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TofuWrapperTests(unittest.TestCase):
    def test_wrapper_scripts_parse_cleanly(self):
        for script in (
            ROOT / "tofu/lib/tofu-common.sh",
            ROOT / "tofu/aws-admin/tofu.sh",
            ROOT / "tofu/aws/tofu.sh",
            ROOT / "tofu/openbao/tofu.sh",
            ROOT / "tofu/authentik/tofu.sh",
            ROOT / "tofu/forgejo/tofu.sh",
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
        for root_name in ("aws", "openbao", "authentik", "forgejo"):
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

    def test_openbao_and_authentik_wrappers_manage_port_forwards_and_tokens(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            (tmp / "tofu/lib").mkdir(parents=True)
            (tmp / "tofu/openbao").mkdir(parents=True)
            (tmp / "tofu/authentik").mkdir(parents=True)
            (tmp / "tofu/forgejo").mkdir(parents=True)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()

            shutil.copy2(ROOT / "tofu/lib/tofu-common.sh", tmp / "tofu/lib/tofu-common.sh")
            shutil.copy2(ROOT / "tofu/openbao/tofu.sh", tmp / "tofu/openbao/tofu.sh")
            shutil.copy2(ROOT / "tofu/authentik/tofu.sh", tmp / "tofu/authentik/tofu.sh")
            shutil.copy2(ROOT / "tofu/forgejo/tofu.sh", tmp / "tofu/forgejo/tofu.sh")

            events_log = tmp / "events.log"
            pids_log = tmp / "pf.pids"

            (bin_dir / "kubectl").write_text(
                f"""#!/bin/sh
set -eu
for arg in "$@"; do
  if [ "$arg" = "port-forward" ]; then
    echo "$$" >> "{pids_log}"
    case "$*" in
      *0:80*) echo "Forwarding from 127.0.0.1:48080 -> 80" ;;
      *0:3000*) echo "Forwarding from 127.0.0.1:43000 -> 3000" ;;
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
            (bin_dir / "tofu").write_text(
                """#!/bin/sh
env | grep -E '^(VAULT_|TF_VAR_|TF_ENCRYPTION=)' | sort || true
""",
                encoding="utf-8",
            )
            for tool in ("kubectl", "bao", "tofu"):
                (bin_dir / tool).chmod(0o755)

            base_env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("TF_VAR_", "VAULT_", "BAO_", "TF_ENCRYPTION"))
            }
            base_env["PATH"] = f"{bin_dir}:{base_env.get('PATH', '')}"
            base_env["TMPDIR"] = "/tmp"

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
            events = events_log.read_text(encoding="utf-8")
            self.assertIn("role=openbao-tofu ", events)
            self.assertIn("bao:token revoke -self", events)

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

            events_log.unlink()
            res_fj = subprocess.run(
                ["bash", str(tmp / "tofu/forgejo/tofu.sh"), "plan"],
                env=dict(base_env, FORGEJO_TOFU_PORT_FORWARD="1"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_fj.returncode, 0, res_fj.stderr)
            fj_env = dict(line.split("=", 1) for line in res_fj.stdout.strip().splitlines())
            self.assertEqual(fj_env["VAULT_ADDR"], "https://openbao.apps.jseba.dev")
            self.assertEqual(fj_env["VAULT_TOKEN"], "short-lived-bao-token")
            self.assertEqual(fj_env["TF_VAR_forgejo_api_token"], "authentik-api-token")
            self.assertEqual(fj_env["TF_VAR_forgejo_host"], "http://127.0.0.1:43000")
            fj_events = events_log.read_text(encoding="utf-8")
            self.assertIn("role=forgejo-tofu ", fj_events)
            self.assertIn("bao:token revoke -self", fj_events)

            for pid_str in pids_log.read_text(encoding="utf-8").splitlines():
                pid = int(pid_str)
                with self.assertRaises(ProcessLookupError, msg=f"leaked port-forward PID {pid}"):
                    os.kill(pid, 0)


if __name__ == "__main__":
    unittest.main()
