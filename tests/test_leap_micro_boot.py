"""Offline validation of Leap Micro 6.2 boot artifacts, nginx/dnsmasq templates, iPXE dispatch, and per-UUID Ignition/Combustion profiles."""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

os.environ.setdefault("ANSIBLE_LOCAL_TEMP", str(Path(tempfile.gettempdir()) / "ansible-local"))

ROOT = Path(__file__).resolve().parents[1]
IDRAC_INVENTORY = ROOT / "ansible/idrac-inventory.yml"
ROUTER_INVENTORY = ROOT / "ansible/inventory.yml"
ROUTER_GROUP_VARS = ROOT / "ansible/group_vars/routers.yml"
ROUTER_HOST_VARS = ROOT / "ansible/host_vars/router.yml"
DNSMASQ_DEFAULTS = ROOT / "ansible/roles/router_dnsmasq/defaults/main.yml"
LEAP_MICRO_ROLE = ROOT / "ansible/roles/router_leap_micro_boot"

SYNTHETIC_SSH_PUBKEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl ansible@test.invalid"
)

PROTECTED_KSSD01_DATA_WWIDS = (
    # Bays 2-3 (2x800 GB LINSTOR flash)
    "55cd2e404c15f707",
    "55cd2e404c17fbc0",
    # Bays 8-13+ (k8s-ssd-01 9x1.6 TB SAS SSDs)
    "5000cca050b8a934",
    "5000cca050bd4ffc",
    "5000cca050b8dd98",
    "5000cca050163140",
    "5000cca050bd3cf4",
    "5000cca050ad7224",
    "5000cca050bd2f7c",
    "5000cca050bd38b0",
    "5000cca050b8dd44",
)

PROTECTED_KHDD01_DATA_WWIDS = (
    # Bays 0-5 (k8s-hdd-01 6x20 TB HDDs)
    "5000c500e5dee451",
    "5000c500e5611a35",
    "5000c500e561087a",
    "5000c500e6f03647",
    "5000c500e56082b9",
    "5000c500e5e2a1ec",
)

ALL_PROTECTED_DATA_WWIDS = PROTECTED_KSSD01_DATA_WWIDS + PROTECTED_KHDD01_DATA_WWIDS


def trust_recursive(value, trust_fn):
    if isinstance(value, str):
        return trust_fn(value)
    if isinstance(value, list):
        return [trust_recursive(item, trust_fn) for item in value]
    if isinstance(value, dict):
        return {key: trust_recursive(val, trust_fn) for key, val in value.items()}
    return value


def decode_data_uri(uri):
    prefix = "data:text/plain;charset=utf-8;base64,"
    if not uri.startswith(prefix):
        raise AssertionError(f"Expected base64 data URI, got {uri!r}")
    return base64.b64decode(uri[len(prefix):]).decode("utf-8")


class LeapMicroBootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ansible.inventory.manager import InventoryManager
        from ansible.parsing.dataloader import DataLoader
        from ansible.template import Templar, trust_as_template

        cls.loader = DataLoader()
        cls.Templar = Templar
        cls.trust_as_template = staticmethod(trust_as_template)

        cls.inv = InventoryManager(loader=cls.loader, sources=[str(IDRAC_INVENTORY)])
        cls.enrollment_hosts = sorted(host.name for host in cls.inv.get_hosts("idrac_talos_enrollment"))
        cls.hostvars = {}
        for host_name in cls.enrollment_hosts:
            host_obj = cls.inv.get_host(host_name)
            merged = {}
            for grp in host_obj.get_groups():
                merged.update(grp.get_vars())
            merged.update(host_obj.get_vars())
            cls.hostvars[host_name] = merged

        cls.routers_group = cls.loader.load_from_file(str(ROUTER_GROUP_VARS))
        cls.dnsmasq_defaults = cls.loader.load_from_file(str(DNSMASQ_DEFAULTS))
        cls.router_host_vars = cls.loader.load_from_file(str(ROUTER_HOST_VARS))
        cls.leap_micro_defaults = cls.loader.load_from_file(str(LEAP_MICRO_ROLE / "defaults/main.yml"))

    def render_template(self, template_path, extra_vars=None):
        variables = {
            **self.dnsmasq_defaults,
            **self.leap_micro_defaults,
            **self.routers_group,
            **self.router_host_vars,
            "playbook_dir": str(ROOT / "ansible"),
            "groups": {"idrac_talos_enrollment": self.enrollment_hosts},
            "hostvars": self.hostvars,
            "leap_micro_resolved_ssh_pubkey": SYNTHETIC_SSH_PUBKEY,
        }
        if extra_vars:
            variables.update(extra_vars)
        trusted_vars = trust_recursive(variables, self.trust_as_template)
        templar = self.Templar(loader=self.loader, variables=trusted_vars)
        tpl = Path(template_path).read_text(encoding="utf-8")
        return templar.template(self.trust_as_template(tpl))

    def test_pinned_default_selfinstall_artifact_and_router_boot_invariants(self):
        self.assertEqual(self.leap_micro_defaults["leap_micro_version"], "6.2")
        self.assertEqual(self.leap_micro_defaults["leap_micro_image_flavor"], "Default-SelfInstall")
        self.assertEqual(self.leap_micro_defaults["leap_micro_build"], "Build12.9")
        self.assertFalse(self.leap_micro_defaults["router_services_leap_micro_boot_enabled"])
        self.assertTrue(self.router_host_vars["router_services_leap_micro_boot_enabled"])
        self.assertFalse(self.router_host_vars["router_services_ipv6_ra_enabled"])

        trusted = trust_recursive(self.leap_micro_defaults, self.trust_as_template)
        templar = self.Templar(loader=self.loader, variables=trusted)
        tar_url = templar.template(trusted["leap_micro_install_tar_url"]).strip()
        self.assertEqual(
            tar_url,
            "https://download.opensuse.org/distribution/leap-micro/6.2/appliances/"
            "openSUSE-Leap-Micro.x86_64-6.2-Default-SelfInstall-Build12.9.install.tar",
        )
        self.assertNotIn("Base-SelfInstall", tar_url)
        self.assertEqual(
            self.leap_micro_defaults["leap_micro_install_tar_checksum"],
            "sha256:e7075e87d1690b4c2a5dc1b359adddb571c410a67f3e143fa3da30d1f8ac7fde",
        )
        self.assertEqual(
            self.dnsmasq_defaults["router_services_pxe_loader_checksum"],
            "sha256:36181cff986a155f96b9153a3f08f1254e9ef1d78395ef3ba5d1e56b498ef033",
        )

    def test_nginx_and_dnsmasq_templates_preserve_talos_default_and_enable_leap_micro_cleanly(self):
        nginx_tpl = ROOT / "ansible/roles/router_dnsmasq/templates/httpboot-nginx.conf.j2"
        dnsmasq_tpl = ROOT / "ansible/roles/router_dnsmasq/templates/dnsmasq.conf.j2"

        # Default (disabled): Talos boot URL remains active; /leap-micro is not exposed.
        nginx_off = self.render_template(nginx_tpl, {"router_services_leap_micro_boot_enabled": False})
        self.assertIn("location = /ipxe.efi", nginx_off)
        self.assertNotIn("/leap-micro", nginx_off)
        dnsmasq_off = self.render_template(dnsmasq_tpl, {"router_services_leap_micro_boot_enabled": False})
        self.assertIn("https://pxe.factory.talos.dev/pxe/", dnsmasq_off)
        self.assertNotIn("enable-ra", dnsmasq_off)
        self.assertIn("http://172.16.0.67/ipxe.efi", dnsmasq_off)

        # Enabled: local HTTP /leap-micro read-only endpoints exposed and advertised to allowlisted MACs.
        nginx_on = self.render_template(nginx_tpl, {"router_services_leap_micro_boot_enabled": True})
        self.assertIn("autoindex off;", nginx_on)
        self.assertIn("location = /leap-micro/boot.ipxe", nginx_on)
        self.assertIn(
            "location ~ ^/leap-micro/images/(vmlinuz|initrd|image\\.(xz|sha256|kernel|initrd|config\\.bootoptions))$",
            nginx_on,
        )
        self.assertIn(
            'location ~ "^/leap-micro/hosts/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/(config\\.ign|combustion\\.sh)$"',
            nginx_on,
        )
        dnsmasq_on = self.render_template(dnsmasq_tpl, {"router_services_leap_micro_boot_enabled": True})
        self.assertIn("dhcp-boot=tag:talos-enroll,tag:uefi-x86_64,tag:ipxe,http://172.16.0.67/leap-micro/boot.ipxe", dnsmasq_on)
        self.assertNotIn("enable-ra", dnsmasq_on)

    def test_boot_ipxe_dispatches_all_eight_hosts_fail_closed_with_exact_disk_guards(self):
        rendered = self.render_template(LEAP_MICRO_ROLE / "templates/boot.ipxe.j2")
        self.assertTrue(rendered.startswith("#!ipxe\n"))
        self.assertIn("set base http://172.16.0.67/leap-micro", rendered)
        self.assertIn("initrd --name initrd ${base}/images/initrd", rendered)
        self.assertIn(
            "kernel ${base}/images/vmlinuz initrd=initrd rd.kiwi.install.pxe "
            "rd.kiwi.install.image=${base}/images/image.xz ${disk_opts} "
            "rd.kiwi.install.pass.bootparam rd.neednet=1 ip=dhcp biosdevname=0 "
            "security=selinux selinux=1 "
            "ignition.firstboot combustion.firstboot "
            "ignition.config.url=${base}/hosts/${host_uuid}/config.ign "
            "combustion.url=${base}/hosts/${host_uuid}/combustion.sh "
            "console=tty0 console=ttyS0,115200n8",
            rendered,
        )
        self.assertIn("Unrecognized boot NIC MAC", rendered)

        for inv_host in self.enrollment_hosts:
            h = self.hostvars[inv_host]
            mac = h["idrac_boot_mac"].lower()
            name = h["k8s_hostname"]
            uuid = h["idrac_system_uuid"].lower()
            self.assertIn(f"iseq ${{mac}} {mac} && goto host_{name} ||", rendered)
            self.assertIn(f":host_{name}\n", rendered)
            self.assertIn(f"set host_uuid {uuid}\n", rendered)

            # Extract the per-host stanza to confirm exact disk selector.
            stanza_start = rendered.index(f":host_{name}\n")
            stanza_end = rendered.index("goto boot_leap_micro", stanza_start)
            stanza = rendered[stanza_start:stanza_end]
            if name == "kssd01":
                self.assertIn("rd.kiwi.oem.installdevice=/dev/disk/by-id/wwn-0x55cd2e414fded1df", stanza)
            elif name == "khdd01":
                self.assertIn("rd.kiwi.oem.installdevice=/dev/disk/by-id/wwn-0x500a07511f92a076", stanza)
            else:
                self.assertIn("rd.kiwi.oem.installdevice=/dev/disk/by-path/pci-0000:18:00.0-scsi-0:2:0:0", stanza)

        for protected_wwid in ALL_PROTECTED_DATA_WWIDS:
            self.assertNotIn(protected_wwid, rendered, f"Protected data disk {protected_wwid} leaked into boot.ipxe")

        # Verify optional explicit k8s_boot_disk_device on an R640 switches from maxdisk to installdevice.
        override_hostvars = {k: dict(v) for k, v in self.hostvars.items()}
        override_hostvars["idrac-7BM0G73"]["k8s_boot_disk_device"] = "/dev/disk/by-id/wwn-0x6000000000000001"
        override_rendered = self.render_template(
            LEAP_MICRO_ROLE / "templates/boot.ipxe.j2",
            {"hostvars": override_hostvars},
        )
        start = override_rendered.index(":host_kcp01\n")
        end = override_rendered.index("goto boot_leap_micro", start)
        self.assertIn(
            "rd.kiwi.oem.installdevice=/dev/disk/by-id/wwn-0x6000000000000001",
            override_rendered[start:end],
        )

    def test_ignition_profiles_render_valid_v34_json_for_all_eight_hosts(self):
        for inv_host in self.enrollment_hosts:
            h = self.hostvars[inv_host]
            name = h["k8s_hostname"]
            with self.subTest(host=name):
                raw = self.render_template(
                    LEAP_MICRO_ROLE / "templates/ignition.json.j2",
                    {
                        "leap_micro_target_inventory_host": inv_host,
                        "leap_micro_target_host": h,
                    },
                )
                doc = json.loads(raw)
                self.assertEqual(doc["ignition"]["version"], "3.4.0")
                self.assertNotIn("passwd", doc)

                files_by_path = {entry["path"]: entry for entry in doc["storage"]["files"]}
                self.assertEqual(decode_data_uri(files_by_path["/etc/hostname"]["contents"]["source"]), f"{name}\n")
                self.assertEqual(files_by_path["/etc/sudoers.d/ansible"]["mode"], 0o440)
                self.assertEqual(
                    decode_data_uri(files_by_path["/etc/sudoers.d/ansible"]["contents"]["source"]),
                    "ansible ALL=(ALL) NOPASSWD: ALL\n",
                )

                nm_file = files_by_path["/etc/NetworkManager/system-connections/uplink.nmconnection"]
                self.assertEqual(nm_file["mode"], 0o600)
                nm_text = decode_data_uri(nm_file["contents"]["source"])
                self.assertIn(f"interface-name={h['k8s_boot_uplink_interface']}\n", nm_text)
                self.assertIn(f"mac-address={h['idrac_boot_mac'].upper()}\n", nm_text)
                self.assertIn("dhcp-client-id=mac\n", nm_text)
                self.assertIn("route-metric=1024\n", nm_text)
                self.assertIn("[ipv6]\nmethod=disabled\n", nm_text)

                self.assertNotIn("/etc/systemd/network/10-r640-uplink.link", files_by_path)

                self.assertEqual(
                    doc["storage"]["links"],
                    [{"path": "/etc/udev/rules.d/71-biosdevname.rules", "target": "/dev/null", "overwrite": True}],
                )
                if h["k8s_boot_disk_mode"] == "btrfs_raid1":
                    self.assertEqual(
                        doc["storage"]["disks"],
                        [{"device": h["k8s_boot_disk_mirror"], "wipeTable": True}],
                    )
                else:
                    self.assertNotIn("disks", doc["storage"])
                self.assertEqual(
                    decode_data_uri(files_by_path["/etc/NetworkManager/conf.d/10-no-auto-default.conf"]["contents"]["source"]),
                    "[main]\nno-auto-default=*\n",
                )
                self.assertEqual(
                    doc["systemd"]["units"],
                    [{"name": "sshd.service", "enabled": True}],
                )

                for protected_wwid in ALL_PROTECTED_DATA_WWIDS:
                    self.assertNotIn(protected_wwid, raw)

    def test_combustion_scripts_pass_bash_syntax_and_isolate_boot_disks_from_data_disks(self):
        for inv_host in self.enrollment_hosts:
            h = self.hostvars[inv_host]
            name = h["k8s_hostname"]
            with self.subTest(host=name):
                script = self.render_template(
                    LEAP_MICRO_ROLE / "templates/combustion.sh.j2",
                    {
                        "leap_micro_target_inventory_host": inv_host,
                        "leap_micro_target_host": h,
                    },
                )
                syntax = subprocess.run(
                    ["bash", "-n"],
                    input=script,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(syntax.returncode, 0, f"{name} combustion syntax error: {syntax.stderr}")
                self.assertIn("# combustion: network", script)
                self.assertIn(f'HOST_NAME="{name}"', script)
                self.assertIn(f'HOST_UUID="{h["idrac_system_uuid"].lower()}"', script)
                self.assertIn('SSH_USER="ansible"', script)
                self.assertIn("mount /home", script)
                self.assertIn(SYNTHETIC_SSH_PUBKEY, script)
                self.assertIn("systemctl enable sshd.service", script)

                if name == "kssd01":
                    self.assertIn('PRIMARY_DISK="/dev/disk/by-id/wwn-0x55cd2e414fded1df"', script)
                    self.assertIn('MIRROR_DISK="/dev/disk/by-id/wwn-0x55cd2e414fded542"', script)
                    self.assertIn('MIN_BYTES="200000000000"', script)
                    self.assertIn('MAX_BYTES="260000000000"', script)
                    self.assertIn("btrfs balance start -dconvert=raid1 -mconvert=raid1 /", script)
                    self.assertIn("/boot/efi-backup", script)
                    self.assertIn("efibootmgr", script)
                    self.assertIn("zfs_member", script)
                    self.assertNotIn("500a07511f92a076", script)
                    self.assertNotIn("500a07511fd30103", script)
                elif name == "khdd01":
                    self.assertIn('PRIMARY_DISK="/dev/disk/by-id/wwn-0x500a07511f92a076"', script)
                    self.assertIn('MIRROR_DISK="/dev/disk/by-id/wwn-0x500a07511fd30103"', script)
                    self.assertIn('MIN_BYTES="100000000000"', script)
                    self.assertIn('MAX_BYTES="140000000000"', script)
                    self.assertIn("btrfs balance start -dconvert=raid1 -mconvert=raid1 /", script)
                    self.assertIn("/boot/efi-backup", script)
                    self.assertIn("efibootmgr", script)
                    self.assertIn("zfs_member", script)
                    self.assertNotIn("55cd2e414fded1df", script)
                    self.assertNotIn("55cd2e414fded542", script)
                else:
                    self.assertIn('DISK_MODE="single_vd"', script)
                    self.assertIn('MIN_BYTES="750000000000"', script)
                    self.assertIn('MAX_BYTES="810000000000"', script)
                    self.assertNotIn("btrfs device add", script)
                    self.assertNotIn("sgdisk", script)
                    self.assertNotIn("55cd2e414fded1df", script)
                    self.assertNotIn("500a07511f92a076", script)

                for protected_wwid in ALL_PROTECTED_DATA_WWIDS:
                    self.assertNotIn(
                        protected_wwid,
                        script,
                        f"Protected data disk {protected_wwid} referenced in {name} combustion script",
                    )

    def test_role_task_files_and_router_playbook_parse_cleanly(self):
        import warnings
        from ansible.inventory.manager import InventoryManager
        from ansible.playbook import Playbook
        from ansible.plugins.loader import init_plugin_loader
        from ansible.vars.manager import VariableManager

        for task_file in ("main.yml", "validate.yml", "stage_media.yml", "render_profiles.yml"):
            parsed = yaml.safe_load((LEAP_MICRO_ROLE / "tasks" / task_file).read_text(encoding="utf-8"))
            self.assertIsInstance(parsed, list, f"{task_file} must parse as a list of Ansible tasks")
            self.assertGreater(len(parsed), 0)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            init_plugin_loader()
        self.loader.set_basedir(str(ROOT / "ansible"))
        inv = InventoryManager(loader=self.loader, sources=[str(ROUTER_INVENTORY), str(IDRAC_INVENTORY)])
        var_mgr = VariableManager(loader=self.loader, inventory=inv)
        pb = Playbook.load(str(ROOT / "ansible/router.yml"), variable_manager=var_mgr, loader=self.loader)
        self.assertEqual(len(pb.get_plays()), 1)


if __name__ == "__main__":
    unittest.main()
