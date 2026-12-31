"""Offline unit tests for Tier-0 tofu/aws-admin and Tier-1 tofu/aws OpenTofu roots and wrappers."""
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


class TofuAwsTests(unittest.TestCase):
    def test_scripts_parse_cleanly(self):
        for script in (
            ROOT / "tofu/bootstrap-aws-state.sh",
            TOFU_AWS_ADMIN / "tofu.sh",
            TOFU_AWS_ADMIN / "encrypt-secret.sh",
            TOFU_AWS / "tofu.sh",
        ):
            res = subprocess.run(
                ["bash", "-n", str(script)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res.returncode, 0, f"{script.relative_to(ROOT)}: {res.stderr}")

    def test_hcl_formatting_clean(self):
        for root_dir in (TOFU_AWS_ADMIN, TOFU_AWS):
            res = subprocess.run(
                ["tofu", f"-chdir={root_dir}", "fmt", "-check", "-recursive"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, f"unformatted HCL in {root_dir}:\n{res.stdout}\n{res.stderr}")

    def test_structured_sebalabs_naming_no_pet_names(self):
        paths = (
            sorted(TOFU_AWS_ADMIN.glob("*"))
            + sorted(TOFU_AWS.glob("*"))
            + [ROOT / "tofu/bootstrap-aws-state.sh"]
        )
        for path in paths:
            if path.is_dir() or path.name.endswith(".sops.json") or path.name == ".terraform.lock.hcl":
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(
                "kosmos",
                text.lower(),
                f"{path.relative_to(ROOT)} still references retired 'kosmos' name",
            )

    def test_state_backend_and_client_side_kms_encryption(self):
        for root_dir, expected_key, expect_us_east_1 in (
            (TOFU_AWS_ADMIN, "aws-admin/terraform.tfstate", True),
            (TOFU_AWS, "aws/terraform.tfstate", False),
        ):
            versions = (root_dir / "versions.tf").read_text(encoding="utf-8")
            self.assertIn('backend "s3"', versions)
            self.assertIn('bucket       = "sebalabs-tofu-state-530259686333"', versions)
            self.assertIn(f'key          = "{expected_key}"', versions)
            self.assertIn("use_lockfile = true", versions)
            self.assertIn("encrypt      = true", versions)
            if expect_us_east_1:
                self.assertIn('alias               = "us_east_1"', versions)
            else:
                self.assertNotIn('alias               = "us_east_1"', versions)

            encryption = (root_dir / "encryption.tf").read_text(encoding="utf-8")
            self.assertIn('key_provider "aws_kms" "state"', encryption)
            self.assertIn('method "aes_gcm" "state"', encryption)
            self.assertEqual(encryption.count("enforced = true"), 2)

    def test_tier1_aws_root_has_zero_sops_or_tier0_resources(self):
        self.assertEqual(list(TOFU_AWS.glob("*.sops.*")), [])
        self.assertFalse((TOFU_AWS / "encrypt-secret.sh").exists())
        tier1_hcl = "\n".join(p.read_text(encoding="utf-8") for p in sorted(TOFU_AWS.glob("*.tf")))
        for forbidden in (
            'resource "aws_kms_key"',
            'resource "aws_cloudtrail"',
            'resource "aws_iam_openid_connect_provider"',
            'resource "aws_route53_zone"',
            'resource "aws_secretsmanager_secret"',
            'resource "aws_secretsmanager_secret_version"',
            "gitops_manifests",
            "sebalabs-k8s-openbao-backups",
            "sebalabs-k8s-etcd-backups",
        ):
            self.assertNotIn(forbidden, tier1_hcl, f"Tier-0 resource leaked into tofu/aws: {forbidden}")
        tier1_sh = (TOFU_AWS / "tofu.sh").read_text(encoding="utf-8")
        self.assertNotIn("sops", tier1_sh)
        self.assertNotIn("kubectl", tier1_sh)

    def test_write_only_ephemeral_secrets_and_oidc_oac_hardening(self):
        variables = (TOFU_AWS_ADMIN / "variables.tf").read_text(encoding="utf-8")
        secrets = (TOFU_AWS_ADMIN / "secrets.tf").read_text(encoding="utf-8")
        oidc = (TOFU_AWS_ADMIN / "oidc.tf").read_text(encoding="utf-8")
        audit = (TOFU_AWS_ADMIN / "audit.tf").read_text(encoding="utf-8")

        self.assertGreaterEqual(variables.count("ephemeral   = true"), 7)
        self.assertIn("secret_string_wo", secrets)
        self.assertIn("secret_string_wo_version", secrets)
        self.assertNotIn("secret_string =", secrets)

        self.assertIn("aws_cloudfront_origin_access_control", oidc)
        self.assertIn("block_public_policy     = true", oidc)
        self.assertIn("aws_iam_openid_connect_provider", oidc)
        self.assertIn('url            = "https://token.actions.githubusercontent.com"', oidc)

        self.assertIn("is_multi_region_trail         = true", audit)
        self.assertIn("enable_log_file_validation    = true", audit)
        self.assertIn("provider    = aws.us_east_1", audit)
        self.assertIn("breakglass-admin", audit)

    def test_tofu_aws_wrapper_fail_closed_jwks_and_secret_loading(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            mod_dir = tmp / "tofu/aws-admin"
            lib_dir = tmp / "tofu/lib"
            bin_dir = tmp / "bin"
            mod_dir.mkdir(parents=True)
            lib_dir.mkdir(parents=True)
            bin_dir.mkdir()
            shutil.copy2(ROOT / "tofu/lib/tofu-common.sh", lib_dir / "tofu-common.sh")
            shutil.copy2(TOFU_AWS_ADMIN / "tofu.sh", mod_dir / "tofu.sh")

            old_jwks = json.dumps({"keys": [{"kty": "RSA", "kid": "old-kid", "n": "aaa", "e": "AQAB"}]})
            new_jwks = json.dumps({"keys": [{"e": "AQAB", "n": "bbb", "kid": "new-kid", "kty": "RSA"}]})
            old_jwks_reordered = json.dumps(
                {"keys": [{"e": "AQAB", "n": "aaa", "kid": "old-kid", "kty": "RSA"}]},
                indent=2,
            )

            (mod_dir / "tfvars.sops.json").write_text(
                json.dumps(
                    {
                        "state_kms_key_id": "arn:aws:kms:us-west-2:530259686333:key/00000000-0000-0000-0000-000000000000",
                        "kubernetes_jwks_json": old_jwks,
                    }
                ),
                encoding="utf-8",
            )
            (bin_dir / "sops").write_text(
                '#!/bin/sh\nset -eu\nfor last; do :; done\ncat "$last"\n',
                encoding="utf-8",
            )
            (bin_dir / "tofu").write_text(
                '#!/bin/sh\necho "TOFU_RAN:$*"\nenv | grep -E "^(AWS_PROFILE|TF_VAR_)=" | sort || true\n',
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
                if not k.startswith(("TF_VAR_", "AWS_TOFU_SKIP_LIVE_JWKS_CHECK", "AWS_PROFILE"))
            }
            base_env["PATH"] = f"{bin_dir}:{base_env.get('PATH', '')}"
            base_env["TMPDIR"] = "/tmp"
            base_env["FAKE_LIVE_JWKS"] = old_jwks_reordered

            res_ok = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=base_env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            self.assertIn("TOFU_RAN:", res_ok.stdout)
            self.assertIn("AWS_PROFILE=sebalabs-admin", res_ok.stdout)

            res_mismatch = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "apply"],
                env=dict(base_env, FAKE_LIVE_JWKS=new_jwks),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_mismatch.returncode, 0)
            self.assertIn("kubernetes_jwks_json mismatch", res_mismatch.stderr)
            self.assertIn("just aws-refresh-jwks", res_mismatch.stderr)

            res_offline = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=dict(base_env, FAKE_KUBECTL_FAIL="1"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_offline.returncode, 0)
            self.assertIn("fail-closed", res_offline.stderr)

            res_skip = subprocess.run(
                ["bash", str(mod_dir / "tofu.sh"), "plan"],
                env=dict(base_env, FAKE_KUBECTL_FAIL="1", AWS_TOFU_SKIP_LIVE_JWKS_CHECK="1"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_skip.returncode, 0, res_skip.stderr)
            self.assertIn("WARNING: skipping live Kubernetes JWKS verification", res_skip.stderr)

    @unittest.skipUnless(
        shutil.which("sops") and shutil.which("age-plugin-se") and shutil.which("age-plugin-yubikey"),
        "requires sops with macOS Secure Enclave and YubiKey age plugins",
    )
    def test_aws_refresh_jwks_is_idempotent_and_encrypts_for_all_recipients(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            stage_aws = tmp / "tofu/aws-admin"
            bin_dir = tmp / "bin"
            stage_aws.mkdir(parents=True)
            bin_dir.mkdir()
            shutil.copy2(ROOT / ".sops.yaml", tmp / ".sops.yaml")
            shutil.copy2(TOFU_AWS_ADMIN / "encrypt-secret.sh", stage_aws / "encrypt-secret.sh")

            old_jwks = json.dumps({"keys": [{"kty": "RSA", "kid": "old-kid", "n": "aaa", "e": "AQAB"}]})
            new_jwks = json.dumps({"keys": [{"kty": "RSA", "kid": "new-kid", "n": "bbb", "e": "AQAB"}]})

            tfvars_path = stage_aws / "tfvars.sops.json"
            initial_tfvars = {
                "state_kms_key_id": "arn:aws:kms:us-west-2:530259686333:key/00000000-0000-0000-0000-000000000000",
                "kubernetes_jwks_json": old_jwks,
            }
            tfvars_path.write_text(json.dumps(initial_tfvars), encoding="utf-8")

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
                FAKE_LIVE_JWKS=old_jwks,
            )

            res_noop = subprocess.run(
                ["bash", str(stage_aws / "encrypt-secret.sh"), "refresh-jwks", "k8s-admin"],
                cwd=tmp,
                env=base_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res_noop.returncode, 0, res_noop.stderr)
            self.assertIn("already matches live cluster", res_noop.stdout)

            res_upd = subprocess.run(
                ["bash", str(stage_aws / "encrypt-secret.sh"), "refresh-jwks", "k8s-admin"],
                cwd=tmp,
                env=dict(base_env, FAKE_LIVE_JWKS=new_jwks),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res_upd.returncode, 0, res_upd.stderr)
            self.assertIn("new-kid", res_upd.stdout)
            enc = json.loads(tfvars_path.read_text(encoding="utf-8"))
            self.assertEqual(sorted(k for k in enc if k != "sops"), sorted(initial_tfvars.keys()))
            for k in initial_tfvars:
                self.assertTrue(enc[k].startswith("ENC[AES256_GCM,"), f"{k} not encrypted")
            sops_cfg = (ROOT / ".sops.yaml").read_text(encoding="utf-8")
            expected_recipients = set(re.findall(r"age1[0-9a-z]+", sops_cfg.split("creation_rules:", 1)[1]))
            self.assertEqual({e["recipient"] for e in enc["sops"]["age"]}, expected_recipients)


if __name__ == "__main__":
    unittest.main()
