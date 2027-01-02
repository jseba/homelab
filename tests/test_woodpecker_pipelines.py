"""Validate modular .woodpecker/ CI pipelines and break-glass-only GitHub Actions workflow (LAB-133)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
WOODPECKER_DIR = ROOT / ".woodpecker"
GH_WORKFLOW = ROOT / ".github/workflows/publish-gitops-oci.yml"


def yq_doc(path: Path) -> dict:
    res = subprocess.run(
        ["yq", "eval", "-o=json", ".", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return json.loads(res.stdout)


class WoodpeckerPipelineTests(unittest.TestCase):
    def test_all_ten_modular_pipelines_exist_and_pin_digests(self):
        expected = {
            "k8s-validate.yaml",
            "infra-validate.yaml",
            "idrac-externalgrpc.yaml",
            "woodpecker-openbao-bridge.yaml",
            "toolchain-validate.yaml",
            "atlantis-image-validate.yaml",
            "publish-gitops-oci.yaml",
            "publish-toolchain-oci.yaml",
            "publish-bridge-oci.yaml",
            "publish-atlantis-oci.yaml",
        }
        actual = {p.name for p in WOODPECKER_DIR.glob("*.yaml")}
        self.assertEqual(actual, expected)

        for name in sorted(expected):
            doc = yq_doc(WOODPECKER_DIR / name)
            self.assertIn("when", doc, name)
            self.assertIn("labels", doc, name)
            self.assertEqual(doc["labels"]["platform"], "linux/amd64", name)
            for step in doc["steps"]:
                self.assertIn("@sha256:", step["image"], f"{name}:{step['name']} must be digest-pinned")

    def test_validation_pipelines_target_general_pool_and_path_filters(self):
        k8s_doc = yq_doc(WOODPECKER_DIR / "k8s-validate.yaml")
        self.assertEqual(k8s_doc["labels"]["role"], "general")
        pr_rule = next(r for r in k8s_doc["when"] if r.get("event") == "pull_request")
        self.assertIn("k8s/**", pr_rule["path"]["include"])
        self.assertTrue(all(s["image"].startswith("git.apps.jseba.dev/sebalabs/homelab-ci:") for s in k8s_doc["steps"]))

        infra_doc = yq_doc(WOODPECKER_DIR / "infra-validate.yaml")
        self.assertEqual(infra_doc["labels"]["role"], "general")
        infra_pr = next(r for r in infra_doc["when"] if r.get("event") == "pull_request")
        self.assertTrue({"ansible/**", "tofu/**", "scripts/**", "tests/**"}.issubset(set(infra_pr["path"]["include"])))
        self.assertTrue(all(s["image"].startswith("git.apps.jseba.dev/sebalabs/homelab-ci:") for s in infra_doc["steps"]))

        go_doc = yq_doc(WOODPECKER_DIR / "idrac-externalgrpc.yaml")
        self.assertEqual(go_doc["labels"]["role"], "general")
        go_pr = next(r for r in go_doc["when"] if r.get("event") == "pull_request")
        self.assertIn("services/idrac-externalgrpc/**", go_pr["path"]["include"])
        self.assertTrue(go_doc["steps"][0]["image"].startswith("ghcr.io/ko-build/ko:"))
        cmds = "\n".join(go_doc["steps"][0]["commands"])
        self.assertIn("go test -race", cmds)
        self.assertIn("/ko-app/ko build", cmds)

        br_doc = yq_doc(WOODPECKER_DIR / "woodpecker-openbao-bridge.yaml")
        self.assertEqual(br_doc["labels"], {"platform": "linux/amd64", "role": "general"})
        br_pr = next(r for r in br_doc["when"] if r.get("event") == "pull_request")
        self.assertIn("services/woodpecker-openbao-bridge/**", br_pr["path"]["include"])
        self.assertEqual([s["name"] for s in br_doc["steps"]], ["golangci-lint-and-govulncheck", "go-test-and-ko-build"])
        self.assertTrue(br_doc["steps"][0]["image"].startswith("docker.io/golangci/golangci-lint:"))
        br_lint_cmds = "\n".join(br_doc["steps"][0]["commands"])
        self.assertIn("golangci-lint run", br_lint_cmds)
        self.assertIn("govulncheck@", br_lint_cmds)
        self.assertTrue(br_doc["steps"][1]["image"].startswith("ghcr.io/ko-build/ko:"))
        br_cmds = "\n".join(br_doc["steps"][1]["commands"])
        self.assertIn("go test -race", br_cmds)
        self.assertIn("/ko-app/ko build --platform=linux/amd64 --push=false", br_cmds)

        tc_val = yq_doc(WOODPECKER_DIR / "toolchain-validate.yaml")
        self.assertEqual(tc_val["labels"], {"platform": "linux/amd64", "role": "general"})
        tc_pr = next(r for r in tc_val["when"] if r.get("event") == "pull_request")
        self.assertIn("k8s/apps/woodpecker/toolchain/**", tc_pr["path"]["include"])
        self.assertIn("scripts/append-oci-layer.py", tc_pr["path"]["include"])
        self.assertEqual(
            [s["name"] for s in tc_val["steps"]],
            ["build-extra-layer", "build-wolfi-base", "assemble-image", "validate-oci-tarball"],
        )
        self.assertIn("apko", tc_val["steps"][1]["image"])
        self.assertIn("build", tc_val["steps"][1]["entrypoint"])
        self.assertNotIn("publish", tc_val["steps"][1]["entrypoint"])
        tc_assemble_cmds = "\n".join(tc_val["steps"][2]["commands"])
        self.assertIn("scripts/append-oci-layer.py", tc_assemble_cmds)
        self.assertNotIn("| grep", tc_assemble_cmds)
        self.assertEqual(
            tc_val["steps"][3]["entrypoint"],
            ["/ko-app/crane", "validate", "--tarball", ".out/image.tar"],
        )

        atl_val = yq_doc(WOODPECKER_DIR / "atlantis-image-validate.yaml")
        self.assertEqual(atl_val["labels"], {"platform": "linux/amd64", "role": "general"})
        atl_pr = next(r for r in atl_val["when"] if r.get("event") == "pull_request")
        self.assertIn("k8s/apps/atlantis/image/**", atl_pr["path"]["include"])
        self.assertIn("scripts/append-oci-layer.py", atl_pr["path"]["include"])
        self.assertEqual(
            [s["name"] for s in atl_val["steps"]],
            ["build-extra-layer", "build-wolfi-base", "assemble-image", "validate-oci-tarball"],
        )
        self.assertIn("apko", atl_val["steps"][1]["image"])
        self.assertIn("build", atl_val["steps"][1]["entrypoint"])
        self.assertNotIn("publish", atl_val["steps"][1]["entrypoint"])
        atl_assemble_cmds = "\n".join(atl_val["steps"][2]["commands"])
        self.assertIn("scripts/append-oci-layer.py", atl_assemble_cmds)
        self.assertNotIn("| grep", atl_assemble_cmds)
        self.assertEqual(
            atl_val["steps"][3]["entrypoint"],
            ["/ko-app/crane", "validate", "--tarball", ".out/image.tar"],
        )

    def test_atlantis_publish_pipeline_is_main_only_and_image_is_rootless(self):
        pub = yq_doc(WOODPECKER_DIR / "publish-atlantis-oci.yaml")
        self.assertEqual(pub["labels"], {"platform": "linux/amd64", "role": "registry-publisher"})
        for rule in pub["when"]:
            self.assertEqual(rule.get("branch"), "main")
            self.assertIn(rule.get("event"), ("push", "manual"))
        self.assertEqual(
            [s["name"] for s in pub["steps"]],
            ["build-extra-layer", "build-wolfi-base", "publish-atlantis-oci"],
        )
        self.assertIn("apko", pub["steps"][1]["image"])
        self.assertIn("build", pub["steps"][1]["entrypoint"])

        push_step = pub["steps"][2]
        self.assertIn("crane:debug@sha256:", push_step["image"])
        self.assertEqual(push_step["environment"]["IMAGE_REPO"], "git.apps.jseba.dev/sebalabs/atlantis")
        script = push_step["entrypoint"][-1]
        self.assertIn('$DOCKER_CONFIG/config.json', script)
        self.assertIn("/ko-app/crane push .out/base.tar", script)
        self.assertIn("/ko-app/crane append", script)
        self.assertIn("/ko-app/crane delete", script)
        self.assertNotIn("${", script)

        apko = yq_doc(ROOT / "k8s/apps/atlantis/image/apko.yaml")
        self.assertEqual(apko["accounts"]["run-as"], 1000)
        self.assertEqual(apko["entrypoint"]["command"], "/usr/local/bin/atlantis")
        self.assertEqual(apko["environment"]["ATLANTIS_DEFAULT_TF_DISTRIBUTION"], "opentofu")
        pkgs = set(apko["contents"]["packages"])
        self.assertTrue({"opentofu-1.11", "opentofu-1.11-compat", "git", "curl", "jq", "bash"}.issubset(pkgs))
        # Tier-0 tofu/aws-admin stays out-of-cluster; no SOPS/age or kubectl needed in Atlantis image.
        self.assertFalse(pkgs & {"sops", "age", "kubectl-1.36"})

        extra_script = ROOT / "k8s/apps/atlantis/image/build-extra-layer.sh"
        res_bash = subprocess.run(["bash", "-n", str(extra_script)], capture_output=True, text=True, timeout=5)
        self.assertEqual(res_bash.returncode, 0, res_bash.stderr)
        extra_text = extra_script.read_text(encoding="utf-8")
        self.assertIn('ATLANTIS_VERSION="v0.50.0"', extra_text)
        self.assertIn("ATLANTIS_SHA256=", extra_text)

    def test_toolchain_publish_pipeline_is_main_only_and_uses_registry_publisher(self):
        pub = yq_doc(WOODPECKER_DIR / "publish-toolchain-oci.yaml")
        self.assertEqual(pub["labels"], {"platform": "linux/amd64", "role": "registry-publisher"})
        for rule in pub["when"]:
            self.assertEqual(rule.get("branch"), "main")
            self.assertIn(rule.get("event"), ("push", "manual"))
        self.assertEqual(
            [s["name"] for s in pub["steps"]],
            ["build-extra-layer", "build-wolfi-base", "publish-toolchain-oci"],
        )
        self.assertIn("apko", pub["steps"][1]["image"])
        self.assertIn("build", pub["steps"][1]["entrypoint"])

        push_step = pub["steps"][2]
        self.assertIn("crane:debug@sha256:", push_step["image"])
        self.assertEqual(push_step["environment"]["IMAGE_REPO"], "git.apps.jseba.dev/sebalabs/homelab-ci")
        script = push_step["entrypoint"][-1]
        self.assertIn('$DOCKER_CONFIG/config.json', script)
        self.assertIn("/ko-app/crane push .out/base.tar", script)
        self.assertIn("/ko-app/crane append", script)
        self.assertIn("/ko-app/crane delete", script)
        self.assertNotIn("${", script)

    def test_bridge_publish_pipeline_is_main_only_and_uses_registry_publisher(self):
        pub = yq_doc(WOODPECKER_DIR / "publish-bridge-oci.yaml")
        self.assertEqual(pub["labels"], {"platform": "linux/amd64", "role": "registry-publisher"})
        for rule in pub["when"]:
            self.assertEqual(rule.get("branch"), "main")
            self.assertIn(rule.get("event"), ("push", "manual"))
        self.assertEqual(
            [s["name"] for s in pub["steps"]],
            ["golangci-lint-and-govulncheck", "test-bridge", "publish-bridge-oci"],
        )
        lint_cmds = "\n".join(pub["steps"][0]["commands"])
        self.assertIn("golangci-lint run", lint_cmds)
        self.assertIn("govulncheck@", lint_cmds)
        push_step = pub["steps"][2]
        self.assertEqual(
            push_step["environment"]["KO_DOCKER_REPO"],
            "git.apps.jseba.dev/sebalabs/woodpecker-openbao-bridge",
        )
        cmds = "\n".join(push_step["commands"])
        self.assertIn('$DOCKER_CONFIG/config.json', cmds)
        self.assertIn("/ko-app/ko build --platform=linux/amd64 --bare", cmds)
        self.assertNotIn("${", cmds)

    def test_publish_pipeline_is_main_only_isolated_and_uses_aws_kms_cosign(self):
        pub = yq_doc(WOODPECKER_DIR / "publish-gitops-oci.yaml")
        self.assertEqual(pub["labels"], {"platform": "linux/amd64", "role": "gitops-publisher"})

        for rule in pub["when"]:
            self.assertEqual(rule.get("branch"), "main")
            self.assertIn(rule.get("event"), ("push", "manual"))

        step = pub["steps"][0]
        self.assertTrue(step["image"].startswith("git.apps.jseba.dev/sebalabs/homelab-ci:"))
        self.assertEqual(
            step["environment"]["ECR_REPOSITORY"],
            "530259686333.dkr.ecr.us-west-2.amazonaws.com/sebalabs/gitops-manifests",
        )
        cmds = "\n".join(step["commands"])
        self.assertIn("PRIVATE KEY", cmds)
        self.assertIn("tar \\", cmds)
        self.assertIn("--sort=name", cmds)
        self.assertIn("--mtime='@0'", cmds)
        self.assertIn("oras push", cmds)
        self.assertIn('cosign sign --yes --key "$GITOPS_COSIGN_KMS_KEY"', cmds)
        self.assertIn('cosign verify --key "$work/cosign.pub"', cmds)
        self.assertIn("for attempt in 1 2 3 4 5 6; do", cmds)
        # Woodpecker envsubst strips unknown ${...} expressions; keep local vars unbraced.
        self.assertNotIn("${", cmds)

    def test_github_break_glass_workflow_is_workflow_dispatch_only_with_kms_cosign(self):
        wf = yq_doc(GH_WORKFLOW)
        self.assertEqual(list(wf["on"].keys()), ["workflow_dispatch"])
        self.assertNotIn("push", wf["on"])
        self.assertEqual(
            wf["env"]["GITOPS_COSIGN_KMS_KEY"],
            "awskms:///arn:aws:kms:us-west-2:530259686333:alias/sebalabs-k8s-gitops-cosign",
        )
        self.assertEqual(
            wf["env"]["AWS_ROLE_ARN"],
            "arn:aws:iam::530259686333:role/sebalabs-github-gitops-publisher",
        )
        text = GH_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('cosign sign --yes --key "$GITOPS_COSIGN_KMS_KEY"', text)
        self.assertIn("for attempt in 1 2 3 4 5 6; do", text)


if __name__ == "__main__":
    unittest.main()
