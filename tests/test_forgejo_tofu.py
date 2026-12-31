"""Verify tofu/forgejo OpenTofu root boundaries, safety guardrails, and OpenBao wiring (LAB-147)."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOFU_FORGEJO = ROOT / "tofu/forgejo"


class ForgejoTofuTests(unittest.TestCase):
    def test_provider_pinned_and_api_token_ephemeral(self):
        versions = (TOFU_FORGEJO / "versions.tf").read_text(encoding="utf-8")
        self.assertIn('source  = "svalabs/forgejo"', versions)
        self.assertIn('version = "= 1.7.1"', versions)
        self.assertIn('key          = "forgejo/terraform.tfstate"', versions)

        providers = (TOFU_FORGEJO / "providers.tf").read_text(encoding="utf-8")
        self.assertIn('default     = "https://git.apps.jseba.dev"', providers)
        self.assertRegex(
            providers,
            r'variable\s+"forgejo_api_token"\s*\{[^}]*sensitive\s*=\s*true[^}]*ephemeral\s*=\s*true',
        )

    def test_ownership_boundaries_and_safety_guardrails(self):
        tf_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(TOFU_FORGEJO.glob("*.tf")))

        # Must never manage human OIDC users, break-glass forgejo-admin, Owners team, or PAT resources.
        for forbidden in (
            'resource "forgejo_personal_access_token"',
            'login                 = "josh"',
            'login                 = "josh_admin"',
            'login                 = "forgejo-admin"',
            'login                 = "forgejo-tofu"',
            'name                      = "Owners"',
        ):
            self.assertNotIn(forbidden, tf_text)

        # Canonical repository must archive on destroy; service users must deactivate on destroy and ignore password drift.
        repos = (TOFU_FORGEJO / "repositories.tf").read_text(encoding="utf-8")
        self.assertRegex(repos, r"archive_on_destroy\s*=\s*true")
        self.assertRegex(repos, r"has_actions\s*=\s*false")
        self.assertRegex(repos, r"has_packages\s*=\s*true")

        users = (TOFU_FORGEJO / "users.tf").read_text(encoding="utf-8")
        self.assertEqual(users.count("deactivate_on_destroy = true"), 3)
        self.assertEqual(users.count("ignore_changes = [password, must_change_password]"), 3)
        self.assertIn('login                 = "atlantis-bot"', users)

        teams = (TOFU_FORGEJO / "teams.tf").read_text(encoding="utf-8")
        self.assertIn('data "forgejo_organization" "sebalabs"', teams)
        self.assertIn('resource "forgejo_team" "maintainers"', teams)
        self.assertIn('resource "forgejo_team" "platform_admins"', teams)
        self.assertIn('resource "forgejo_team" "atlantis"', teams)
        self.assertIn('"repo.packages" = "read"', teams)
        self.assertIn('"repo.packages" = "write"', teams)
        # Human/OIDC team memberships must never be managed by forgejo_team_member.
        self.assertNotIn("forgejo_team.maintainers.id", teams)
        self.assertNotIn("forgejo_team.platform_admins.id", teams)

        bp = (TOFU_FORGEJO / "branch_protections.tf").read_text(encoding="utf-8")
        self.assertRegex(bp, r'branch_name\s*=\s*"main"')
        self.assertRegex(bp, r"required_approvals\s*=\s*1")
        self.assertRegex(bp, r"block_on_official_review_requests\s*=\s*true")
        self.assertRegex(bp, r'status_check_contexts\s*=\s*\["ci/woodpecker/pr/\*"\]')

        codeowners = (ROOT / "CODEOWNERS").read_text(encoding="utf-8")
        for expected_rule in (
            r"^(\.(forgejo|gitea|github)/|docs/)?CODEOWNERS$ @sebalabs/platform-admins",
            r"^\.sops\.yaml$ @sebalabs/platform-admins",
            r"^k8s/bootstrap/.* @sebalabs/platform-admins",
            r"^k8s/apps/authentik/.* @sebalabs/platform-admins",
            r"^k8s/apps/forgejo/.* @sebalabs/platform-admins",
            r"^k8s/apps/atlantis/.* @sebalabs/platform-admins",
            r"^\.woodpecker/.* @sebalabs/platform-admins",
            r"^\.github/.* @sebalabs/platform-admins",
            r"^tofu/.* @sebalabs/platform-admins",
        ):
            self.assertIn(expected_rule, codeowners)

        ci_sec = (TOFU_FORGEJO / "ci_secrets.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_kv_secret_v2" "ci_placeholders"', ci_sec)
        self.assertIn('mount               = "ci"', ci_sec)
        self.assertIn("shared/branches/_placeholder", ci_sec)
        self.assertIn("shared/protected/_placeholder", ci_sec)
        self.assertIn("orgs/${org}/branches/_placeholder", ci_sec)
        self.assertIn("repos/${slug}/tags/_placeholder", ci_sec)

    def test_openbao_identity_and_policy_wired_for_forgejo_tofu(self):
        res = subprocess.run(
            ["yq", "eval-all", "-o=json", "[.]", str(ROOT / "k8s/bootstrap/secrets/openbao-identities.yaml")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        docs = [d for d in json.loads(res.stdout) if isinstance(d, dict)]
        sa = next(
            d
            for d in docs
            if d.get("kind") == "ServiceAccount"
            and d["metadata"]["namespace"] == "openbao-admin"
            and d["metadata"]["name"] == "forgejo-tofu"
        )
        self.assertIs(sa["automountServiceAccountToken"], False)

        ob_pol = (ROOT / "tofu/openbao/policies.tf").read_text(encoding="utf-8")
        self.assertIn("forgejo-tofu = {", ob_pol)
        self.assertIn('kv_path         = "services/forgejo/tofu"', ob_pol)
        self.assertIn("woodpecker-openbao-bridge = {", ob_pol)
        self.assertIn('path "ci/data/shared/*"', ob_pol)
        self.assertIn('path "ci/data/orgs/sebalabs/*"', ob_pol)
        self.assertIn('path "ci/data/repos/sebalabs/*"', ob_pol)
        self.assertIn('path "ci/data/repos/+/+/+/_placeholder"', ob_pol)
        self.assertNotIn('path "ci/data/*" {\n      capabilities = ["create", "read"', ob_pol)

        ob_main = (ROOT / "tofu/openbao/main.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_mount" "ci"', ob_main)
        self.assertIn('path    = "ci"', ob_main)

        justfile = (ROOT / "justfile").read_text(encoding="utf-8")
        self.assertIn("tofu-forgejo *args:", justfile)
        self.assertIn("@bash tofu/forgejo/tofu.sh", justfile)

        prov_script = ROOT / "scripts/provision-forgejo-tofu.sh"
        self.assertTrue(prov_script.exists())
        res_bash = subprocess.run(["bash", "-n", str(prov_script)], capture_output=True, text=True, timeout=5)
        self.assertEqual(res_bash.returncode, 0, res_bash.stderr)

        atl_prov_script = ROOT / "scripts/provision-atlantis-forgejo.sh"
        self.assertTrue(atl_prov_script.exists())
        res_atl = subprocess.run(["bash", "-n", str(atl_prov_script)], capture_output=True, text=True, timeout=5)
        self.assertEqual(res_atl.returncode, 0, res_atl.stderr)

        # OpenBao must isolate per-root Atlantis identities and grant zero access to atlantis-aws.
        for role_name in (
            "eso-openbao-atlantis",
            "atlantis-openbao-plan",
            "atlantis-openbao-apply",
            "atlantis-authentik",
            "atlantis-forgejo",
        ):
            self.assertIn(role_name, ob_pol)
        self.assertNotIn("atlantis-aws", ob_pol)

        # Tier-0 tofu/aws-admin must own Atlantis IRSA roles and IAM Permission Boundaries.
        atl_aws = (ROOT / "tofu/aws-admin/atlantis.tf").read_text(encoding="utf-8")
        for expected in (
            'name        = "sebalabs-atlantis-aws-boundary"',
            'name        = "sebalabs-atlantis-workload-role-boundary"',
            "DenyTier0S3AndCrossRootState",
            "DenyGitopsEcr",
            "DenyTier0IamRolesAndPolicies",
            "RequireWorkloadBoundaryOnRoleCreateOrUpdate",
            'system:serviceaccount:atlantis:atlantis-aws',
            'system:serviceaccount:atlantis:atlantis-openbao',
            'system:serviceaccount:atlantis:atlantis-authentik',
            'system:serviceaccount:atlantis:atlantis-forgejo',
        ):
            self.assertIn(expected, atl_aws)


if __name__ == "__main__":
    unittest.main()
