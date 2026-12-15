"""Verify clean ownership boundary between Authentik Blueprints and tofu/authentik."""
from pathlib import Path
import json
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
OPENTOFU_BP = ROOT / "omni/authentik/opentofu-blueprint.yaml"
RBAC_BP = ROOT / "omni/authentik/rbac-blueprint.yaml"
AUTHENTIK_VALUES = ROOT / "omni/authentik/values.yaml"
TOFU_AUTHENTIK = ROOT / "tofu/authentik"


def yq_json(expr: str, path: Path):
    res = subprocess.run(
        ["yq", expr, "-o=json", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return json.loads(res.stdout)


def parse_blueprint_yaml(raw_yaml: str):
    # Replace Authentik YAML tags (!KeyOf, !File) with plain strings so yq can parse them.
    sanitized = re.sub(r"!(?:KeyOf|File)\s+", "", raw_yaml)
    res = subprocess.run(
        ["yq", "-o=json", "."],
        input=sanitized,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return json.loads(res.stdout)


class AuthentikReprovisioningBoundaryTests(unittest.TestCase):
    def test_values_mounts_both_blueprints(self):
        configmaps = yq_json(".blueprints.configMaps", AUTHENTIK_VALUES)
        self.assertEqual(
            configmaps,
            ["authentik-opentofu-blueprint", "authentik-rbac-blueprint"],
        )

    def test_opentofu_blueprint_has_zero_user_group_or_role_permissions(self):
        raw = yq_json('.data["opentofu-service-account.yaml"]', OPENTOFU_BP)
        bp = parse_blueprint_yaml(raw)
        entries = bp["entries"]
        self.assertEqual(
            [e.get("id") for e in entries],
            ["opentofu-role", "opentofu-user", "opentofu-token"],
        )
        perms = entries[0]["attrs"]["permissions"]
        forbidden_tokens = ("_user", "_group", "_role", "assign_role_permissions", "superuser")
        for perm in perms:
            for tok in forbidden_tokens:
                self.assertNotIn(tok, perm, f"unexpected privileged permission: {perm}")

    def test_rbac_blueprint_owns_operator_role_and_retires_pilot_fixtures(self):
        raw = yq_json('.data["rbac.yaml"]', RBAC_BP)
        bp = parse_blueprint_yaml(raw)
        entries = bp["entries"]

        role_entry = next(e for e in entries if e.get("model") == "authentik_rbac.role")
        self.assertEqual(role_entry["identifiers"]["name"], "OIDC Operator Pilot")
        self.assertEqual(
            role_entry["attrs"]["permissions"],
            ["authentik_rbac.access_admin_interface"],
        )

        josh_entry = next(
            e
            for e in entries
            if e.get("model") == "authentik_core.user"
            and e["identifiers"].get("username") == "josh_admin"
        )
        self.assertEqual(list(josh_entry["attrs"].keys()), ["roles"])
        self.assertEqual(josh_entry["attrs"]["roles"], ["oidc-operator-pilot-role"])

        absent_entries = [e for e in entries if e.get("state") == "absent"]
        absent_targets = {
            (e["model"], tuple(sorted(e["identifiers"].items()))) for e in absent_entries
        }
        self.assertEqual(
            absent_targets,
            {
                ("authentik_core.user", (("username", "grafana_pilot"),)),
                ("authentik_core.group", (("name", "Grafana Pilot"),)),
            },
        )

    def test_tofu_authentik_manages_no_users_groups_or_roles_and_only_singleton_import(self):
        tf_text = "\n".join(p.read_text() for p in sorted(TOFU_AUTHENTIK.glob("*.tf")))
        for forbidden_resource in (
            'resource "authentik_user"',
            'resource "authentik_group"',
            'resource "authentik_rbac_role"',
            'resource "authentik_rbac_permission_role"',
        ):
            self.assertNotIn(forbidden_resource, tf_text)

        imports = re.findall(r'import\s*\{[^}]*id\s*=\s*"([^"]+)"', tf_text, re.S)
        self.assertEqual(imports, ["system_settings"])

        self.assertFalse((TOFU_AUTHENTIK / "removed.tf").exists())
