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
    def test_all_four_modular_pipelines_exist_and_pin_digests(self):
        expected = {
            "k8s-validate.yaml",
            "infra-validate.yaml",
            "idrac-externalgrpc.yaml",
            "publish-gitops-oci.yaml",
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
