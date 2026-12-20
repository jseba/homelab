"""Offline unit tests for zfs_storage and lvm_flash Ansible host storage roles."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest
from unittest import mock
import warnings

os.environ.setdefault("ANSIBLE_LOCAL_TEMP", str(Path(tempfile.gettempdir()) / "ansible-local"))

import yaml

from ansible.inventory.manager import InventoryManager
from ansible.parsing.dataloader import DataLoader
from ansible.playbook import Playbook
from ansible.plugins.loader import init_plugin_loader
from ansible.template import Templar, trust_as_template
from ansible.vars.manager import VariableManager


ROOT = Path(__file__).resolve().parents[1]
K8S_INVENTORY = ROOT / "ansible/k8s-inventory.yml"
IDRAC_INVENTORY = ROOT / "ansible/idrac-inventory.yml"
HOST_STORAGE_PLAYBOOK = ROOT / "ansible/host-storage.yml"
ZFS_ROLE = ROOT / "ansible/roles/zfs_storage"
LVM_ROLE = ROOT / "ansible/roles/lvm_flash"
WWN_RE = re.compile(r"^/dev/disk/by-id/wwn-0x[0-9a-f]{16}$")


def trust_recursive(obj):
    if isinstance(obj, str):
        return trust_as_template(obj)
    if isinstance(obj, list):
        return [trust_recursive(item) for item in obj]
    if isinstance(obj, dict):
        return {k: trust_recursive(v) for k, v in obj.items()}
    return obj


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fake_completed(stdout: str = "", stderr: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr=stderr)


class FakeBlockEnv:
    """Synthetic sysfs + WWN symlink + block-device stat harness for offline testing."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.sysfs = tmp / "sys"
        self.dev = tmp / "dev"
        self.by_id = self.dev / "disk" / "by-id"
        (self.sysfs / "block").mkdir(parents=True)
        (self.sysfs / "class" / "block").mkdir(parents=True)
        self.by_id.mkdir(parents=True)
        self.wwn_to_real: dict[str, str] = {}
        self.real_stat_block: set[str] = set()

    def add_disk(self, wwn_name: str, dev_name: str, *, rotational: int, partitioned: bool = False) -> str:
        real_path = self.dev / dev_name
        real_path.write_text("", encoding="utf-8")
        self.real_stat_block.add(str(real_path))

        link_path = self.by_id / wwn_name
        link_path.symlink_to(real_path)

        qdir = self.sysfs / "block" / dev_name / "queue"
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "rotational").write_text(f"{rotational}\n", encoding="utf-8")
        (self.sysfs / "class" / "block" / dev_name).mkdir(parents=True, exist_ok=True)

        if partitioned:
            pdir = self.sysfs / "block" / dev_name / f"{dev_name}1"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "partition").write_text("1\n", encoding="utf-8")

        canonical_wwn = f"/dev/disk/by-id/{wwn_name}"
        self.wwn_to_real[canonical_wwn] = str(real_path)
        return canonical_wwn

    def patch_path_helpers(self, mod):
        """Patch WWN symlink lookup and S_ISBLK stat checks to use synthetic temp paths."""
        real_stat = os.stat
        real_realpath = os.path.realpath
        real_is_symlink = Path.is_symlink
        real_exists = Path.exists
        real_os_exists = os.path.exists
        wwn_map = self.wwn_to_real
        blk_paths = self.real_stat_block

        class FakeStatResult:
            def __init__(self, base):
                self._base = base
                self.st_mode = stat.S_IFBLK | 0o660

            def __getattr__(self, item):
                return getattr(self._base, item)

        def patched_realpath(path):
            s = str(path)
            if s in wwn_map:
                return wwn_map[s]
            return real_realpath(path)

        def patched_stat(path, *args, **kwargs):
            s = str(path)
            if s in blk_paths:
                return FakeStatResult(real_stat(path, *args, **kwargs))
            return real_stat(path, *args, **kwargs)

        def patched_is_symlink(self_path):
            s = str(self_path)
            if s in wwn_map:
                return True
            return real_is_symlink(self_path)

        def patched_exists(self_path):
            s = str(self_path)
            if s in wwn_map:
                return True
            return real_exists(self_path)

        def patched_os_exists(path):
            s = str(path)
            if s in wwn_map:
                return True
            return real_os_exists(path)

        return [
            mock.patch.object(mod.os.path, "realpath", side_effect=patched_realpath),
            mock.patch.object(mod.os, "stat", side_effect=patched_stat),
            mock.patch.object(Path, "is_symlink", patched_is_symlink),
            mock.patch.object(Path, "exists", patched_exists),
            mock.patch.object(mod.os.path, "exists", side_effect=patched_os_exists),
        ]


