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
        self.assertEqual(
            josh_entry.get("conditions"),
            [["AND", ["authentik_core.user", ["username", "josh_admin"]]]],
        )
        self.assertIn(
            "!Condition [AND, !Find [authentik_core.user, [username, josh_admin]]]",
            raw,
        )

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
        self.assertIn('path "oidc/data/*"', ob_pol)
        self.assertIn('path "oidc/metadata/*"', ob_pol)

        # 3. tofu/authentik publishes Grafana and Nautobot OIDC client secrets to OpenBao oidc/ mount.
        grafana_tf = (TOFU_AUTHENTIK / "grafana-pilot.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_kv_secret_v2" "grafana_pilot_oidc"', grafana_tf)
        self.assertIn('mount               = "oidc"', grafana_tf)
        self.assertIn('name                = "grafana"', grafana_tf)

        nautobot_tf = (TOFU_AUTHENTIK / "nautobot.tf").read_text(encoding="utf-8")
        self.assertIn('resource "vault_kv_secret_v2" "nautobot_oidc"', nautobot_tf)
        self.assertIn('mount               = "oidc"', nautobot_tf)
        self.assertIn('name                = "nautobot"', nautobot_tf)

        tofu_sh = (TOFU_AUTHENTIK / "tofu.sh").read_text(encoding="utf-8")
        common_sh = (ROOT / "tofu/lib/tofu-common.sh").read_text(encoding="utf-8")
        self.assertIn("tofu_openbao_login_k8s", tofu_sh)
        self.assertIn('export VAULT_TOKEN="$TOFU_BAO_TOKEN"', common_sh)
        self.assertIn("VAULT_TOKEN", common_sh.split("tofu_common_cleanup()", 1)[1].split("tofu_common_init()", 1)[0])
        for script in (TOFU_AUTHENTIK / "tofu.sh", ROOT / "tofu/lib/tofu-common.sh"):
            res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, timeout=5)
            self.assertEqual(res.returncode, 0, res.stderr)

        # 4. trust-manager Bundle/openbao-ca distributes openbao-ca to labeled monitoring and nautobot namespaces.
        pinned_ca = (ROOT / "k8s/bootstrap/secrets/openbao-ca.pem").read_text(encoding="utf-8").strip()
        res_trust = subprocess.run(
            ["yq", "eval-all", "-o=json", "[.]", str(ROOT / "k8s/bootstrap/secrets/openbao-trust.yaml")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        trust_docs = json.loads(res_trust.stdout)
        self.assertEqual(len(trust_docs), 1)
        bundle = trust_docs[0]
        self.assertEqual(bundle["kind"], "Bundle")
        self.assertEqual(bundle["metadata"]["name"], "openbao-ca")
        self.assertEqual(bundle["spec"]["sources"][0]["inLine"].strip(), pinned_ca)
        self.assertEqual(
            bundle["spec"]["target"]["namespaceSelector"]["matchLabels"],
            {"k8s.jseba.dev/openbao-ca": "true"},
        )
        for ns_path, ns_name in (
            (ROOT / "k8s/apps/monitoring/namespaces.yaml", "monitoring"),
            (ROOT / "k8s/apps/nautobot/namespaces.yaml", "nautobot"),
        ):
            res_ns = subprocess.run(
                ["yq", "eval-all", "-o=json", "[.]", str(ns_path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            ns_docs = {d["metadata"]["name"]: d for d in json.loads(res_ns.stdout) if d.get("kind") == "Namespace"}
            self.assertEqual(ns_docs[ns_name]["metadata"]["labels"]["k8s.jseba.dev/openbao-ca"], "true")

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
