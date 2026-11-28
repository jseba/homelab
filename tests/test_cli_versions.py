"""Exercise the opt-in drift check without credentials or live endpoints."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CliVersionsCheckTests(unittest.TestCase):
    def setUp(self):
        bin_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                        KOSMOS_OMNI_VERSION="v1.13.3", KOSMOS_TALOS_VERSION="v1.14.5",
                        OMNI_RUNNING="1.13.3", WORKER_RUNNING="v1.14.5")
        self.stub(bin_dir / "omnictl", """
case "$*" in
    '--context=omni-test get SysVersions.system.sidero.dev current -o json')
        printf '{"spec":{"backendversion":"%s"}}\\n' "$OMNI_RUNNING" ;;
    *) exit 2 ;;
esac
""")
        self.stub(bin_dir / "talosctl", """
case "$*" in
    '--context=talos-test --nodes=control-test version --json')
        printf '{"version":{"tag":"v1.14.5"}}\\n' ;;
    '--context=talos-test --nodes=worker-test version --json')
        printf '{"version":{"tag":"%s"}}\\n' "$WORKER_RUNNING" ;;
    '--context=talos-test --nodes=silent-test version --json') exit 0 ;;
    *) exit 2 ;;
esac
""")

    @staticmethod
    def stub(path, body):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o700)

    def check(self, *nodes):
        return subprocess.run(
            ["just", "cli-versions-check", "omni-test", "talos-test", *nodes],
            cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=5,
        )

    def test_all_selected_targets_match(self):
        result = self.check("control-test", "worker-test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Omni (omni-test): running 1.13.3 matches", result.stdout)
        self.assertIn("Talos (talos-test/worker-test): running v1.14.5 matches", result.stdout)

    def test_reports_omni_drift_and_mixed_talos_versions(self):
        self.env.update(OMNI_RUNNING="v1.13.4", WORKER_RUNNING="v1.14.6")
        result = self.check("control-test", "worker-test")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Omni (omni-test): drift: running v1.13.4, pinned v1.13.3", result.stderr)
        self.assertIn("Talos (talos-test/worker-test): drift: running v1.14.6, pinned v1.14.5", result.stderr)
        self.assertIn("Talos (talos-test/control-test): running v1.14.5 matches", result.stdout)

    def test_missing_node_observation_is_not_a_match(self):
        result = self.check("silent-test", "worker-test")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Talos (talos-test/silent-test): could not read", result.stderr)
        self.assertIn("Talos (talos-test/worker-test): running v1.14.5 matches", result.stdout)