class HostStorageRolesTests(unittest.TestCase):
    def setUp(self):
        self.loader = DataLoader()
        self.inv = InventoryManager(loader=self.loader, sources=[str(K8S_INVENTORY)])
        self.var_mgr = VariableManager(loader=self.loader, inventory=self.inv)
        self.zfs_defaults = trust_recursive(
            yaml.safe_load((ZFS_ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
        )
        self.lvm_defaults = trust_recursive(
            yaml.safe_load((LVM_ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
        )

    def render_template(self, role_dir: Path, defaults: dict, host_name: str, template_name: str, extra: dict | None = None) -> str:
        host = self.inv.get_host(host_name)
        variables = dict(defaults)
        variables.update(trust_recursive(self.var_mgr.get_vars(host=host)))
        if extra:
            variables.update(trust_recursive(extra))
        templar = Templar(loader=self.loader, variables=variables)
        tpl = (role_dir / "templates" / template_name).read_text(encoding="utf-8")
        return templar.template(trust_as_template(tpl))

    def test_inventory_wwids_match_idrac_inventory_and_have_zero_overlap(self):
        k8s_raw = yaml.safe_load(K8S_INVENTORY.read_text(encoding="utf-8"))
        idrac_raw = yaml.safe_load(IDRAC_INVENTORY.read_text(encoding="utf-8"))

        k8s_hosts = k8s_raw["all"]["children"]["k8s_nodes"]["hosts"]
        idrac_hosts = idrac_raw["all"]["children"]["idracs"]["hosts"]

        for host_name in ("khdd01", "kssd01"):
            kvars = k8s_hosts[host_name]
            ivars = idrac_hosts[kvars["idrac_host"]]
            self.assertEqual(
                kvars["boot_disk_wwns"],
                [ivars["k8s_boot_disk_primary"], ivars["k8s_boot_disk_mirror"]],
                f"{host_name} boot_disk_wwns drifted from idrac-inventory.yml",
            )

        # Verify every single pinned WWID across both R740xds is valid and globally unique.
        all_wwns: list[str] = []
        for host_name in ("khdd01", "kssd01"):
            kvars = k8s_hosts[host_name]
            all_wwns.extend(kvars["boot_disk_wwns"])
            for pool in kvars["zfs_storage_pools"]:
                all_wwns.extend(pool.get("disks") or [])
                for pair in pool.get("mirrors") or []:
                    all_wwns.extend(pair)
                all_wwns.extend(pool.get("spares") or [])
            all_wwns.extend(kvars.get("lvm_flash_devices") or [])

        for wwn in all_wwns:
            self.assertRegex(wwn, WWN_RE)
        self.assertEqual(len(all_wwns), len(set(all_wwns)), "duplicate WWID across boot/ZFS/LVM specs")

        # Group memberships.
        zfs_hosts = {h.name for h in self.inv.get_hosts("k8s_zfs")}
        lvm_hosts = {h.name for h in self.inv.get_hosts("k8s_lvm_flash")}
        self.assertEqual(zfs_hosts, {"kssd01", "khdd01"})
        self.assertEqual(lvm_hosts, {"kcp01", "kcp02", "kcp03", "kssd01"})

    def test_zfs_and_lvm_templates_and_host_storage_playbook_compile(self):
        # ZFS repo, modprobe, modules-load, scrub units, and specs
        repo = self.render_template(ZFS_ROLE, self.zfs_defaults, "kssd01", "filesystems-16.0.repo.j2")
        self.assertIn("https://download.opensuse.org/repositories/filesystems/16.0/", repo)
        self.assertIn("gpgcheck=1", repo)
        self.assertIn("repo_gpgcheck=1", repo)

        modprobe = self.render_template(ZFS_ROLE, self.zfs_defaults, "kssd01", "modprobe-zfs.conf.j2")
        self.assertIn("options zfs zfs_arc_max=34359738368", modprobe)

        mods = self.render_template(ZFS_ROLE, self.zfs_defaults, "kssd01", "modules-zfs.conf.j2")
        self.assertEqual(mods.strip().splitlines()[-1], "zfs")

        svc = self.render_template(ZFS_ROLE, self.zfs_defaults, "khdd01", "zfs-scrub-monthly@.service.j2")
        self.assertIn("zpool scrub", svc)
        self.assertIn("After=zfs-import-cache.service zfs-mount.service", svc)

        tmr = self.render_template(ZFS_ROLE, self.zfs_defaults, "khdd01", "zfs-scrub-monthly@.timer.j2")
        self.assertIn("OnCalendar=*-*-01 03:00:00 UTC", tmr)
        self.assertIn("Persistent=true", tmr)

        for host_name in ("kssd01", "khdd01"):
            host_vars = self.var_mgr.get_vars(host=self.inv.get_host(host_name))
            pool_cfg = host_vars["zfs_storage_pools"][0]
            spec_text = self.render_template(
                ZFS_ROLE, self.zfs_defaults, host_name, "zfs-pool-spec.json.j2", extra={"item": pool_cfg}
            )
            spec = json.loads(spec_text)
            self.assertEqual(spec["pool"]["cachefile"], "/etc/zfs/zpool.cache")
            self.assertEqual(len(spec["protected_boot_wwns"]), 2)
            if host_name == "khdd01":
                ds_by_name = {d["name"]: d for d in spec["pool"]["datasets"]}
                self.assertEqual(ds_by_name["k8s-hdd-01/seaweedfs"]["mountpoint"], "/srv/k8s-hdd-01/seaweedfs")
                self.assertEqual(ds_by_name["k8s-hdd-01/seaweedfs"]["rootcontext"], "system_u:object_r:container_file_t:s0")
                self.assertEqual(ds_by_name["k8s-hdd-01/seaweedfs"]["defcontext"], "system_u:object_r:container_file_t:s0")
                self.assertEqual(ds_by_name["k8s-hdd-01/seaweedfs"]["owner_uid"], 1000)
                self.assertEqual(ds_by_name["k8s-hdd-01/seaweedfs"]["owner_gid"], 1000)
                self.assertEqual(ds_by_name["k8s-hdd-01/seaweedfs"]["mode"], "0755")
                self.assertEqual(ds_by_name["k8s-hdd-01/seaweedfs"]["marker_name"], ".k8s-zfs-dataset")
            else:
                self.assertEqual(len(spec["protected_lvm_wwns"]), 2)
                self.assertEqual(spec["pool"]["datasets"][0]["name"], "k8s-ssd-01/linstor")

        # LVM specs across kcp01..03 and kssd01
        for host_name in ("kcp01", "kcp02", "kcp03", "kssd01"):
            spec = json.loads(self.render_template(LVM_ROLE, self.lvm_defaults, host_name, "lvm-flash-spec.json.j2"))
            self.assertEqual(spec["vg_name"], "vg_linstor")
            self.assertEqual(spec["thinpool_name"], "thinpool0")
            if host_name == "kssd01":
                self.assertEqual(spec["mode"], "striped_wwn")
                self.assertEqual(spec["stripes"], 2)
                self.assertEqual(spec["stripe_size"], "64k")
                self.assertEqual(len(spec["devices"]), 2)
                self.assertEqual(len(spec["protected_boot_wwns"]), 2)
                self.assertEqual(len(spec["protected_zfs_wwns"]), 9)
            else:
                self.assertEqual(spec["mode"], "h740p_vd1")
                self.assertEqual(spec["stripes"], 1)

        # Compile playbook
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            init_plugin_loader()
        self.loader.set_basedir(str(ROOT / "ansible"))
        pb = Playbook.load(str(HOST_STORAGE_PLAYBOOK), variable_manager=self.var_mgr, loader=self.loader)
        plays = pb.get_plays()
        self.assertEqual(len(plays), 2)
        for play in plays:
            self.assertEqual(play.serial, 1)
            self.assertTrue(play.any_errors_fatal)

    def test_zfs_reconciler_ssd_mirrors_boot_exclusion_and_dirty_disk_guard(self):
        mod = load_module(ZFS_ROLE / "files/reconcile-zfs-pool.py", "reconcile_zfs_pool")
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            env = FakeBlockEnv(Path(tmpdir))
            boot0 = env.add_disk("wwn-0x55cd2e414fded1df", "sda", rotational=0)
            boot1 = env.add_disk("wwn-0x55cd2e414fded542", "sdb", rotational=0)
            lvm0 = env.add_disk("wwn-0x55cd2e404c15f707", "sdc", rotational=0)
            lvm1 = env.add_disk("wwn-0x55cd2e404c17fbc0", "sdd", rotational=0)
            m0a = env.add_disk("wwn-0x5000cca050b8a934", "sde", rotational=0)
            m0b = env.add_disk("wwn-0x5000cca050bd4ffc", "sdf", rotational=0)
            sp0 = env.add_disk("wwn-0x5000cca050b8dd44", "sdg", rotational=0)

            spec = {
                "protected_boot_wwns": [boot0, boot1],
                "protected_lvm_wwns": [lvm0, lvm1],
                "pool": {
                    "name": "k8s-ssd-01",
                    "vdev_type": "mirror",
                    "expected_rotational": 0,
                    "ashift": 12,
                    "autotrim": "off",
                    "cachefile": "/etc/zfs/zpool.cache",
                    "compression": "lz4",
                    "atime": "on",
                    "xattr": "sa",
                    "recordsize": "128K",
                    "sync": "standard",
                    "mountpoint": "none",
                    "mirrors": [[m0a, m0b]],
                    "spares": [sp0],
                    "datasets": [{"name": "k8s-ssd-01/linstor", "mountpoint": "none", "canmount": "off", "recordsize": "inherit"}],
                },
            }

            cmds: list[list[str]] = []

            def fake_run(argv, *, check=True):
                cmds.append(argv)
                if argv[:2] == ["lsblk", "-J"]:
                    return fake_completed(json.dumps({"blockdevices": []}))
                if argv[:2] == ["zpool", "list"]:
                    return fake_completed("", rc=1)
                if argv[:2] == ["zpool", "import"]:
                    return fake_completed("", rc=0)
                if argv[0] in {"pvs", "blkid", "zdb"}:
                    return fake_completed("", rc=1)
                if argv[:2] == ["zfs", "list"]:
                    return fake_completed("", rc=1)
                return fake_completed("", rc=0)

            patches = env.patch_path_helpers(mod) + [mock.patch.object(mod, "run_cmd", side_effect=fake_run)]
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                # Plan mode runs zero mutating zpool/zfs create commands.
                self.assertTrue(mod.reconcile_pool(spec, "plan", sysfs_root=env.sysfs))
                self.assertFalse(any(c[:2] == ["zpool", "create"] for c in cmds))

                # Apply mode creates mirror + spare + unmounted linstor parent dataset.
                cmds.clear()
                self.assertTrue(mod.reconcile_pool(spec, "apply", sysfs_root=env.sysfs))
                create_cmd = next(c for c in cmds if c[:2] == ["zpool", "create"])
                self.assertIn("cachefile=/etc/zfs/zpool.cache", create_cmd)
                self.assertIn("mirror", create_cmd)
                self.assertIn("spare", create_cmd)
                ds_cmd = next(c for c in cmds if c[:2] == ["zfs", "create"])
                self.assertIn("canmount=off", ds_cmd)
                self.assertIn("k8s-ssd-01/linstor", ds_cmd)

                # Refuses boot mirror disk if accidentally listed in pool.
                bad_boot_spec = json.loads(json.dumps(spec))
                bad_boot_spec["pool"]["spares"] = [boot0]
                with self.assertRaisesRegex(mod.ReconcileError, "protected boot/OS"):
                    mod.reconcile_pool(bad_boot_spec, "plan", sysfs_root=env.sysfs)

                # Refuses LVM flash disk if accidentally listed in pool.
                bad_lvm_spec = json.loads(json.dumps(spec))
                bad_lvm_spec["pool"]["spares"] = [lvm0]
                with self.assertRaisesRegex(mod.ReconcileError, "protected boot/OS"):
                    mod.reconcile_pool(bad_lvm_spec, "plan", sysfs_root=env.sysfs)

            # Refuses dirty disk with existing blkid signature.
            def fake_run_dirty(argv, *, check=True):
                if argv[0] == "blkid":
                    return fake_completed("TYPE=ext4\n", rc=0)
                return fake_run(argv, check=check)

            patches_dirty = env.patch_path_helpers(mod) + [mock.patch.object(mod, "run_cmd", side_effect=fake_run_dirty)]
            with patches_dirty[0], patches_dirty[1], patches_dirty[2], patches_dirty[3], patches_dirty[4], patches_dirty[5]:
                with self.assertRaisesRegex(mod.ReconcileError, "unexpected filesystem/label signature"):
                    mod.reconcile_pool(spec, "plan", sysfs_root=env.sysfs)

    def test_zfs_reconciler_hdd_raidz2_selinux_markers_and_single_disk_expansion(self):
        mod = load_module(ZFS_ROLE / "files/reconcile-zfs-pool.py", "reconcile_zfs_pool_hdd")
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            env = FakeBlockEnv(tmp)
            boot0 = env.add_disk("wwn-0x500a07511f92a076", "sda", rotational=0)
            boot1 = env.add_disk("wwn-0x500a07511fd30103", "sdb", rotational=0)
            hdd_wwns = [
                env.add_disk(f"wwn-0x5000c500e5dee45{i}", f"sd{chr(ord('c') + i)}", rotational=1)
                for i in range(9)
            ]
            mount_sw = tmp / "srv" / "k8s-hdd-01" / "seaweedfs"
            mount_sw.mkdir(parents=True)

            # Pool already has 6 disks; spec appends 3 more (6 -> 9 expansion).
            spec = {
                "protected_boot_wwns": [boot0, boot1],
                "protected_lvm_wwns": [],
                "pool": {
                    "name": "k8s-hdd-01",
                    "vdev_type": "raidz2",
                    "expected_rotational": 1,
                    "ashift": 12,
                    "autotrim": "off",
                    "cachefile": "/etc/zfs/zpool.cache",
                    "compression": "zstd",
                    "atime": "off",
                    "xattr": "sa",
                    "recordsize": "1M",
                    "mountpoint": "none",
                    "disks": hdd_wwns,
                    "datasets": [
                        {
                            "name": "k8s-hdd-01/seaweedfs",
                            "mountpoint": str(mount_sw),
                            "canmount": "on",
                            "recordsize": "128K",
                            "rootcontext": "system_u:object_r:container_file_t:s0",
                            "defcontext": "system_u:object_r:container_file_t:s0",
                            "marker_name": ".k8s-zfs-dataset",
                            "marker_value": "k8s-hdd-01-seaweedfs-v1",
                        }
                    ],
                },
            }

            existing_status = (
                "  pool: k8s-hdd-01\n"
                " state: ONLINE\n"
                "config:\n"
                "        NAME        STATE\n"
                "        k8s-hdd-01  ONLINE\n"
                "          raidz2-0  ONLINE\n"
                + "".join(f"            {w}  ONLINE\n" for w in hdd_wwns[:6])
            )
            props = {
                ("zpool", "k8s-hdd-01", "autotrim"): "off",
                ("zpool", "k8s-hdd-01", "cachefile"): "/etc/zfs/zpool.cache",
                ("zfs", "k8s-hdd-01", "compression"): "zstd",
                ("zfs", "k8s-hdd-01", "atime"): "off",
                ("zfs", "k8s-hdd-01", "xattr"): "sa",
                ("zfs", "k8s-hdd-01", "recordsize"): "1M",
                ("zfs", "k8s-hdd-01", "mountpoint"): "none",
                ("zfs", "k8s-hdd-01/seaweedfs", "mountpoint"): str(mount_sw),
                ("zfs", "k8s-hdd-01/seaweedfs", "canmount"): "on",
                ("zfs", "k8s-hdd-01/seaweedfs", "recordsize"): "128K",
                ("zfs", "k8s-hdd-01/seaweedfs", "rootcontext"): "system_u:object_r:container_file_t:s0",
                ("zfs", "k8s-hdd-01/seaweedfs", "defcontext"): "system_u:object_r:container_file_t:s0",
                ("zfs", "k8s-hdd-01/seaweedfs", "mounted"): "yes",
            }
            cmds: list[list[str]] = []

            def fake_run(argv, *, check=True):
                cmds.append(argv)
                if argv[:2] == ["lsblk", "-J"]:
                    return fake_completed(json.dumps({"blockdevices": []}))
                if argv == ["zpool", "list", "-H", "-o", "name", "k8s-hdd-01"]:
                    return fake_completed("k8s-hdd-01\n")
                if argv == ["zpool", "list", "-H", "-o", "name"]:
                    return fake_completed("k8s-hdd-01\n")
                if argv == ["zpool", "list", "-H", "-o", "health", "k8s-hdd-01"]:
                    return fake_completed("ONLINE\n")
                if argv == ["zpool", "status", "-P", "k8s-hdd-01"]:
                    return fake_completed(existing_status)
                if len(argv) == 7 and argv[1] == "get":
                    return fake_completed(props[(argv[0], argv[6], argv[5])] + "\n")
                if argv == ["zfs", "list", "-H", "-o", "name", "k8s-hdd-01/seaweedfs"]:
                    return fake_completed("k8s-hdd-01/seaweedfs\n")
                if argv[0] in {"pvs", "blkid", "zdb"}:
                    return fake_completed("", rc=1)
                return fake_completed("", rc=0)

            patches = env.patch_path_helpers(mod) + [mock.patch.object(mod, "run_cmd", side_effect=fake_run)]
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                self.assertTrue(mod.reconcile_pool(spec, "apply", sysfs_root=env.sysfs))
                # Must attach ONLY ONE disk (index 6 of 0..8) per run for OpenZFS RAIDZ expansion.
                attaches = [c for c in cmds if c[:2] == ["zpool", "attach"]]
                self.assertEqual(attaches, [["zpool", "attach", "k8s-hdd-01", "raidz2-0", hdd_wwns[6]]])

                # Marker written atomically with mode 0444.
                marker = mount_sw / ".k8s-zfs-dataset"
                self.assertTrue(marker.is_file() and not marker.is_symlink())
                self.assertEqual(marker.read_text(encoding="utf-8"), "k8s-hdd-01-seaweedfs-v1\n")
                self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o444)

                # Reject symlinked marker.
                os.chmod(marker, 0o644)
                marker.unlink()
                evil = tmp / "evil"
                evil.write_text("k8s-hdd-01-seaweedfs-v1\n", encoding="utf-8")
                marker.symlink_to(evil)
                with self.assertRaisesRegex(mod.ReconcileError, "is a symlink"):
                    mod.reconcile_pool(spec, "apply", sysfs_root=env.sysfs)

    def test_lvm_flash_reconciler_kssd01_striped_and_kcp_vd1_guards(self):
        mod = load_module(LVM_ROLE / "files/reconcile-lvm-flash.py", "reconcile_lvm_flash")
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            env = FakeBlockEnv(Path(tmpdir))
            boot0 = env.add_disk("wwn-0x55cd2e414fded1df", "sda", rotational=0)
            boot1 = env.add_disk("wwn-0x55cd2e414fded542", "sdb", rotational=0)
            bay2 = env.add_disk("wwn-0x55cd2e404c15f707", "sdc", rotational=0)
            bay3 = env.add_disk("wwn-0x55cd2e404c17fbc0", "sdd", rotational=0)
            zfs0 = env.add_disk("wwn-0x5000cca050b8a934", "sde", rotational=0)

            kssd_spec = {
                "mode": "striped_wwn",
                "vg_name": "vg_linstor",
                "thinpool_name": "thinpool0",
                "extents": "95%FREE",
                "chunk_size": "64k",
                "stripes": 2,
                "stripe_size": "64k",
                "devices": [bay2, bay3],
                "h740p_min_bytes": 1450000000000,
                "h740p_max_bytes": 1700000000000,
                "protected_boot_wwns": [boot0, boot1],
                "protected_zfs_wwns": [zfs0],
            }

            cmds: list[list[str]] = []

            def fake_kssd_clean(argv, *, check=True):
                cmds.append(argv)
                if argv[:2] == ["lsblk", "-J"]:
                    return fake_completed(json.dumps({"blockdevices": []}))
                if argv[0] in {"zpool", "pvs", "vgs", "lvs", "blkid", "zdb"}:
                    return fake_completed("", rc=1)
                return fake_completed("", rc=0)

            patches = env.patch_path_helpers(mod) + [mock.patch.object(mod, "run_cmd", side_effect=fake_kssd_clean)]
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                self.assertTrue(mod.reconcile_lvm_flash(kssd_spec, "apply", sysfs_root=env.sysfs))
                self.assertIn(["pvcreate", "--yes", bay2], cmds)
                self.assertIn(["pvcreate", "--yes", bay3], cmds)
                self.assertIn(["vgcreate", "vg_linstor", bay2, bay3], cmds)
                self.assertIn(
                    ["lvcreate", "--yes", "--type", "thin-pool", "-i", "2", "-I", "64k", "-c", "64k", "-l", "95%FREE", "-n", "thinpool0", "vg_linstor"],
                    cmds,
                )

                # Reject Bays 0-1 boot mirror WWN or k8s-ssd-01 SAS WWN.
                for bad_dev in (boot0, zfs0):
                    bad_spec = dict(kssd_spec, devices=[bay2, bad_dev])
                    with self.assertRaisesRegex(mod.ReconcileError, "protected boot/ZFS"):
                        mod.reconcile_lvm_flash(bad_spec, "plan", sysfs_root=env.sysfs)

            # H740P VD1 mode on kcp01..03: selects 1.6 TB VD1 (/dev/sdb) and refuses 800 GB root VD0 (/dev/sda).
            kcp_spec = {
                "mode": "h740p_vd1",
                "vg_name": "vg_linstor",
                "thinpool_name": "thinpool0",
                "extents": "95%FREE",
                "chunk_size": "64k",
                "stripes": 1,
                "stripe_size": "64k",
                "devices": [],
                "h740p_min_bytes": 1450000000000,
                "h740p_max_bytes": 1700000000000,
                "protected_boot_wwns": [],
                "protected_zfs_wwns": [],
            }
            cmds.clear()

            def fake_kcp_run(argv, *, check=True):
                cmds.append(argv)
                if argv == ["lsblk", "-J", "-o", "NAME,PKNAME,MOUNTPOINTS,TYPE"]:
                    return fake_completed(
                        json.dumps(
                            {
                                "blockdevices": [
                                    {
                                        "name": "sda",
                                        "type": "disk",
                                        "mountpoints": [None],
                                        "children": [
                                            {"name": "sda1", "pkname": "sda", "type": "part", "mountpoints": ["/boot/efi"]},
                                            {"name": "sda2", "pkname": "sda", "type": "part", "mountpoints": ["/"]},
                                        ],
                                    },
                                    {"name": "sdb", "type": "disk", "mountpoints": [None]},
                                ]
                            }
                        )
                    )
                if argv == ["lsblk", "-J", "-b", "-d", "-o", "NAME,PATH,SIZE,ROTA,TYPE"]:
                    return fake_completed(
                        json.dumps(
                            {
                                "blockdevices": [
                                    {"name": "sda", "path": "/dev/sda", "size": 800000000000, "rota": False, "type": "disk"},
                                    {"name": "sdb", "path": "/dev/sdb", "size": 1599000000000, "rota": False, "type": "disk"},
                                ]
                            }
                        )
                    )
                if argv[0] in {"zpool", "pvs", "vgs", "lvs", "blkid", "zdb"}:
                    return fake_completed("", rc=1)
                return fake_completed("", rc=0)

            with mock.patch.object(mod, "run_cmd", side_effect=fake_kcp_run):
                self.assertTrue(mod.reconcile_lvm_flash(kcp_spec, "apply", sysfs_root=env.sysfs))
                self.assertIn(["pvcreate", "--yes", "/dev/sdb"], cmds)
                self.assertIn(["vgcreate", "vg_linstor", "/dev/sdb"], cmds)
                self.assertIn(
                    ["lvcreate", "--yes", "--type", "thin-pool", "-c", "64k", "-l", "95%FREE", "-n", "thinpool0", "vg_linstor"],
                    cmds,
                )
                # Ensure VD0 (/dev/sda) is never touched.
                self.assertFalse(any("/dev/sda" in c for c in cmds))

            # If even a 1.6 TB disk backs '/', it must be excluded and fail closed.
            def fake_kcp_root_is_16tb(argv, *, check=True):
                if argv == ["lsblk", "-J", "-o", "NAME,PKNAME,MOUNTPOINTS,TYPE"]:
                    return fake_completed(
                        json.dumps(
                            {
                                "blockdevices": [
                                    {
                                        "name": "sdb",
                                        "type": "disk",
                                        "mountpoints": [None],
                                        "children": [{"name": "sdb2", "pkname": "sdb", "type": "part", "mountpoints": ["/"]}],
                                    }
                                ]
                            }
                        )
                    )
                return fake_kcp_run(argv, check=check)

            with mock.patch.object(mod, "run_cmd", side_effect=fake_kcp_root_is_16tb):
                with self.assertRaisesRegex(mod.ReconcileError, "expected exactly 1 unprotected"):
                    mod.reconcile_lvm_flash(kcp_spec, "plan", sysfs_root=env.sysfs)


if __name__ == "__main__":
    unittest.main()
