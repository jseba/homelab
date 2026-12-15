"""Exercise HDD ZFS reconciler and scrub manifests without live cluster access."""
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
POOL_YAML = ROOT / "omni/hdd-storage/pool.yaml"
RECONCILE_SH = ROOT / "omni/hdd-storage/reconcile.sh"
SCRUB_YAML = ROOT / "omni/hdd-storage/scrub.yaml"


def yq(expr: str, path: Path) -> str:
    res = subprocess.run(
        ["yq", expr, str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return res.stdout


class HddStorageManifestTests(unittest.TestCase):
    def test_shell_scripts_parse_cleanly(self):
        res = subprocess.run(
            ["sh", "-n", str(RECONCILE_SH)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        reconciler_script = yq(
            'select(.metadata.name == "hdd-pool-reconciler") | .data["reconcile.sh"]',
            POOL_YAML,
        )
        res = subprocess.run(
            ["sh", "-n"],
            input=reconciler_script,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        scrub_script = yq(
            'select(.metadata.name == "hdd-pool-scrub") | .data["scrub.sh"]',
            SCRUB_YAML,
        )
        res = subprocess.run(
            ["sh", "-n"],
            input=scrub_script,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_declared_datasets_and_cronjob_invariants(self):
        datasets = yq(
            'select(.metadata.name == "hdd-pool-spec") | .data.DATASETS',
            POOL_YAML,
        )
        self.assertIn(
            "kosmos-hdd/seaweedfs /var/mnt/kosmos-hdd/seaweedfs 128K .kosmos-zfs-dataset kosmos-hdd-seaweedfs-v1",
            datasets,
        )
        self.assertIn(
            "kosmos-hdd/nfs /var/mnt/kosmos-hdd/nfs inherit .kosmos-zfs-dataset kosmos-hdd-nfs-v1",
            datasets,
        )

        self.assertEqual(
            yq('select(.kind == "CronJob") | .spec.concurrencyPolicy', SCRUB_YAML).strip(),
            "Forbid",
        )
        self.assertEqual(
            yq(
                'select(.kind == "CronJob") | .spec.jobTemplate.spec.template.spec.nodeSelector["k8s.jseba.dev/zfs-pool-kosmos-hdd"]',
                SCRUB_YAML,
            ).strip(),
            "true",
        )
        self.assertIn('k8s.jseba.dev/zfs-pool-kosmos-hdd: "true"', RECONCILE_SH.read_text())
        image = yq(
            'select(.kind == "CronJob") | .spec.jobTemplate.spec.template.spec.containers[0].image',
            SCRUB_YAML,
        ).strip()
        self.assertIn("@sha256:", image)
        self.assertIn(image, RECONCILE_SH.read_text())


class HddScrubScriptBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scrub_script = yq(
            'select(.metadata.name == "hdd-pool-scrub") | .data["scrub.sh"]',
            SCRUB_YAML,
        )
        # Rewrite host paths to our temporary harness directory.
        self.spec_dir = self.tmp / "spec"
        self.spec_dir.mkdir()
        (self.spec_dir / "POOL_NAME").write_text("kosmos-hdd\n")
        self.host_dir = self.tmp / "host"
        (self.host_dir / "lib").mkdir(parents=True)
        (self.host_dir / "usr/local/sbin").mkdir(parents=True)
        (self.host_dir / "usr/local/lib").mkdir(parents=True)
        self.calls_log = self.tmp / "calls.log"

        ld_stub = self.host_dir / "lib/ld-musl-x86_64.so.1"
        ld_stub.write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
        ld_stub.chmod(0o700)

        self.zpool_stub = self.host_dir / "usr/local/sbin/zpool"
        self.zpool_stub.write_text(
            f"""#!/bin/sh
printf '%s\\n' "$*" >> "{self.calls_log}"
case "$1" in
  list)
    if [ "${{STUB_IMPORTED:-1}}" != "1" ]; then exit 1; fi
    case "$*" in
      *"-o name"*) echo "kosmos-hdd" ;;
      *"-o health"*) echo "${{STUB_HEALTH:-ONLINE}}" ;;
    esac
    ;;
  status)
    printf '%s\\n' "${{STUB_STATUS:-  pool: kosmos-hdd\n state: ONLINE\n  scan: none requested}}"
    ;;
  scrub)
    exit 0
    ;;
  *)
    exit 2
    ;;
esac
"""
        )
        self.zpool_stub.chmod(0o700)

        self.harness_script = (
            self.scrub_script.replace("/host/", f"{self.host_dir}/")
            .replace("/spec/", f"{self.spec_dir}/")
        )

    def run_scrub(self, **extra_env):
        env = {"PATH": "/usr/bin:/bin", "NODE_NAME": "talos-ng8-g89", **extra_env}
        return subprocess.run(
            ["sh", "-c", self.harness_script],
            capture_output=True,
            text=True,
            env=env,
            timeout=5,
        )

    def test_starts_scrub_when_online_and_idle(self):
        res = self.run_scrub()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("starting scrub on 'kosmos-hdd'", res.stdout)
        self.assertIn("scrub kosmos-hdd", self.calls_log.read_text())

    def test_skips_when_scrub_or_expansion_in_progress(self):
        for status in (
            "  scan: scrub in progress since Sun Dec 12 03:00:00 2026",
            "  scan: resilver in progress since Sun Dec 12 03:00:00 2026",
            "  expand: expansion of raidz2-0 in progress",
        ):
            self.calls_log.unlink(missing_ok=True)
            res = self.run_scrub(STUB_STATUS=status)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("skipping scrub", res.stdout)
            self.assertNotIn("scrub kosmos-hdd", self.calls_log.read_text())

    def test_fails_when_pool_degraded_or_missing(self):
        res = self.run_scrub(STUB_HEALTH="DEGRADED")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not ONLINE", res.stderr)

        res = self.run_scrub(STUB_IMPORTED="0")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not imported", res.stderr)

    def test_dry_run_does_not_invoke_scrub(self):
        res = self.run_scrub(DRY_RUN="1")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("DRY_RUN: zpool scrub kosmos-hdd", res.stdout)
        self.assertNotIn("scrub kosmos-hdd", self.calls_log.read_text())
