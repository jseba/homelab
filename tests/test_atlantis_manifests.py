"""Validate isolated 4-root Atlantis manifests, locked workflows, and gate scripts (LAB-150)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ATLANTIS_DIR = ROOT / "k8s/apps/atlantis"
EXPECTED_ROOTS = ("aws", "openbao", "authentik", "forgejo")


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return [d for d in json.loads(res.stdout) if isinstance(d, dict)]


class AtlantisManifestTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("kubectl"), "kubectl not installed")
    def test_kustomize_builds_cleanly_with_zero_private_keys_and_no_external_ingress(self):
        res = subprocess.run(
            ["kubectl", "kustomize", str(ATLANTIS_DIR)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.strip())
        self.assertNotRegex(res.stdout, r"-----BEGIN ([A-Z0-9 ]+ )?PRIVATE KEY-----")
        # ClusterIP-only Web UI: never expose an HTTPRoute, Ingress, or LoadBalancer.
        self.assertNotIn("kind: HTTPRoute", res.stdout)
        self.assertNotIn("kind: Ingress", res.stdout)
        self.assertNotIn("type: LoadBalancer", res.stdout)

    def test_namespace_enforces_psa_restricted(self):
        ns = yq_docs(ATLANTIS_DIR / "namespaces.yaml")[0]
        self.assertEqual(ns["metadata"]["name"], "atlantis")
        labels = ns["metadata"]["labels"]
        self.assertEqual(labels["pod-security.kubernetes.io/enforce"], "restricted")
        self.assertEqual(labels["pod-security.kubernetes.io/audit"], "restricted")
        self.assertEqual(labels["pod-security.kubernetes.io/warn"], "restricted")

    def test_four_isolated_workloads_enforce_psa_irsa_webhook_and_openbao_boundaries(self):
        docs = yq_docs(ATLANTIS_DIR / "workloads.yaml")
        sas = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "ServiceAccount"}
        svcs = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "Service"}
        deps = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "Deployment"}

        expected_names = {f"atlantis-{r}" for r in EXPECTED_ROOTS}
        self.assertEqual(set(sas.keys()), expected_names)
        self.assertEqual(set(svcs.keys()), expected_names)
        self.assertEqual(set(deps.keys()), expected_names)

        for root in EXPECTED_ROOTS:
            name = f"atlantis-{root}"
            self.assertIs(sas[name]["automountServiceAccountToken"], False)
            self.assertEqual(svcs[name]["spec"]["type"], "ClusterIP")

            pod = deps[name]["spec"]["template"]["spec"]
            self.assertEqual(pod["serviceAccountName"], name)
            self.assertIs(pod["automountServiceAccountToken"], False)
            self.assertEqual(pod["imagePullSecrets"], [{"name": "forgejo-oci-pull"}, {"name": "zot-oci-pull"}])
            self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
            self.assertEqual(pod["securityContext"]["runAsUser"], 1000)
            self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

            c = pod["containers"][0]
            self.assertRegex(c["image"], r"^git\.apps\.jseba\.dev/sebalabs/atlantis:main@sha256:[0-9a-f]{64}$")
            self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])

            args = set(c["args"])
            for flag in (
                f"--atlantis-url=http://{name}.atlantis.svc.cluster.local:4141",
                f"--repo-config=/etc/atlantis/repos/repos-{root}.yaml",
                "--repo-allowlist=git.apps.jseba.dev/sebalabs/homelab",
                "--allow-fork-prs=false",
                "--automerge=true",
                "--disable-automerge-label=no-automerge",
                "--silence-no-projects=true",
                "--silence-vcs-status-no-projects=true",
            ):
                self.assertIn(flag, args, f"{name} missing flag {flag}")

            env = {e["name"]: e for e in c["env"]}
            self.assertEqual(env["AWS_ROLE_ARN"]["value"], f"arn:aws:iam::530259686333:role/sebalabs-{name}")
            self.assertEqual(
                env["ATLANTIS_GITEA_WEBHOOK_SECRET"]["valueFrom"]["secretKeyRef"]["name"],
                f"atlantis-webhook-{root}",
            )

            vol_names = {v["name"] for v in pod["volumes"]}
            self.assertIn("aws-token", vol_names)
            if root == "aws":
                self.assertNotIn("openbao-token", vol_names, "atlantis-aws must mount zero OpenBao tokens")
                self.assertNotIn("OPENBAO_ADDR", env)
            else:
                self.assertIn("openbao-token", vol_names)
                self.assertEqual(env["OPENBAO_ADDR"]["value"], "https://openbao.apps.jseba.dev:8200")

    def test_locked_server_repos_and_per_root_atlantis_yaml_configs(self):
        cfg_docs = {d["metadata"]["name"]: d for d in yq_docs(ATLANTIS_DIR / "config.yaml")}
        repos_cm = cfg_docs["atlantis-repos"]["data"]
        for root in EXPECTED_ROOTS:
            raw_repo = repos_cm[f"repos-{root}.yaml"]
            parsed = json.loads(
                subprocess.run(
                    ["yq", "-o=json", "."],
                    input=raw_repo,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=5,
                ).stdout
            )
            repo_cfg = parsed["repos"][0]
            self.assertEqual(repo_cfg["id"], "git.apps.jseba.dev/sebalabs/homelab")
            self.assertEqual(repo_cfg["repo_config_file"], f"tofu/{root}/atlantis.yaml")
            self.assertIs(repo_cfg["allow_custom_workflows"], False)
            self.assertEqual(repo_cfg["allowed_overrides"], [])
            self.assertEqual(repo_cfg["apply_requirements"], ["approved", "mergeable", "undiverged"])
            self.assertIs(repo_cfg["delete_source_branch_on_merge"], True)

            wf = parsed["workflows"][root]
            self.assertEqual(wf["plan"]["steps"][0]["run"], "/etc/atlantis/scripts/require-platform-admin.sh plan")
            self.assertEqual(wf["plan"]["steps"][1]["run"], f"/etc/atlantis/scripts/run-tofu.sh {root} plan")
            self.assertEqual(wf["apply"]["steps"][0]["run"], "/etc/atlantis/scripts/require-platform-admin.sh apply")
            self.assertEqual(wf["apply"]["steps"][1]["run"], f"/etc/atlantis/scripts/run-tofu.sh {root} apply")

            # Repo-side per-root config must point at repo-relative tofu/<root> with autoplan disabled.
            repo_yaml = yq_docs(ROOT / f"tofu/{root}/atlantis.yaml")[0]
            self.assertEqual(repo_yaml["version"], 3)
            self.assertIs(repo_yaml["automerge"], True)
            self.assertEqual(len(repo_yaml["projects"]), 1)
            proj = repo_yaml["projects"][0]
            self.assertEqual(proj["name"], root)
            self.assertEqual(proj["dir"], f"tofu/{root}")
            self.assertIs(proj["autoplan"]["enabled"], False)

    def test_network_policies_isolate_atlantis_aws_from_openbao_and_admit_only_forgejo_ingress(self):
        docs = {d["metadata"]["name"]: d for d in yq_docs(ATLANTIS_DIR / "network-policy.yaml")}
        deny = docs["atlantis-default-deny"]
        self.assertEqual(deny["spec"]["ingress"], [])
        self.assertEqual(deny["spec"]["egress"], [])

        common = docs["atlantis-common"]
        self.assertEqual(len(common["spec"]["ingress"]), 1)
        self.assertEqual(
            common["spec"]["ingress"][0]["fromEndpoints"][0]["matchLabels"]["app.kubernetes.io/name"],
            "forgejo",
        )

        ob_egress = docs["atlantis-openbao-egress"]
        allowed_ob_roots = set(ob_egress["spec"]["endpointSelector"]["matchExpressions"][0]["values"])
        self.assertEqual(allowed_ob_roots, {"openbao", "authentik", "forgejo"})
        self.assertNotIn("aws", allowed_ob_roots)

        # OpenBao server ingress must match the exact same 3 roots (never atlantis-aws).
        ob_ing = yq_docs(ROOT / "k8s/bootstrap/secrets/openbao-network.yaml")[0]
        atl_endpoints = [
            ep["matchLabels"].get("atlantis.sebalabs.internal/root")
            for ep in ob_ing["spec"]["ingress"][0]["fromEndpoints"]
            if ep["matchLabels"].get("io.kubernetes.pod.namespace") == "atlantis"
        ]
        self.assertEqual(set(atl_endpoints), {"openbao", "authentik", "forgejo"})

    def test_require_platform_admin_and_run_tofu_scripts_enforce_gates_and_scrub_secrets(self):
        cfg_docs = {d["metadata"]["name"]: d for d in yq_docs(ATLANTIS_DIR / "config.yaml")}
        scripts = cfg_docs["atlantis-scripts"]["data"]

        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            gate = tmp / "require-platform-admin.sh"
            runner = tmp / "run-tofu.sh"
            gate.write_text(scripts["require-platform-admin.sh"], encoding="utf-8")
            runner.write_text(scripts["run-tofu.sh"], encoding="utf-8")
            gate.chmod(0o755)
            runner.chmod(0o755)

            for s in (gate, runner):
                res = subprocess.run(["bash", "-n", str(s)], capture_output=True, text=True, timeout=5)
                self.assertEqual(res.returncode, 0, f"{s.name}: {res.stderr}")

            # Drift guard: ATLANTIS_PLATFORM_ADMINS default must match Authentik rbac-blueprint.yaml.
            bp_raw = yq_docs(ROOT / "k8s/apps/authentik/rbac-blueprint.yaml")[0]["data"]["rbac.yaml"]
            bp_sanitized = re.sub(r"!(?:KeyOf|File|Condition|Find)\s+", "", bp_raw)
            bp = json.loads(
                subprocess.run(
                    ["yq", "-o=json", "."],
                    input=bp_sanitized,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=5,
                ).stdout
            )
            bp_admins = {
                e["identifiers"]["username"]
                for e in bp["entries"]
                if e.get("model") == "authentik_core.user"
                and "platform-admins-group" in (e.get("attrs", {}).get("groups") or [])
            }
            m = re.search(r'ATLANTIS_PLATFORM_ADMINS:-([^}"]+)', scripts["require-platform-admin.sh"])
            self.assertIsNotNone(m)
            gate_admins = {u.strip() for u in m.group(1).split(",") if u.strip()}
            self.assertEqual(gate_admins, bp_admins)

            # Fake curl serving Forgejo API responses based on URL and env toggles.
            (bin_dir / "curl").write_text(
                """#!/bin/sh
