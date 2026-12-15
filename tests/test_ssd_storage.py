"""Exercise SSD ZFS pool & child dataset reconciler without live cluster access."""
from pathlib import Path
import json
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
POOL_YAML = ROOT / "omni/ssd-storage/pool.yaml"
RECONCILE_SH = ROOT / "omni/ssd-storage/reconcile.sh"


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


class SsdStorageManifestTests(unittest.TestCase):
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
            'select(.metadata.name == "ssd-pool-reconciler") | .data["reconcile.sh"]',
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

    def test_declared_spec_and_datasets_invariants(self):
        spec = json.loads(
            yq('select(.metadata.name == "ssd-pool-spec") | .data | to_json', POOL_YAML)
        )
        self.assertEqual(spec["POOL_NAME"], "r04-hgst")
        self.assertEqual(spec["VDEV_TYPE"], "mirror")
        self.assertEqual(spec["ASHIFT"], "12")
        self.assertEqual(spec["AUTOTRIM"], "off")
        self.assertEqual(spec["CACHEFILE"], "none")
        self.assertEqual(spec["COMPRESSION"], "lz4")
        self.assertEqual(spec["ATIME"], "on")
        self.assertEqual(spec["XATTR"], "sa")
        self.assertEqual(spec["RECORDSIZE"], "128K")
        self.assertEqual(spec["SYNC"], "standard")
        self.assertEqual(spec["MOUNTPOINT"], "none")
        self.assertIn("r04-hgst/linstor none inherit - -", spec["DATASETS"])
        self.assertIn('k8s.jseba.dev/zfs-pool-r04-hgst: "true"', RECONCILE_SH.read_text())


class SsdReconcileDatasetBehaviorTests(unittest.TestCase):
    """Test reconcile_datasets and pool creation/reconcile flows using stubbed zpool/zfs/zdb."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.reconciler_script = yq(
            'select(.metadata.name == "ssd-pool-reconciler") | .data["reconcile.sh"]',
            POOL_YAML,
        )
        self.spec_dir = self.tmp / "spec"
        self.spec_dir.mkdir()
        self.host_dir = self.tmp / "host"
        (self.host_dir / "lib").mkdir(parents=True)
        (self.host_dir / "usr/local/sbin").mkdir(parents=True)
        (self.host_dir / "usr/local/lib").mkdir(parents=True)
        self.sys_dir = self.tmp / "sys"
        (self.sys_dir / "block").mkdir(parents=True)
        (self.sys_dir / "class/block").mkdir(parents=True)
        self.dev_dir = self.tmp / "dev"
        (self.dev_dir / "disk/by-id").mkdir(parents=True)
        self.calls_log = self.tmp / "calls.log"

        # Seed ConfigMap spec files with a single mirror pair and no spares for stub runs.
        for key, val in {
            "POOL_NAME": "r04-hgst\n",
            "VDEV_TYPE": "mirror\n",
            "ASHIFT": "12\n",
            "AUTOTRIM": "off\n",
            "CACHEFILE": "none\n",
            "COMPRESSION": "lz4\n",
            "ATIME": "on\n",
            "XATTR": "sa\n",
            "RECORDSIZE": "128K\n",
            "SYNC": "standard\n",
            "MOUNTPOINT": "none\n",
            "MIRRORS": "/dev/disk/by-id/wwn-0x5000cca050b8a934 /dev/disk/by-id/wwn-0x5000cca050bd4ffc\n",
            "SPARES": "",
            "DATASETS": "r04-hgst/linstor none inherit - -\n",
        }.items():
            (self.spec_dir / key).write_text(val)

        # Create fake block-device symlinks & /sys entries for the two disks.
        for dev_name, wwn in (
            ("sda", "wwn-0x5000cca050b8a934"),
            ("sdb", "wwn-0x5000cca050bd4ffc"),
        ):
            target = self.dev_dir / dev_name
            target.write_text("")
            (self.dev_dir / "disk/by-id" / wwn).symlink_to(target)
            qdir = self.sys_dir / "class/block" / dev_name / "queue"
            qdir.mkdir(parents=True)
            (qdir / "rotational").write_text("0\n")

        # Fake /proc/mounts
        self.proc_mounts = self.tmp / "mounts"
        self.proc_mounts.write_text("")

        ld_stub = self.host_dir / "lib/ld-musl-x86_64.so.1"
        ld_stub.write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
        ld_stub.chmod(0o700)

        (self.host_dir / "usr/local/sbin/zdb").write_text("#!/bin/sh\nexit 1\n")
        (self.host_dir / "usr/local/sbin/zdb").chmod(0o700)

        zpool_stub = self.host_dir / "usr/local/sbin/zpool"
        zpool_stub.write_text(
            f"""#!/bin/sh
