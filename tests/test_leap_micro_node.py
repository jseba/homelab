"""Offline validation of k8s-inventory.yml and the leap_micro_node Ansible role, templates, and health-checker plugin."""
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import tomllib
import unittest
import warnings

import yaml

os.environ.setdefault("ANSIBLE_LOCAL_TEMP", str(Path(tempfile.gettempdir()) / "ansible-local"))

ROOT = Path(__file__).resolve().parents[1]
IDRAC_INVENTORY = ROOT / "ansible/idrac-inventory.yml"
K8S_INVENTORY = ROOT / "ansible/k8s-inventory.yml"
LEAP_MICRO_NODE_PLAYBOOK = ROOT / "ansible/leap-micro-node.yml"
ROLE_DIR = ROOT / "ansible/roles/leap_micro_node"


def trust_recursive(value, trust_fn):
    if isinstance(value, str):
        return trust_fn(value)
    if isinstance(value, list):
        return [trust_recursive(item, trust_fn) for item in value]
    if isinstance(value, dict):
        return {key: trust_recursive(val, trust_fn) for key, val in value.items()}
    return value


def write_executable(path: Path, content: str):
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class LeapMicroNodeRoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ansible.inventory.manager import InventoryManager
        from ansible.parsing.dataloader import DataLoader
        from ansible.template import Templar, trust_as_template

        cls.loader = DataLoader()
        cls.Templar = Templar
        cls.trust_as_template = staticmethod(trust_as_template)

        cls.idrac_inv = InventoryManager(loader=cls.loader, sources=[str(IDRAC_INVENTORY)])
        cls.k8s_inv = InventoryManager(loader=cls.loader, sources=[str(K8S_INVENTORY)])
        cls.role_defaults = cls.loader.load_from_file(str(ROLE_DIR / "defaults/main.yml"))

        cls.k8s_hosts = sorted(host.name for host in cls.k8s_inv.get_hosts("k8s_nodes"))
        cls.groups = {
            name: sorted(host.name for host in grp.get_hosts())
            for name, grp in cls.k8s_inv.groups.items()
        }
        cls.hostvars = {}
        for host_name in cls.k8s_hosts:
            host_obj = cls.k8s_inv.get_host(host_name)
            merged = {}
            for grp in host_obj.get_groups():
                merged.update(grp.get_vars())
            merged.update(host_obj.get_vars())
            cls.hostvars[host_name] = merged

    def render_for_host(self, host_name, template_name, extra_vars=None):
        variables = {
            **self.role_defaults,
            **self.hostvars[host_name],
            "inventory_hostname": host_name,
            "groups": self.groups,
            "hostvars": self.hostvars,
        }
        if extra_vars:
            variables.update(extra_vars)
        trusted = trust_recursive(variables, self.trust_as_template)
        templar = self.Templar(loader=self.loader, variables=trusted)
        tpl = (ROLE_DIR / "templates" / template_name).read_text(encoding="utf-8")
        return templar.template(self.trust_as_template(tpl))

    def test_k8s_inventory_matches_idrac_inventory_one_to_one(self):
        idrac_hosts = sorted(host.name for host in self.idrac_inv.get_hosts("idracs"))
        self.assertEqual(len(self.k8s_hosts), 8)
        self.assertEqual(len(idrac_hosts), 8)

        idrac_by_k8s_name = {}
        for idrac_name in idrac_hosts:
            host_obj = self.idrac_inv.get_host(idrac_name)
            merged = {}
            for grp in host_obj.get_groups():
                merged.update(grp.get_vars())
            merged.update(host_obj.get_vars())
            idrac_by_k8s_name[merged["k8s_hostname"]] = (idrac_name, merged)

        self.assertEqual(set(self.k8s_hosts), set(idrac_by_k8s_name.keys()))
        for name in self.k8s_hosts:
            kv = self.hostvars[name]
            idrac_name, iv = idrac_by_k8s_name[name]
            self.assertEqual(kv["idrac_host"], idrac_name)
            self.assertEqual(kv["ansible_host"], iv["k8s_mgmt_ipv4"])
            self.assertEqual(kv["chassis_model"], iv["idrac_model"])
            self.assertEqual(kv["rack_u"], iv["rack_u"])
            self.assertEqual(kv["rack_height_u"], iv["rack_height_u"])
            self.assertEqual(kv["boot_mac"], iv["idrac_boot_mac"])
            self.assertEqual(kv["uplink_interface"], iv["k8s_boot_uplink_interface"])
            self.assertEqual(kv["storage_vlan_ipv4"], iv["k8s_storage_vlan_ipv4"])
            self.assertEqual(kv["boot_disk_mode"], iv["k8s_boot_disk_mode"])

            if name == "kssd01":
                self.assertEqual(kv["storage_vlan_interface"], "ens6f1np1.240")
                self.assertEqual(kv["zfs_pools"], ["k8s-ssd-01"])
            elif name == "khdd01":
                self.assertEqual(kv["storage_vlan_interface"], "eno1np0.240")
                self.assertEqual(kv["zfs_pools"], ["k8s-hdd-01"])
            else:
                self.assertEqual(kv["storage_vlan_interface"], "eno1np0.240")
                self.assertNotIn("zfs_pools", kv)

        for group_name in ("k8s_cp", "k8s_worker_elastic", "k8s_storage_ssd", "k8s_storage_hdd"):
            idrac_members = {
                idrac_by_k8s_name[k][0] for k in self.groups[group_name]
            }
            expected_idrac_members = {h.name for h in self.idrac_inv.get_hosts(group_name)}
            self.assertEqual(idrac_members, expected_idrac_members, f"Group {group_name} drifted between inventories")

    def test_network_keyfiles_systemd_dropins_and_runtime_configs_render_cleanly(self):
        for name in self.k8s_hosts:
            kv = self.hostvars[name]
            with self.subTest(host=name):
                cilium_conf = self.render_for_host(name, "99-cilium.conf.j2")
                self.assertIn("unmanaged-devices=interface-name:lxc*;interface-name:cilium*;interface-name:genev*", cilium_conf)

                uplink_nm = self.render_for_host(name, "uplink.nmconnection.j2")
                self.assertIn(f"interface-name={kv['uplink_interface']}\n", uplink_nm)
                self.assertIn(f"mac-address={kv['boot_mac'].upper()}\n", uplink_nm)
                self.assertIn("dhcp-client-id=mac\n", uplink_nm)
                self.assertIn("route-metric=1024\n", uplink_nm)
                self.assertIn("may-fail=false\n", uplink_nm)
                self.assertIn("[ipv6]\nmethod=disabled\n", uplink_nm)

                vlan_nm = self.render_for_host(name, "storage-vlan-240.nmconnection.j2")
                self.assertIn(f"interface-name={kv['storage_vlan_interface']}\n", vlan_nm)
                self.assertIn("id=240\n", vlan_nm)
                self.assertIn(f"parent={kv['uplink_interface']}\n", vlan_nm)
                self.assertIn("mtu=1500\n", vlan_nm)
                self.assertIn(f"address1={kv['storage_vlan_ipv4']}/28\n", vlan_nm)
                self.assertIn("never-default=true\n", vlan_nm)
                self.assertIn("ignore-auto-dns=true\n", vlan_nm)
                self.assertIn("may-fail=false\n", vlan_nm)

                if kv["chassis_model"] == "R640":
                    link_cfg = self.render_for_host(name, "10-r640-uplink.link.j2")
                    self.assertIn("Driver=mlx5_core\n", link_cfg)
                    self.assertIn("Path=pci-0000:19:00.0* pci-0000:1a:00.0*\n", link_cfg)
                    self.assertIn(f"MACAddress={kv['boot_mac'].lower()}\n", link_cfg)
                    self.assertIn("Name=r640-uplink\n", link_cfg)

                kubelet_dropin = self.render_for_host(name, "kubelet-network-ordering.conf.j2")
                self.assertIn("After=NetworkManager-wait-online.service\n", kubelet_dropin)
                self.assertIn("Wants=NetworkManager-wait-online.service\n", kubelet_dropin)

                containerd_toml = tomllib.loads(self.render_for_host(name, "containerd-config.toml.j2"))
                self.assertEqual(containerd_toml["version"], 2)
                cri = containerd_toml["plugins"]["io.containerd.grpc.v1.cri"]
                self.assertTrue(cri["enable_selinux"])
                self.assertEqual(cri["containerd"]["snapshotter"], "overlayfs")
                self.assertTrue(cri["containerd"]["runtimes"]["runc"]["options"]["SystemdCgroup"])

                repo = self.render_for_host(name, "kubernetes.repo.j2")
                self.assertIn("baseurl=https://pkgs.k8s.io/core:/stable:/v1.36/rpm/\n", repo)
                self.assertIn("gpgcheck=1\n", repo)
                self.assertIn("repo_gpgcheck=1\n", repo)

                self.assertIn("options drbd usermode_helper=disabled\n", self.render_for_host(name, "modprobe-drbd.conf.j2"))
                drbd_mods = self.render_for_host(name, "modules-drbd.conf.j2")
                self.assertIn("drbd\n", drbd_mods)
                self.assertIn("drbd_transport_tcp\n", drbd_mods)

                self.assertIn("REBOOT_METHOD=kured\n", self.render_for_host(name, "transactional-update.conf.j2"))

                hc_dropin = self.render_for_host(name, "health-checker-ordering.conf.j2")
                self.assertIn("systemd-modules-load.service NetworkManager-wait-online.service", hc_dropin)
                if name in ("kssd01", "khdd01"):
                    self.assertIn("zfs-import-cache.service zfs-mount.service", hc_dropin)
                else:
                    self.assertNotIn("zfs-import-cache.service", hc_dropin)

                # Verify nodatacow directory selection: /var/lib/etcd only on control planes.
                trusted = trust_recursive(
                    {
                        **self.role_defaults,
                        **kv,
                        "inventory_hostname": name,
                        "groups": self.groups,
                    },
                    self.trust_as_template,
                )
                templar = self.Templar(loader=self.loader, variables=trusted)
                nocow_dirs = templar.template(trusted["leap_micro_nocow_dirs"])
                paths = [entry["path"] for entry in nocow_dirs]
                self.assertIn("/var/lib/vector-kubernetes-logs", paths)
                if name in self.groups["k8s_cp"]:
                    self.assertIn("/var/lib/etcd", paths)
                else:
                    self.assertNotIn("/var/lib/etcd", paths)

    def test_health_checker_plugin_behavior_across_drbd_vlan_and_zfs_states(self):
        for host_name in ("kcp01", "kssd01", "khdd01"):
            script_text = self.render_for_host(host_name, "90-k8s-storage.sh.j2")
            syntax = subprocess.run(["bash", "-n"], input=script_text, capture_output=True, text=True, timeout=5)
            self.assertEqual(syntax.returncode, 0, syntax.stderr)

            kv = self.hostvars[host_name]
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                plugin = tmp / "90-k8s-storage.sh"
                write_executable(plugin, script_text)

                sysfs = tmp / "sys"
                drbd_param = sysfs / "module/drbd/parameters/usermode_helper"
                drbd_param.parent.mkdir(parents=True)
                drbd_param.write_text("disabled\n", encoding="utf-8")
                (sysfs / "module/drbd_transport_tcp").mkdir(parents=True)

                mock_bin = tmp / "bin"
                mock_bin.mkdir()
                write_executable(
                    mock_bin / "ip",
                    f"#!/bin/sh\necho '10: {kv['storage_vlan_interface']}    inet {kv['storage_vlan_ipv4']}/28 brd 192.168.240.15 scope global {kv['storage_vlan_interface']}'\n",
                )
                zpool_health_file = tmp / "zpool_health"
                zpool_health_file.write_text("ONLINE\n", encoding="utf-8")
                write_executable(
                    mock_bin / "zpool",
                    f"#!/bin/sh\ncat '{zpool_health_file}'\n",
                )
                write_executable(mock_bin / "systemctl", "#!/bin/sh\nexit 0\n")

                zpool_cache = tmp / "zpool.cache"
                base_env = {
                    **os.environ,
                    "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}",
                    "HEALTH_CHECKER_SYSFS_ROOT": str(sysfs),
                    "HEALTH_CHECKER_ZPOOL_CACHE": str(zpool_cache),
                }

                # 1. Healthy baseline (pre-ZFS-init on R740xds, or standard on R640s) passes.
                res = subprocess.run([str(plugin), "check"], env=base_env, capture_output=True, text=True, timeout=5)
                self.assertEqual(res.returncode, 0, f"{host_name} failed healthy check: {res.stderr}")

                # 2. Wrong DRBD usermode_helper fails closed (triggers rollback).
                drbd_param.write_text("/sbin/drbdadm\n", encoding="utf-8")
                res = subprocess.run([str(plugin), "check"], env=base_env, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("usermode_helper", res.stderr)
                drbd_param.write_text("disabled\n", encoding="utf-8")

                # 3. Missing drbd_transport_tcp module fails closed.
                (sysfs / "module/drbd_transport_tcp").rmdir()
                res = subprocess.run([str(plugin), "check"], env=base_env, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(res.returncode, 0)
                (sysfs / "module/drbd_transport_tcp").mkdir(parents=True)

                # 4. Missing VLAN 240 IP fails closed.
                write_executable(mock_bin / "ip", "#!/bin/sh\necho ''\n")
                res = subprocess.run([str(plugin), "check"], env=base_env, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(res.returncode, 0)
                write_executable(
                    mock_bin / "ip",
                    f"#!/bin/sh\necho '10: {kv['storage_vlan_interface']}    inet {kv['storage_vlan_ipv4']}/28 scope global {kv['storage_vlan_interface']}'\n",
                )

                # 5. ZFS checks on R740xds once zpool.cache exists.
                if "zfs_pools" in kv:
                    zpool_cache.write_bytes(b"cache")
                    # Missing /sys/module/zfs must fail (triggers rollback on broken zfs-kmp-default).
                    res = subprocess.run([str(plugin), "check"], env=base_env, capture_output=True, text=True, timeout=5)
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("zfs kernel module", res.stderr)

                    (sysfs / "module/zfs").mkdir(parents=True)
                    res = subprocess.run([str(plugin), "check"], env=base_env, capture_output=True, text=True, timeout=5)
                    self.assertEqual(res.returncode, 0, res.stderr)

                    zpool_health_file.write_text("FAULTED\n", encoding="utf-8")
                    res = subprocess.run([str(plugin), "check"], env=base_env, capture_output=True, text=True, timeout=5)
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("unhealthy or missing", res.stderr)

                # 6. stop mode exits cleanly; unknown arg exits non-zero.
                self.assertEqual(
                    subprocess.run([str(plugin), "stop"], env=base_env, capture_output=True, text=True, timeout=5).returncode,
                    0,
                )
                self.assertNotEqual(
                    subprocess.run([str(plugin), "bogus"], env=base_env, capture_output=True, text=True, timeout=5).returncode,
                    0,
                )

    def test_sync_efi_backup_script_mirrors_files_and_handles_degraded_mount(self):
        script_text = self.render_for_host("kssd01", "sync-efi-backup.sh.j2")
        syntax = subprocess.run(["bash", "-n"], input=script_text, capture_output=True, text=True, timeout=5)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            sync_script = tmp / "sync-efi-backup.sh"
            write_executable(sync_script, script_text)

            src = tmp / "efi"
            dst = tmp / "efi-backup"
            (src / "EFI/opensuse").mkdir(parents=True)
            (src / "EFI/opensuse/grubx64.efi").write_text("loader-v2", encoding="utf-8")
            dst.mkdir()
            (dst / "stale.txt").write_text("stale", encoding="utf-8")

            mock_bin = tmp / "bin"
            mock_bin.mkdir()
            write_executable(mock_bin / "mountpoint", "#!/bin/sh\nexit 0\n")
            env = {
                **os.environ,
                "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}",
                "EFI_SYNC_SRC": str(src),
                "EFI_SYNC_DST": str(dst),
            }
            res = subprocess.run([str(sync_script)], env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((dst / "EFI/opensuse/grubx64.efi").read_text(encoding="utf-8"), "loader-v2")
            self.assertFalse((dst / "stale.txt").exists())

            # When backup ESP is unmounted (degraded mirror), exit 0 without modifying dst.
            write_executable(
                mock_bin / "mountpoint",
                f"#!/bin/sh\n[ \"$2\" = '{src}' ] && exit 0 || exit 1\n",
            )
            res = subprocess.run([str(sync_script)], env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_role_task_files_and_leap_micro_playbook_compile_cleanly(self):
        from ansible.inventory.manager import InventoryManager
        from ansible.playbook import Playbook
        from ansible.plugins.loader import init_plugin_loader
        from ansible.vars.manager import VariableManager

        for task_file in (
            "main.yml",
            "validate.yml",
            "network.yml",
            "runtime_selinux.yml",
            "packages_and_modules.yml",
            "updates_and_health.yml",
        ):
            parsed = yaml.safe_load((ROLE_DIR / "tasks" / task_file).read_text(encoding="utf-8"))
            self.assertIsInstance(parsed, list, f"{task_file} must parse as a list of Ansible tasks")
            self.assertGreater(len(parsed), 0)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            init_plugin_loader()

        self.loader.set_basedir(str(ROOT / "ansible"))
        inv = InventoryManager(loader=self.loader, sources=[str(K8S_INVENTORY)])
        var_mgr = VariableManager(loader=self.loader, inventory=inv)
        pb = Playbook.load(str(LEAP_MICRO_NODE_PLAYBOOK), variable_manager=var_mgr, loader=self.loader)
        plays = pb.get_plays()
        self.assertEqual(len(plays), 1)
        self.assertEqual(plays[0].serial, 1)
        self.assertTrue(plays[0].any_errors_fatal)


if __name__ == "__main__":
    unittest.main()
