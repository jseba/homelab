"""Validate Git Forge & CI (LAB-126) AWS, OpenBao, Authentik, and SeaweedFS foundations."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOFU_AWS = ROOT / "tofu/aws"
TOFU_OPENBAO = ROOT / "tofu/openbao"
TOFU_AUTHENTIK = ROOT / "tofu/authentik"


class GitForgeFoundationsTests(unittest.TestCase):
    def test_aws_oidc_registers_all_forgejo_woodpecker_and_publisher_subjects(self):
        oidc_tf = (TOFU_AWS / "oidc.tf").read_text(encoding="utf-8")
        expected_subjects = {
            "forgejo_backup": "system:serviceaccount:forgejo:forgejo-db",
            "forgejo_restore": "system:serviceaccount:forgejo-restore:forgejo-db-restore",
            "forgejo_git_backup": "system:serviceaccount:forgejo:forgejo-git-backup",
            "woodpecker_backup": "system:serviceaccount:woodpecker:woodpecker-db",
            "woodpecker_restore": "system:serviceaccount:woodpecker-restore:woodpecker-db-restore",
            "gitops_publisher": "system:serviceaccount:woodpecker-gitops-publish:ecr-publisher",
        }
        for key, subject in expected_subjects.items():
            self.assertRegex(
                oidc_tf,
                rf'{re.escape(key)}\s*=\s*"{re.escape(subject)}"',
                f"missing IRSA subject {key} -> {subject}",
            )

    def test_aws_backups_provision_forgejo_and_woodpecker_buckets_and_scoped_git_backup_role(self):
        backups_tf = (TOFU_AWS / "backups.tf").read_text(encoding="utf-8")
        for expected in (
            'bucket         = "sebalabs-k8s-forgejo-backups-${var.aws_account_id}"',
            'bucket         = "sebalabs-k8s-woodpecker-backups-${var.aws_account_id}"',
            'git_repos_age  = 30',
            'prefix = "git-repos/"',
            'role_name = "sebalabs-k8s-forgejo-backup"',
            'role_name = "sebalabs-k8s-forgejo-restore"',
            'role_name = "sebalabs-k8s-woodpecker-backup"',
            'role_name = "sebalabs-k8s-woodpecker-restore"',
            'name               = "sebalabs-k8s-forgejo-git-backup"',
        ):
            self.assertIn(expected, backups_tf)

        # forgejo-git-backup must be write-only under git-repos/* with zero read or delete rights.
        git_policy_match = re.search(
            r'data "aws_iam_policy_document" "forgejo_git_backup" \{(.*?)\n\}',
            backups_tf,
            re.S,
        )
        self.assertIsNotNone(git_policy_match)
        git_policy = git_policy_match.group(1)
        self.assertIn('${aws_s3_bucket.backups["forgejo"].arn}/git-repos/*', git_policy)
        self.assertIn('"s3:PutObject"', git_policy)
        self.assertNotIn('"s3:DeleteObject"', git_policy)
        self.assertNotIn('"s3:GetObject"', git_policy)

    def test_aws_ecr_and_kms_scope_gitops_publisher_exclusively_to_gitops_repo_and_cosign_key(self):
        kms_tf = (TOFU_AWS / "kms.tf").read_text(encoding="utf-8")
        self.assertIn('resource "aws_kms_key" "gitops_cosign"', kms_tf)
        self.assertIn('key_usage                = "SIGN_VERIFY"', kms_tf)
        self.assertIn('customer_master_key_spec = "ECC_NIST_P256"', kms_tf)
        self.assertIn('name          = "alias/sebalabs-k8s-gitops-cosign"', kms_tf)

        ecr_tf = (TOFU_AWS / "ecr.tf").read_text(encoding="utf-8")
        self.assertIn('name               = "sebalabs-k8s-gitops-publisher"', ecr_tf)
        self.assertIn("local.k8s_subjects.gitops_publisher", ecr_tf)
        self.assertIn('resource "aws_iam_role_policy" "k8s_gitops_cosign"', ecr_tf)
        self.assertIn('resource "aws_iam_role_policy" "github_gitops_cosign"', ecr_tf)

        # Negative-auth: k8s_gitops_publisher must not receive S3, Secrets Manager, or non-gitops ECR rights.
        k8s_pub_section = ecr_tf.split('resource "aws_iam_role" "k8s_gitops_publisher"', 1)[1].split(
            "# Flux source-controller", 1
        )[0]
        for forbidden in ("secretsmanager", "s3:", "nautobot", "cluster_autoscaler"):
            self.assertNotIn(forbidden, k8s_pub_section)

        outputs_tf = (TOFU_AWS / "outputs.tf").read_text(encoding="utf-8")
        for expected_output in (
            'output "gitops_cosign_kms_key_id"',
            'output "gitops_cosign_kms_key_arn"',
            'output "gitops_cosign_kms_alias"',
            "k8s_gitops_publisher",
            "forgejo_git_backup",
        ):
            self.assertIn(expected_output, outputs_tf)

    def test_openbao_policies_isolate_forgejo_and_woodpecker_readers(self):
        policies_tf = (TOFU_OPENBAO / "policies.tf").read_text(encoding="utf-8")
        self.assertRegex(
            policies_tf,
            r'eso-openbao-forgejo\s*=\s*\{[^}]*namespace\s*=\s*"forgejo"[^}]*kv_path\s*=\s*"services/forgejo/\*"',
        )
        self.assertRegex(
            policies_tf,
            r'eso-openbao-woodpecker\s*=\s*\{[^}]*namespace\s*=\s*"woodpecker"[^}]*kv_path\s*=\s*"services/woodpecker/\*"',
        )
        # Woodpecker reader must never be granted oidc/ or forgejo/ paths.
        woodpecker_override = re.search(r"eso-openbao-woodpecker\s*=\s*<<-", policies_tf)
        self.assertIsNone(woodpecker_override, "eso-openbao-woodpecker should remain scoped strictly to kv/services/woodpecker/*")

    def test_authentik_forgejo_provider_publishes_secret_to_openbao_and_keeps_rbac_boundary(self):
        forgejo_tf = (TOFU_AUTHENTIK / "forgejo.tf").read_text(encoding="utf-8")
        for expected in (
            'client_id                  = "kosmos-forgejo"',
            'client_type                = "confidential"',
            'url               = "https://git.apps.jseba.dev/user/oauth2/authentik/callback"',
            'toset(["openid", "profile", "email"])',
            'slug               = "forgejo"',
            'meta_launch_url    = "https://git.apps.jseba.dev/"',
            'mount               = "oidc"',
            'name                = "forgejo"',
            "fetch_certificate = false",
            "fetch_key         = false",
        ):
            self.assertIn(expected, forgejo_tf)


if __name__ == "__main__":
    unittest.main()
