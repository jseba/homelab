"""Validate Project Zot OCI registry (ADR 0004 / LAB-156) cloud, OIDC, OpenBao, and SeaweedFS foundations."""
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOFU_AWS_ADMIN = ROOT / "tofu/aws-admin"
TOFU_OPENBAO = ROOT / "tofu/openbao"
TOFU_AUTHENTIK = ROOT / "tofu/authentik"


class ZotFoundationsTests(unittest.TestCase):
    def test_tofu_roots_format_cleanly(self):
        for root_dir in (TOFU_AWS_ADMIN, TOFU_OPENBAO, TOFU_AUTHENTIK):
            res = subprocess.run(
                ["tofu", f"-chdir={root_dir}", "fmt", "-check", "-recursive"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, f"unformatted HCL in {root_dir}:\n{res.stdout}\n{res.stderr}")

    def test_aws_oci_cosign_kms_key_and_isolated_irsa_publisher(self):
        oidc_tf = (TOFU_AWS_ADMIN / "oidc.tf").read_text(encoding="utf-8")
        self.assertRegex(
            oidc_tf,
            r'oci_publisher\s*=\s*"system:serviceaccount:woodpecker-registry-publish:oci-publisher"',
        )

        kms_tf = (TOFU_AWS_ADMIN / "kms.tf").read_text(encoding="utf-8")
        self.assertIn('resource "aws_kms_key" "oci_cosign"', kms_tf)
        self.assertIn('name          = "alias/sebalabs-k8s-oci-cosign"', kms_tf)
        self.assertIn('resource "aws_iam_role" "k8s_oci_publisher"', kms_tf)
        self.assertIn('name               = "sebalabs-k8s-oci-publisher"', kms_tf)
        self.assertIn("local.k8s_subjects.oci_publisher", kms_tf)

        oci_section = kms_tf.split('resource "aws_kms_key" "oci_cosign"', 1)[1]
        self.assertIn('key_usage                = "SIGN_VERIFY"', oci_section)
        self.assertIn('customer_master_key_spec = "ECC_NIST_P256"', oci_section)
        self.assertIn("prevent_destroy = true", oci_section)
        self.assertIn("resources = [aws_kms_key.oci_cosign.arn]", oci_section)

        # Negative-auth: oci_publisher must never touch gitops_cosign, ECR, S3, or Secrets Manager.
        for forbidden in (
            "aws_kms_key.gitops_cosign",
            "ecr:",
            "s3:",
            "secretsmanager:",
            "openbao_seal",
        ):
            self.assertNotIn(forbidden, oci_section, f"unexpected privilege in oci_cosign/k8s_oci_publisher: {forbidden}")

        # Tier-0 Atlantis IAM boundary must protect sebelabs-k8s-oci-publisher from mutation.
        atlantis_tf = (TOFU_AWS_ADMIN / "atlantis.tf").read_text(encoding="utf-8")
        protected_roles = re.search(r"tier0_protected_iam_role_arns\s*=\s*\[(.*?)\]", atlantis_tf, re.S)
        self.assertIsNotNone(protected_roles)
        self.assertIn("aws_iam_role.k8s_oci_publisher.arn", protected_roles.group(1))

        outputs_tf = (TOFU_AWS_ADMIN / "outputs.tf").read_text(encoding="utf-8")
        for expected_output in (
            'output "oci_cosign_kms_key_id"',
            'output "oci_cosign_kms_key_arn"',
            'output "oci_cosign_kms_alias"',
            "k8s_oci_publisher",
        ):
            self.assertIn(expected_output, outputs_tf)

    def test_openbao_policy_isolates_zot_reader_to_zot_kv_and_oidc_secret(self):
        policies_tf = (TOFU_OPENBAO / "policies.tf").read_text(encoding="utf-8")
        self.assertRegex(
            policies_tf,
            r'eso-openbao-zot\s*=\s*\{[^}]*namespace\s*=\s*"zot"[^}]*service_account\s*=\s*"eso-openbao"[^}]*mount\s*=\s*"kv"[^}]*kv_path\s*=\s*"services/zot/\*"',
        )
        zot_override = re.search(r"eso-openbao-zot\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(zot_override)
        body = zot_override.group(1)
        self.assertIn('local.service_reader_policies["eso-openbao-zot"]', body)
        self.assertIn('path "oidc/data/zot"', body)
        for forbidden in ("forgejo", "woodpecker", "seaweedfs", "atlantis", "ci/"):
            self.assertNotIn(forbidden, body)

        # SeaweedFS ESO reads the single OpenTofu-managed Zot S3 secret without touching Zot pull/OIDC.
        seaweedfs_override = re.search(r"eso-openbao-seaweedfs\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(seaweedfs_override)
        sf_body = seaweedfs_override.group(1)
        self.assertIn('local.service_reader_policies["eso-openbao-seaweedfs"]', sf_body)
        self.assertIn('path "kv/data/services/zot/s3"', sf_body)
        for forbidden in ("services/zot/pull", "services/zot/*", "oidc/"):
            self.assertNotIn(forbidden, sf_body)

        # OpenTofu plan roles must never gain read access to kv/data/*; apply roles stay write-only on services/zot/*.
        plan_policy = re.search(r"openbao_tofu_plan_base_policy\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(plan_policy)
        self.assertNotIn("kv/data/", plan_policy.group(1))
        self.assertIn('path "kv/metadata/services/zot/*" { capabilities = ["read"] }', plan_policy.group(1))

        apply_policy = re.search(r"openbao_tofu_apply_policy\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(apply_policy)
        self.assertIn('path "kv/data/services/zot/*" { capabilities = ["create", "update"] }', apply_policy.group(1))
        self.assertIn(
            'path "kv/metadata/services/zot/*" { capabilities = ["create", "read", "update"] }',
            apply_policy.group(1),
        )
        self.assertNotRegex(apply_policy.group(1), r'kv/data/services/zot/\*[^}]*"(read|delete)"')

    def test_openbao_zot_secrets_are_ephemeral_and_write_only(self):
        zot_secrets_tf = (TOFU_OPENBAO / "zot_secrets.tf").read_text(encoding="utf-8")
        for expected in (
            'ephemeral "random_bytes" "zot_s3_access_key"',
            'ephemeral "random_bytes" "zot_s3_secret_key"',
            'ephemeral "random_password" "zot_pull_token"',
            'resource "vault_kv_secret_v2" "zot_s3"',
            'resource "vault_kv_secret_v2" "zot_pull"',
            'name                = "services/zot/s3"',
            'name                = "services/zot/pull"',
            "disable_read        = true",
            "delete_all_versions = false",
            "cas = tostring(local.zot_s3_secret_version - 1)",
            "cas = tostring(local.zot_pull_secret_version - 1)",
            "data_json_wo_version =",
            "data_json_wo = jsonencode(",
            "prevent_destroy = true",
            'username = "zot-pull"',
            "bcrypt(ephemeral.random_password.zot_pull_token.result, 12)",
        ):
            self.assertIn(expected, zot_secrets_tf)

        # Must never persist plaintext secret payloads in state via data_json or non-ephemeral random resources,
        # and must pass CAS via `options` (top-level `cas` is ignored by KV v2 per terraform-provider-vault#1727).
        self.assertNotRegex(zot_secrets_tf, r"\bdata_json\s*=")
        self.assertNotRegex(zot_secrets_tf, r'resource\s+"random_')
        self.assertNotRegex(zot_secrets_tf, r"(?m)^  cas\s*=")

    def test_authentik_zot_provider_publishes_secret_to_openbao_without_rbac_mutation(self):
        zot_tf = (TOFU_AUTHENTIK / "zot.tf").read_text(encoding="utf-8")
        for expected in (
            'client_id                  = "kosmos-zot"',
            'client_type                = "confidential"',
            'url               = "https://registry.apps.jseba.dev/zot/auth/callback/openid"',
            'toset(["openid", "profile", "email"])',
            'slug               = "zot"',
            'meta_launch_url    = "https://registry.apps.jseba.dev/"',
            'mount               = "oidc"',
            'name                = "zot"',
            "fetch_certificate = false",
            "fetch_key         = false",
        ):
            self.assertIn(expected, zot_tf)


if __name__ == "__main__":
    unittest.main()