set -eu
for last; do :; done
case "$last" in
  */pulls/42/reviews*)
    printf '%s\n' "${FAKE_REVIEWS}"
    ;;
  */pulls/42)
    printf '%s\n' "${FAKE_PR}"
    ;;
  */commits/abc123/status*)
    printf '%s\n' "${FAKE_STATUS}"
    ;;
  *)
    echo "unexpected curl url: $last" >&2
    exit 1
    ;;
esac
""",
                encoding="utf-8",
            )
            (bin_dir / "tofu").write_text(
                """#!/bin/sh
set -eu
if [ "$1" = "plan" ]; then
  env | grep -E '^ATLANTIS_GITEA_(TOKEN|WEBHOOK_SECRET)=' && { echo "LEAKED_SECRET" >&2; exit 99; } || true
  echo "TOFU_PLAN_OK"
fi
""",
                encoding="utf-8",
            )
            (bin_dir / "curl").chmod(0o755)
            (bin_dir / "tofu").chmod(0o755)

            base_env = {
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                "TMPDIR": "/tmp",
                "ATLANTIS_GITEA_BASE_URL": "https://git.apps.jseba.dev",
                "ATLANTIS_GITEA_TOKEN": "fake-bot-token",
                "ATLANTIS_GITEA_WEBHOOK_SECRET": "fake-webhook-secret",
                "BASE_REPO_OWNER": "sebalabs",
                "BASE_REPO_NAME": "homelab",
                "PULL_NUM": "42",
                "HEAD_COMMIT": "abc123",
                "PLANFILE": str(tmp / "test.tfplan"),
                "FAKE_PR": json.dumps({"number": 42, "requested_reviewers_teams": []}),
                "FAKE_REVIEWS": json.dumps([
                    {
                        "id": 10,
                        "state": "APPROVED",
                        "dismissed": False,
                        "stale": False,
                        "commit_id": "abc123",
                        "submitted_at": "2026-12-31T10:00:00Z",
                        "user": {"login": "josh_admin"},
                    }
                ]),
                "FAKE_STATUS": json.dumps({
                    "statuses": [{"context": "ci/woodpecker/pr/infra-validate", "status": "success"}]
                }),
            }

            # 1. Daily user josh must be denied on plan.
            r_josh = subprocess.run(
                [str(gate), "plan"],
                env=dict(base_env, USER_NAME="josh"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(r_josh.returncode, 0)
            self.assertIn("not an authorized @sebalabs/platform-admins member", r_josh.stderr)

            # 2. josh_admin allowed on plan.
            r_plan = subprocess.run(
                [str(gate), "plan"],
                env=dict(base_env, USER_NAME="josh_admin"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(r_plan.returncode, 0, r_plan.stderr)

            # 2b. apply denied while CODEOWNERS platform-admins review request is still pending.
            r_pending_team = subprocess.run(
                [str(gate), "apply"],
                env=dict(
                    base_env,
                    USER_NAME="josh_admin",
                    FAKE_PR=json.dumps({"number": 42, "requested_reviewers_teams": [{"name": "platform-admins"}]}),
                ),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(r_pending_team.returncode, 0)
            self.assertIn("pending @sebalabs/platform-admins CODEOWNERS review request", r_pending_team.stderr)

            # 3. apply denied when only non-admin approved or review is stale.
            r_stale = subprocess.run(
                [str(gate), "apply"],
                env=dict(
                    base_env,
                    USER_NAME="josh_admin",
                    FAKE_REVIEWS=json.dumps([
                        {
                            "id": 10,
                            "state": "APPROVED",
                            "dismissed": False,
                            "stale": True,
                            "commit_id": "abc123",
                            "submitted_at": "2026-12-31T10:00:00Z",
                            "user": {"login": "josh_admin"},
                        }
                    ]),
                ),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(r_stale.returncode, 0)
            self.assertIn("requires a current, non-stale APPROVED review", r_stale.stderr)

            # 4. apply denied when Woodpecker CI status is pending.
            r_pending_ci = subprocess.run(
                [str(gate), "apply"],
                env=dict(
                    base_env,
                    USER_NAME="josh_admin",
                    FAKE_STATUS=json.dumps({
                        "statuses": [{"context": "ci/woodpecker/pr/infra-validate", "status": "pending"}]
                    }),
                ),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(r_pending_ci.returncode, 0)
            self.assertIn("Woodpecker CI checks are not all passing", r_pending_ci.stderr)

            # 5. apply allowed when actor + approver in platform-admins and CI green.
            r_apply = subprocess.run(
                [str(gate), "apply"],
                env=dict(base_env, USER_NAME="josh_admin"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(r_apply.returncode, 0, r_apply.stderr)
            self.assertIn("Authorized: actor='josh_admin', approver='josh_admin'", r_apply.stdout)

            # 6. run-tofu.sh must scrub ATLANTIS_GITEA_TOKEN and ATLANTIS_GITEA_WEBHOOK_SECRET.
            r_run = subprocess.run(
                [str(runner), "aws", "plan"],
                env=dict(base_env, USER_NAME="josh_admin"),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(r_run.returncode, 0, r_run.stderr)
            self.assertIn("TOFU_PLAN_OK", r_run.stdout)


if __name__ == "__main__":
    unittest.main()