printf 'zpool %s\\n' "$*" >> "{self.calls_log}"
case "$1" in
  --version) echo "zfs-2.4.0" ;;
  list)
    case "$*" in
      *"-H -o name r04-hgst"*)
        [ "${{STUB_POOL_IMPORTED:-1}}" = "1" ] && echo "r04-hgst" || exit 1
        ;;
      *"-H -o name"*)
        [ "${{STUB_POOL_IMPORTED:-1}}" = "1" ] && echo "r04-hgst" || true
        ;;
      *"-H -o health"*) echo "ONLINE" ;;
      *) echo "r04-hgst 1T 100G 900G" ;;
    esac
    ;;
  import) exit 0 ;;
  status)
    printf '  pool: r04-hgst\\n state: ONLINE\\n\\tmirror-0\\n\\t  {self.dev_dir}/sda\\n\\t  {self.dev_dir}/sdb\\n'
    ;;
  get)
    case "$5" in
      autotrim) echo "off" ;;
      cachefile) echo "${{STUB_CACHEFILE:-none}}" ;;
    esac
    ;;
  set|create|add) exit 0 ;;
  *) exit 2 ;;
esac
"""
        )
        zpool_stub.chmod(0o700)

        zfs_stub = self.host_dir / "usr/local/sbin/zfs"
        zfs_stub.write_text(
            f"""#!/bin/sh
printf 'zfs %s\\n' "$*" >> "{self.calls_log}"
case "$1" in
  list)
    case "$*" in
      *"-H -o name r04-hgst/linstor"*)
        [ "${{STUB_LINSTOR_EXISTS:-0}}" = "1" ] && echo "r04-hgst/linstor" || exit 1
        ;;
      *) echo "r04-hgst" ;;
    esac
    ;;
  get)
    field="$4"
    prop="$5"
    target="$6"
    if [ "$field" = "source" ]; then
      echo "${{STUB_RECSIZE_SRC:-inherited from r04-hgst}}"
      exit 0
    fi
    case "$target:$prop" in
      r04-hgst:compression) echo "lz4" ;;
      r04-hgst:atime) echo "on" ;;
      r04-hgst:xattr) echo "sa" ;;
      r04-hgst:recordsize) echo "128K" ;;
      r04-hgst:sync) echo "${{STUB_SYNC:-standard}}" ;;
      r04-hgst:mountpoint) echo "none" ;;
      r04-hgst/linstor:mounted) echo "${{STUB_LINSTOR_MOUNTED:-no}}" ;;
      r04-hgst/linstor:canmount) echo "${{STUB_LINSTOR_CANMOUNT:-off}}" ;;
      r04-hgst/linstor:mountpoint) echo "${{STUB_LINSTOR_MOUNTPOINT:-none}}" ;;
      r04-hgst/linstor:recordsize) echo "${{STUB_LINSTOR_RECSIZE:-128K}}" ;;
      *) echo "unknown" ;;
    esac
    ;;
  create|set|inherit) exit 0 ;;
  *) exit 2 ;;
