"""Verify clean ownership boundary between Authentik Blueprints and tofu/authentik."""
from pathlib import Path
import json
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
OPENTOFU_BP = ROOT / "k8s/apps/authentik/opentofu-blueprint.yaml"
RBAC_BP = ROOT / "k8s/apps/authentik/rbac-blueprint.yaml"
AUTHENTIK_VALUES = ROOT / "k8s/apps/authentik/values.yaml"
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
    # Replace Authentik YAML tags (!KeyOf, !File, !Condition, !Find) so yq can parse them.
    sanitized = re.sub(r"!(?:KeyOf|File|Condition|Find)\s+", "", raw_yaml)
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

        role_entry = next(
            e
            for e in entries
            if e.get("model") == "authentik_rbac.role" and e.get("state") != "absent"
        )
        self.assertEqual(role_entry["identifiers"]["name"], "Homelab Daily Admin")
        perms = role_entry["attrs"]["permissions"]
        self.assertIn("authentik_rbac.access_admin_interface", perms)
        self.assertIn("authentik_core.view_user", perms)
        self.assertIn("authentik_core.view_group", perms)
        self.assertIn("authentik_providers_oauth2.change_oauth2provider", perms)
        forbidden_daily_admin_perms = (
            "add_user",
            "change_user",
            "delete_user",
            "impersonate",
            "add_group",
            "change_group",
            "delete_group",
            "add_role",
            "change_role",
            "delete_role",
            "assign_role_permissions",
            "add_token",
            "change_token",
            "delete_token",
            "add_blueprintinstance",
            "change_blueprintinstance",
            "delete_blueprintinstance",
            "superuser",
        )
        for perm in perms:
            for forbidden in forbidden_daily_admin_perms:
                self.assertNotIn(
                    forbidden,
                    perm,
                    f"daily admin role must not allow privilege escalation via {perm}",
                )

        group_entries = [
            e
            for e in entries
            if e.get("model") == "authentik_core.group" and e.get("state") != "absent"
        ]
        self.assertEqual(
            {g["identifiers"]["name"] for g in group_entries},
            {
                "forgejo-users",
                "forgejo-admins",
                "forgejo-sebalabs-owners",
                "forgejo-sebalabs-maintainers",
                "platform-admins",
                "grafana-viewers",
                "grafana-admins",
                "k8s-admins",
                "zot-admins",
            },
        )
        for g in group_entries:
            self.assertIs(g["attrs"]["is_superuser"], False, g["identifiers"]["name"])

        josh_admin_entry = next(
            e
            for e in entries
            if e.get("model") == "authentik_core.user"
            and e["identifiers"].get("username") == "josh_admin"
        )
        self.assertEqual(set(josh_admin_entry["attrs"].keys()), {"roles", "groups"})
        self.assertEqual(josh_admin_entry["attrs"]["roles"], ["homelab-daily-admin-role"])
        self.assertEqual(
            josh_admin_entry["attrs"]["groups"],
            [
                "forgejo-users-group",
                "forgejo-admins-group",
                "forgejo-sebalabs-owners-group",
                "platform-admins-group",
                "grafana-viewers-group",
                "grafana-admins-group",
                "k8s-admins-group",
                "zot-admins-group",
            ],
        )
        self.assertEqual(
            josh_admin_entry.get("conditions"),
            [["AND", ["authentik_core.user", ["username", "josh_admin"]]]],
        )
        self.assertIn(
            "!Condition [AND, !Find [authentik_core.user, [username, josh_admin]]]",
            raw,
        )

        josh_entry = next(
            e
            for e in entries
            if e.get("model") == "authentik_core.user"
            and e["identifiers"].get("username") == "josh"
        )
        self.assertEqual(set(josh_entry["attrs"].keys()), {"roles", "groups"})
        self.assertEqual(josh_entry["attrs"]["roles"], [])
        self.assertEqual(
            josh_entry["attrs"]["groups"],
            [
                "forgejo-users-group",
                "forgejo-sebalabs-maintainers-group",
                "grafana-viewers-group",
            ],
        )
        self.assertEqual(
            josh_entry.get("conditions"),
            [["AND", ["authentik_core.user", ["username", "josh"]]]],
        )
        self.assertIn(
            "!Condition [AND, !Find [authentik_core.user, [username, josh]]]",
            raw,
        )

        absent_entries = [e for e in entries if e.get("state") == "absent"]
        absent_targets = {
            (e["model"], tuple(sorted(e["identifiers"].items()))) for e in absent_entries
        }
        self.assertEqual(
            absent_targets,
            {
                ("authentik_rbac.role", (("name", "OIDC Operator Pilot"),)),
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

    def test_oidc_secrets_published_to_openbao_and_synced_via_eso(self):
        # 1. OpenBao root defines dedicated oidc KV v2 mount (cas_required = false) while preserving kv CAS.
        ob_main = (ROOT / "tofu/openbao/main.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_mount" "oidc"', ob_main)
        self.assertIn('path    = "oidc"', ob_main)
        self.assertRegex(
            ob_main,
            r'resource\s+"vault_kv_secret_backend_v2"\s+"config"\s*\{[^}]*cas_required\s*=\s*true',
        )
        self.assertRegex(
            ob_main,
            r'resource\s+"vault_kv_secret_backend_v2"\s+"oidc_config"\s*\{[^}]*cas_required\s*=\s*false',
        )

        # 2. OpenBao policies grant authentik-tofu write only on oidc/* and scoped ESO readers per app.
        ob_pol = (ROOT / "tofu/openbao/policies.tf").read_text(encoding="utf-8")
        self.assertIn('eso-openbao-monitoring = {', ob_pol)
        self.assertIn('eso-openbao-nautobot = {', ob_pol)
        self.assertIn('eso-openbao-forgejo = {', ob_pol)
        self.assertIn('eso-openbao-woodpecker = {', ob_pol)
        self.assertIn('eso-openbao-zot = {', ob_pol)
        self.assertIn('path "oidc/data/*"', ob_pol)
        self.assertIn('path "oidc/metadata/*"', ob_pol)
        self.assertIn('path "oidc/data/forgejo"', ob_pol)
        self.assertIn('path "oidc/data/zot"', ob_pol)

        # 3. tofu/authentik publishes Grafana, Nautobot, and Forgejo OIDC client secrets to OpenBao oidc/ mount.
        grafana_tf = (TOFU_AUTHENTIK / "grafana-pilot.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_kv_secret_v2" "grafana_pilot_oidc"', grafana_tf)
        self.assertIn('mount               = "oidc"', grafana_tf)
        self.assertIn('name                = "grafana"', grafana_tf)

        nautobot_tf = (TOFU_AUTHENTIK / "nautobot.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_kv_secret_v2" "nautobot_oidc"', nautobot_tf)
        self.assertIn('mount               = "oidc"', nautobot_tf)
        self.assertIn('name                = "nautobot"', nautobot_tf)

        forgejo_tf = (TOFU_AUTHENTIK / "forgejo.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_kv_secret_v2" "forgejo_oidc"', forgejo_tf)
        self.assertIn('mount               = "oidc"', forgejo_tf)
        self.assertIn('name                = "forgejo"', forgejo_tf)
        self.assertIn("https://git.apps.jseba.dev/user/oauth2/authentik/callback", forgejo_tf)

        zot_tf = (TOFU_AUTHENTIK / "zot.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_kv_secret_v2" "zot_oidc"', zot_tf)
        self.assertIn('mount               = "oidc"', zot_tf)
        self.assertIn('name                = "zot"', zot_tf)
        self.assertIn("https://registry.apps.jseba.dev/zot/auth/callback/openid", zot_tf)

        tofu_sh = (TOFU_AUTHENTIK / "tofu.sh").read_text(encoding="utf-8")
        common_sh = (ROOT / "tofu/lib/tofu-common.sh").read_text(encoding="utf-8")
        self.assertIn("tofu_openbao_login_k8s", tofu_sh)
        self.assertIn('export VAULT_TOKEN="$TOFU_BAO_TOKEN"', common_sh)
        self.assertIn("VAULT_TOKEN", common_sh.split("tofu_common_cleanup()", 1)[1].split("tofu_common_init()", 1)[0])
        for script in (TOFU_AUTHENTIK / "tofu.sh", ROOT / "tofu/lib/tofu-common.sh"):
            res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, timeout=5)
            self.assertEqual(res.returncode, 0, res.stderr)

        # 4. OpenBao serves publicly trusted Let's Encrypt TLS on openbao.apps.jseba.dev (no trust-manager bundle).
        self.assertFalse((ROOT / "k8s/bootstrap/secrets/openbao-ca.pem").exists())
        self.assertFalse((ROOT / "k8s/bootstrap/secrets/openbao-trust.yaml").exists())
        tls_docs = json.loads(
            subprocess.run(
                ["yq", "eval-all", "-o=json", "[.]", str(ROOT / "k8s/bootstrap/secrets/openbao-tls.yaml")],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            ).stdout
        )
        cert = next(d for d in tls_docs if d.get("kind") == "Certificate")
        self.assertEqual(cert["metadata"]["name"], "openbao-tls")
        self.assertEqual(cert["spec"]["dnsNames"], ["openbao.apps.jseba.dev"])

        # 5. Grafana and Nautobot ESO manifests sync cleanly from OpenBao oidc/ mount.
        for manifest, ns, role, es_name, target_key, remote_key in (
            (
                ROOT / "k8s/apps/monitoring/grafana-oidc-secret.yaml",
                "monitoring",
                "eso-openbao-monitoring",
                "grafana-authentik-pilot",
                "client-secret",
                "grafana",
            ),
            (
                ROOT / "k8s/apps/nautobot/oidc-secret.yaml",
                "nautobot",
                "eso-openbao-nautobot",
                "nautobot-oidc",
                "NAUTOBOT_OIDC_CLIENT_SECRET",
                "nautobot",
            ),
        ):
            res_m = subprocess.run(
                ["yq", "eval-all", "-o=json", "[.]", str(manifest)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            docs = json.loads(res_m.stdout)
            sa = next(d for d in docs if d.get("kind") == "ServiceAccount")
            self.assertIs(sa["automountServiceAccountToken"], False)
            store = next(d for d in docs if d.get("kind") == "SecretStore")
            self.assertEqual(store["metadata"]["namespace"], ns)
            self.assertEqual(store["metadata"]["name"], "openbao-oidc")
            self.assertEqual(store["spec"]["provider"]["vault"]["path"], "oidc")
            self.assertEqual(store["spec"]["provider"]["vault"]["auth"]["kubernetes"]["role"], role)
            es = next(d for d in docs if d.get("kind") == "ExternalSecret")
            self.assertEqual(es["metadata"]["name"], es_name)
            self.assertEqual(es["spec"]["target"]["creationPolicy"], "Orphan")
            self.assertEqual(es["spec"]["target"]["deletionPolicy"], "Retain")
            self.assertEqual(
                es["spec"]["data"],
                [
                    {
                        "secretKey": target_key,
                        "remoteRef": {
                            "key": remote_key,
                            "property": "client_secret",
                            "decodingStrategy": "None",
                        },
                    }
                ],
            )
