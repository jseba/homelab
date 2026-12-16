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

    def test_openbao_tfvars_sops_encrypted_for_all_recipients(self):
        sops_cfg = (ROOT / ".sops.yaml").read_text(encoding="utf-8")
        expected_recipients = set(re.findall(r"age1[0-9a-z]+", sops_cfg.split("creation_rules:", 1)[1]))
        self.assertGreaterEqual(len(expected_recipients), 3)

        openbao_tfvars = ROOT / "tofu/openbao/tfvars.sops.json"
        self.assertTrue(openbao_tfvars.is_file(), "missing tofu/openbao/tfvars.sops.json")
        ob_data = json.loads(openbao_tfvars.read_text(encoding="utf-8"))
        self.assertEqual(sorted(k for k in ob_data if k != "sops"), ["state_kms_key"])
        self.assertTrue(ob_data["state_kms_key"].startswith("ENC[AES256_GCM,"))
        self.assertEqual({entry["recipient"] for entry in ob_data["sops"]["age"]}, expected_recipients)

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
            (tmp / "omni/secrets").mkdir(parents=True)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()

            shutil.copy2(ROOT / "tofu/lib/tofu-common.sh", tmp / "tofu/lib/tofu-common.sh")
            shutil.copy2(ROOT / "tofu/openbao/tofu.sh", tmp / "tofu/openbao/tofu.sh")
            shutil.copy2(ROOT / "tofu/authentik/tofu.sh", tmp / "tofu/authentik/tofu.sh")
            (tmp / "omni/secrets/openbao-ca.pem").write_text("DUMMY-CA\n", encoding="utf-8")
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

            # 2. tofu/openbao plan uses openbao-tofu, starts & cleans up port-forward, revokes token
            res_plan = subprocess.run(
                ["bash", str(tmp / "tofu/openbao/tofu.sh"), "plan"],
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_plan.returncode, 0, res_plan.stderr)
            plan_env = dict(line.split("=", 1) for line in res_plan.stdout.strip().splitlines())
            self.assertEqual(plan_env["VAULT_ADDR"], "https://127.0.0.1:48200")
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

            # 4. tofu/authentik plan with AUTHENTIK_TOFU_PORT_FORWARD=1 forwards both OpenBao and Authentik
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
            self.assertEqual(auth_env["VAULT_ADDR"], "https://127.0.0.1:48200")
            self.assertEqual(auth_env["VAULT_TOKEN"], "short-lived-bao-token")
            self.assertEqual(auth_env["TF_VAR_authentik_token"], "authentik-api-token")
            self.assertEqual(auth_env["TF_VAR_authentik_url"], "http://127.0.0.1:48080")
            self.assertIn("bao:token revoke -self", events_log.read_text(encoding="utf-8"))

            for pid_str in pids_log.read_text(encoding="utf-8").splitlines():
                pid = int(pid_str)
                with self.assertRaises(ProcessLookupError, msg=f"leaked port-forward PID {pid}"):
                    os.kill(pid, 0)


if __name__ == "__main__":
    unittest.main()