esac
"""
        )
        zfs_stub.chmod(0o700)

        # Rewrite absolute host/device paths to temp harness and relax [ -b ] check for regular stub files.
        script = self.reconciler_script
        script = script.replace("/host/", f"{self.host_dir}/")
        script = script.replace("/spec/", f"{self.spec_dir}/")
        script = script.replace("/sys/", f"{self.sys_dir}/")
        script = script.replace("/dev/disk/by-id", f"{self.dev_dir}/disk/by-id")
        script = script.replace("/proc/mounts", str(self.proc_mounts))
        script = script.replace('[ -b "$real_dev" ]', '[ -e "$real_dev" ]')
        script = script.replace("$(mktemp)", '$(mktemp "${TMPDIR}/tmp.XXXXXX")')
        # Also rewrite the spec MIRRORS to match the temp dev path.
        (self.spec_dir / "MIRRORS").write_text(
            f"{self.dev_dir}/disk/by-id/wwn-0x5000cca050b8a934 {self.dev_dir}/disk/by-id/wwn-0x5000cca050bd4ffc\n"
        )
        self.harness_script = script

    def run_reconcile(self, mode="plan", **extra_env):
        self.calls_log.unlink(missing_ok=True)
        env = {
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.tmp),
            "MODE": mode,
            "NODE_NAME": "talos-yl7-iyo",
            **extra_env,
        }
        return subprocess.run(
            ["sh", "-c", self.harness_script],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )

    def test_fresh_pool_plan_includes_child_dataset(self):
        res = self.run_reconcile(mode="plan", STUB_POOL_IMPORTED="0")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("PLAN: zpool create", res.stdout)
        self.assertIn("-o cachefile=none", res.stdout)
        self.assertIn("-O sync=standard", res.stdout)
        self.assertIn("PLAN: zfs create -o canmount=off -o mountpoint=none r04-hgst/linstor", res.stdout)
        self.assertNotIn("zfs create", self.calls_log.read_text())

    def test_fresh_pool_apply_creates_pool_and_child_dataset(self):
        res = self.run_reconcile(mode="apply", STUB_POOL_IMPORTED="0")
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.calls_log.read_text()
        self.assertIn("zpool create", calls)
        self.assertIn("zfs create -o canmount=off -o mountpoint=none r04-hgst/linstor", calls)

    def test_existing_pool_missing_linstor_dataset_creates_it_on_apply(self):
        res_plan = self.run_reconcile(mode="plan", STUB_POOL_IMPORTED="1", STUB_LINSTOR_EXISTS="0")
        self.assertEqual(res_plan.returncode, 0, res_plan.stderr)
        self.assertIn("PLAN: zfs create -o canmount=off -o mountpoint=none r04-hgst/linstor", res_plan.stdout)
        self.assertNotIn("zfs create", self.calls_log.read_text())

        res_apply = self.run_reconcile(mode="apply", STUB_POOL_IMPORTED="1", STUB_LINSTOR_EXISTS="0")
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
        self.assertIn("zfs create -o canmount=off -o mountpoint=none r04-hgst/linstor", self.calls_log.read_text())

    def test_existing_linstor_dataset_reconciles_drifted_properties(self):
        res = self.run_reconcile(
            mode="apply",
            STUB_POOL_IMPORTED="1",
            STUB_LINSTOR_EXISTS="1",
            STUB_CACHEFILE="-",
            STUB_LINSTOR_CANMOUNT="on",
            STUB_RECSIZE_SRC="local",
            STUB_LINSTOR_RECSIZE="64K",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        calls = self.calls_log.read_text()
        self.assertIn("zpool set cachefile=none r04-hgst", calls)
        self.assertIn("zfs set canmount=off r04-hgst/linstor", calls)
        self.assertIn("zfs inherit recordsize r04-hgst/linstor", calls)

    def test_refuses_unexpectedly_mounted_unmounted_dataset(self):
        res = self.run_reconcile(
            mode="plan",
            STUB_POOL_IMPORTED="1",
            STUB_LINSTOR_EXISTS="1",
            STUB_LINSTOR_MOUNTED="yes",
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("unexpectedly mounted", res.stderr)

    def test_rejects_marker_on_unmounted_dataset(self):
        (self.spec_dir / "DATASETS").write_text("r04-hgst/linstor none inherit .marker val\n")
        res = self.run_reconcile(mode="plan", STUB_POOL_IMPORTED="1", STUB_LINSTOR_EXISTS="0")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("must use '-'", res.stderr)
