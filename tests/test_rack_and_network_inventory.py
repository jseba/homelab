"""Offline validation of U9-U18 rack elevations, thermal interleaving, BMC scoping, and switch/router network inventory."""
import copy
import ipaddress
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest

import yaml

os.environ.setdefault("ANSIBLE_LOCAL_TEMP", str(Path(tempfile.gettempdir()) / "ansible-local"))

ROOT = Path(__file__).resolve().parents[1]
IDRAC_INVENTORY = ROOT / "ansible/idrac-inventory.yml"
SWITCH_INVENTORY = ROOT / "ansible/switch-inventory.yml"
ROUTER_HOST_VARS = ROOT / "ansible/host_vars/router.yml"

sys.path.insert(0, str(ROOT / "ansible/collections"))
from ansible_collections.kosmos.idrac.plugins.module_utils import policy as idrac_policy

EXPECTED_RACK_TOPOLOGY = {
    "idrac-4G0ZJ93": {
        "rack_u": 9,
        "rack_height_u": 2,
        "model": "R740XD",
        "role_group": "k8s_storage_hdd",
        "hostname": "khdd01",
        "mgmt_ipv4": "172.16.80.9",
        "storage_ipv4": "192.168.240.8",
        "arista_port": "Ethernet26",
    },
    "idrac-2F4CVD3": {
        "rack_u": 11,
        "rack_height_u": 1,
        "model": "R640",
        "role_group": "k8s_worker_elastic",
        "hostname": "kew01",
        "mgmt_ipv4": "172.16.80.4",
        "storage_ipv4": "192.168.240.13",
        "arista_port": "Ethernet22",
    },
    "idrac-7BM0G73": {
        "rack_u": 12,
        "rack_height_u": 1,
        "model": "R640",
        "role_group": "k8s_cp",
        "hostname": "kcp01",
        "mgmt_ipv4": "172.16.80.1",
        "storage_ipv4": "192.168.240.9",
        "arista_port": "Ethernet27",
    },
    "idrac-B6JKZC3": {
        "rack_u": 13,
        "rack_height_u": 1,
        "model": "R640",
        "role_group": "k8s_worker_elastic",
        "hostname": "kew02",
        "mgmt_ipv4": "172.16.80.5",
        "storage_ipv4": "192.168.240.11",
        "arista_port": "Ethernet25",
    },
    "idrac-C0VTH63": {
        "rack_u": 14,
        "rack_height_u": 1,
        "model": "R640",
        "role_group": "k8s_cp",
        "hostname": "kcp02",
        "mgmt_ipv4": "172.16.80.2",
        "storage_ipv4": "192.168.240.12",
        "arista_port": "Ethernet23",
    },
    "idrac-8WFD9T2": {
        "rack_u": 15,
        "rack_height_u": 1,
        "model": "R640",
        "role_group": "k8s_worker_elastic",
        "hostname": "kew03",
        "mgmt_ipv4": "172.16.80.6",
        "storage_ipv4": "192.168.240.14",
        "arista_port": "Ethernet24",
    },
    "idrac-1VNN543": {
        "rack_u": 16,
        "rack_height_u": 1,
        "model": "R640",
        "role_group": "k8s_cp",
        "hostname": "kcp03",
        "mgmt_ipv4": "172.16.80.3",
        "storage_ipv4": "192.168.240.7",
        "arista_port": "Ethernet28",
    },
    "idrac-8ZP4N83": {
        "rack_u": 17,
        "rack_height_u": 2,
        "model": "R740XD",
        "role_group": "k8s_storage_ssd",
        "hostname": "kssd01",
        "mgmt_ipv4": "172.16.80.8",
        "storage_ipv4": "192.168.240.10",
        "arista_port": "Ethernet21",
    },
}

MODEL_HEIGHTS = {"R640": 1, "R740XD": 2}
EXPECTED_U_SPAN = set(range(9, 19))  # U9 through U18 inclusive
MAC_RE = re.compile(r"^[0-9a-f][02468ace](:[0-9a-f]{2}){5}\Z")


def validate_rack_elevation_and_thermal_spacing(hosts, cp_hostnames):
    """Enforce unique non-overlapping U9-U18 coverage and non-adjacent k8s_cp spacing."""
    occupied = {}
    cp_units = {}
    for host, attrs in hosts.items():
        rack_u = attrs.get("rack_u")
        height = attrs.get("rack_height_u")
        model = attrs.get("idrac_model")
        if type(rack_u) is not int or type(height) is not int or height < 1:
            raise ValueError(f"{host}: rack_u and rack_height_u must be positive integers")
        if model not in MODEL_HEIGHTS or MODEL_HEIGHTS[model] != height:
            raise ValueError(f"{host}: model {model!r} does not match rack_height_u={height}")
        units = set(range(rack_u, rack_u + height))
        out_of_bounds = units - EXPECTED_U_SPAN
        if out_of_bounds:
            raise ValueError(f"{host}: rack units {sorted(out_of_bounds)} fall outside U9-U18")
        for unit in units:
            if unit in occupied:
                raise ValueError(f"rack unit U{unit} overlaps between {occupied[unit]} and {host}")
            occupied[unit] = host
        if host in cp_hostnames:
            cp_units[host] = units

    missing = EXPECTED_U_SPAN - set(occupied)
    if missing:
        raise ValueError(f"U9-U18 elevation has uncovered rack units: {sorted(missing)}")

    cp_list = sorted(cp_units.items(), key=lambda item: min(item[1]))
    if len(cp_list) != len(cp_hostnames):
        raise ValueError("k8s_cp contains hosts missing from idracs.hosts")
    for idx in range(len(cp_list)):
        for jdx in range(idx + 1, len(cp_list)):
            left_host, left_u = cp_list[idx]
            right_host, right_u = cp_list[jdx]
            min_gap = min(abs(a - b) for a in left_u for b in right_u)
            if min_gap < 2:
                raise ValueError(
                    f"Adjacent k8s_cp hosts {left_host} ({sorted(left_u)}) and "
                    f"{right_host} ({sorted(right_u)}) violate thermal interleaving"
                )
    return occupied


def resolve_group_hosts(children, group_name):
    """Recursively expand an Ansible YAML inventory child group into leaf hostnames."""
    group = children[group_name]
    members = set((group.get("hosts") or {}).keys())
    for child_name in (group.get("children") or {}).keys():
        members |= resolve_group_hosts(children, child_name)
    return members


class RackAndNetworkInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.idrac_doc = yaml.safe_load(IDRAC_INVENTORY.read_text(encoding="utf-8"))
        cls.switch_doc = yaml.safe_load(SWITCH_INVENTORY.read_text(encoding="utf-8"))
        cls.router_doc = yaml.safe_load(ROUTER_HOST_VARS.read_text(encoding="utf-8"))
        cls.idracs = cls.idrac_doc["all"]["children"]["idracs"]
        cls.hosts = cls.idracs["hosts"]
        cls.children = cls.idracs["children"]

    def test_u9_to_u18_rack_elevation_is_complete_non_overlapping_and_thermally_interleaved(self):
        cp_hosts = resolve_group_hosts(self.children, "k8s_cp")
        occupied = validate_rack_elevation_and_thermal_spacing(self.hosts, cp_hosts)
        self.assertEqual(set(occupied.keys()), EXPECTED_U_SPAN)
        self.assertEqual(set(self.hosts.keys()), set(EXPECTED_RACK_TOPOLOGY.keys()))

        # U11 directly above U9-10 (always-on HDD R740xd) and U13/U15 between CPs must be elastic workers.
        elastic_hosts = resolve_group_hosts(self.children, "k8s_worker_elastic")
        for unit in (11, 13, 15):
            self.assertIn(occupied[unit], elastic_hosts, f"U{unit} should be an elastic worker air-gap")
        for unit in (12, 14, 16):
            self.assertIn(occupied[unit], cp_hosts, f"U{unit} should be a converged control plane")

    def test_rack_validator_rejects_overlaps_gaps_out_of_bounds_and_adjacent_control_planes(self):
        cp_hosts = resolve_group_hosts(self.children, "k8s_cp")

        # Overlap at U12
        overlapped = copy.deepcopy(self.hosts)
        overlapped["idrac-2F4CVD3"]["rack_u"] = 12
        with self.assertRaisesRegex(ValueError, "overlaps|uncovered"):
            validate_rack_elevation_and_thermal_spacing(overlapped, cp_hosts)

        # Out-of-bounds U19
        out_of_bounds = copy.deepcopy(self.hosts)
        out_of_bounds["idrac-8ZP4N83"]["rack_u"] = 18
        with self.assertRaisesRegex(ValueError, "outside U9-U18"):
            validate_rack_elevation_and_thermal_spacing(out_of_bounds, cp_hosts)

        # Wrong height for 2U R740XD leaving U10 uncovered
        wrong_height = copy.deepcopy(self.hosts)
        wrong_height["idrac-4G0ZJ93"]["rack_height_u"] = 1
        with self.assertRaisesRegex(ValueError, "does not match rack_height_u"):
            validate_rack_elevation_and_thermal_spacing(wrong_height, cp_hosts)

        # Adjacent k8s_cp nodes (swap U13 elastic worker and U14 control plane)
        stacked_cps = copy.deepcopy(self.hosts)
        stacked_cps["idrac-B6JKZC3"]["rack_u"] = 14
        stacked_cps["idrac-C0VTH63"]["rack_u"] = 13
        with self.assertRaisesRegex(ValueError, "Adjacent k8s_cp"):
            validate_rack_elevation_and_thermal_spacing(stacked_cps, cp_hosts)

    def test_role_groups_partition_hosts_and_bind_exact_storage_profiles(self):
        role_groups = ("k8s_cp", "k8s_worker_elastic", "k8s_storage_ssd", "k8s_storage_hdd")
        resolved = {name: resolve_group_hosts(self.children, name) for name in role_groups}
        self.assertEqual(
            set(self.children.keys()),
            {
                "k8s_cp",
                "k8s_worker_elastic",
                "k8s_storage_ssd",
                "k8s_storage_hdd",
                "idrac_r640",
                "idrac_boot_settings",
                "idrac_talos_enrollment",
            },
        )

        # Disjoint union of the four role groups must equal all 8 hosts.
        seen = set()
        for name, members in resolved.items():
            self.assertTrue(members, f"{name} must not be empty")
            self.assertTrue(seen.isdisjoint(members), f"{name} overlaps another role group")
            seen |= members
        self.assertEqual(seen, set(self.hosts.keys()))

        for host, expected in EXPECTED_RACK_TOPOLOGY.items():
            attrs = self.hosts[host]
            self.assertEqual(attrs["rack_u"], expected["rack_u"])
            self.assertEqual(attrs["rack_height_u"], expected["rack_height_u"])
            self.assertEqual(attrs["idrac_model"], expected["model"])
            self.assertEqual(attrs["k8s_hostname"], expected["hostname"])
            self.assertEqual(attrs["k8s_mgmt_ipv4"], expected["mgmt_ipv4"])
            self.assertEqual(attrs["k8s_storage_vlan_ipv4"], expected["storage_ipv4"])
            self.assertEqual(attrs["k8s_arista_port"], expected["arista_port"])
            self.assertIn(host, resolved[expected["role_group"]])

        # Derived groups preserve existing playbook contracts.
        self.assertEqual(
            resolve_group_hosts(self.children, "idrac_r640"),
            resolved["k8s_cp"] | resolved["k8s_worker_elastic"],
        )
        self.assertEqual(resolve_group_hosts(self.children, "idrac_boot_settings"), set(self.hosts.keys()))
        self.assertEqual(resolve_group_hosts(self.children, "idrac_talos_enrollment"), set(self.hosts.keys()))

        # Storage profiles are bound strictly to their R640 role groups and never to R740XDs.
        self.assertEqual(self.children["k8s_cp"]["vars"]["idrac_storage_profile"], "converged_3ssd")
        self.assertEqual(self.children["k8s_worker_elastic"]["vars"]["idrac_storage_profile"], "elastic_1ssd")
        for non_r640_group in ("k8s_storage_ssd", "k8s_storage_hdd", "idrac_boot_settings", "idrac_talos_enrollment"):
            self.assertNotIn("idrac_storage_profile", self.children[non_r640_group].get("vars") or {})
        for host, attrs in self.hosts.items():
            self.assertNotIn("idrac_storage_profile", attrs, f"{host} must inherit profile from role group")

    def test_power_only_autoscaler_bmc_account_is_scoped_strictly_to_elastic_workers(self):
        elastic_vars = self.children["k8s_worker_elastic"].get("vars") or {}
        self.assertIn("idrac_users", elastic_vars)
        users = elastic_vars["idrac_users"]
        self.assertEqual(
            users,
            {
                "autoscaler": {
                    "state": "present",
                    "privilege": "Operator",
                    "enabled": True,
                }
            },
        )

        # Validate real inventory hostvars + autoscaler idrac_users against kosmos.idrac.policy.preflight.
        all_hostnames = list(self.hosts.keys())
        synthetic_hostvars = {
            name: {**self.idracs["vars"], **attrs}
            for name, attrs in self.hosts.items()
        }
        synthetic_creds = {
            name: {
                "admin_password": "synthetic-admin-password",
                "root_recovery_password": "synthetic-root-password",
                "user_passwords": {"autoscaler": "synthetic-operator-password"},
            }
            for name in all_hostnames
        }
        for elastic_host in resolve_group_hosts(self.children, "k8s_worker_elastic"):
            self.assertTrue(
                idrac_policy.preflight(
                    all_hostnames,
                    synthetic_hostvars,
                    synthetic_creds,
                    elastic_host,
                    users,
                    [],
                    False,
                    False,
                )
            )

        # Never declare idrac_users at top-level idracs, non-elastic groups, or per-host records.
        self.assertNotIn("idrac_users", self.idracs.get("vars") or {})
        for group_name, group_body in self.children.items():
            if group_name == "k8s_worker_elastic":
                continue
            self.assertNotIn(
                "idrac_users",
                group_body.get("vars") or {},
                f"idrac_users must never be declared on {group_name}",
            )
        for host, attrs in self.hosts.items():
            self.assertNotIn("idrac_users", attrs, f"idrac_users must not be set directly on {host}")

        # Also verify via Ansible's InventoryManager when running under the Ansible Python interpreter.
        try:
            from ansible.inventory.manager import InventoryManager
            from ansible.parsing.dataloader import DataLoader
        except ModuleNotFoundError:
            InventoryManager = None

        if InventoryManager is not None:
            inv = InventoryManager(loader=DataLoader(), sources=[str(IDRAC_INVENTORY)])
            elastic_hosts = resolve_group_hosts(self.children, "k8s_worker_elastic")
            cp_hosts = resolve_group_hosts(self.children, "k8s_cp")
            for host_name in self.hosts:
                host_obj = inv.get_host(host_name)
                merged = {}
                for grp in host_obj.get_groups():
                    merged.update(grp.get_vars())
                merged.update(host_obj.get_vars())
                if host_name in elastic_hosts:
                    self.assertEqual(merged.get("idrac_users"), users)
                    self.assertEqual(merged.get("idrac_storage_profile"), "elastic_1ssd")
                elif host_name in cp_hosts:
                    self.assertNotIn("idrac_users", merged)
                    self.assertEqual(merged.get("idrac_storage_profile"), "converged_3ssd")
                else:
                    self.assertNotIn("idrac_users", merged)
                    self.assertNotIn("idrac_storage_profile", merged)

    def test_router_dhcp_and_dns_stage_all_k8s_hosts_and_kube_vip_without_collisions(self):
        static_maps = self.router_doc["router_services_dhcp_static_maps"]
        dns_hosts = self.router_doc["router_services_dns_static_hosts"]
        pool_start = int(ipaddress.IPv4Address(self.router_doc["router_services_dhcp_v4_pool_start"]))
        pool_end = int(ipaddress.IPv4Address(self.router_doc["router_services_dhcp_v4_pool_end"]))
        lb_reserved = {ipaddress.IPv4Address(f"172.16.80.{octet}") for octet in range(17, 25)}

        seen_macs = set()
        seen_names = set()
        seen_ips = set()
        by_hostname = {}
        for entry in static_maps:
            mac = entry["mac"].lower()
            hostname = entry["hostname"]
            ip_obj = ipaddress.IPv4Address(entry["ipaddr"])
            desc = entry["description"]
            self.assertRegex(mac, MAC_RE)
            self.assertNotIn("\n", desc)
            self.assertNotIn(mac, seen_macs, f"Duplicate DHCP static MAC {mac}")
            self.assertNotIn(hostname, seen_names, f"Duplicate DHCP static hostname {hostname}")
            self.assertNotIn(ip_obj, seen_ips, f"Duplicate DHCP static IP {ip_obj}")
            seen_macs.add(mac)
            seen_names.add(hostname)
            seen_ips.add(ip_obj)
            by_hostname[hostname] = entry

        # Verify all 8 iDRAC BMC reservations and all 8 bare-metal host NIC reservations match idrac-inventory.yml.
        for idrac_name, attrs in self.hosts.items():
            bmc_entry = by_hostname.get(idrac_name)
            self.assertIsNotNone(bmc_entry, f"Missing BMC DHCP reservation for {idrac_name}")
            self.assertEqual(bmc_entry["mac"].lower(), attrs["idrac_mac"].lower())
            self.assertEqual(bmc_entry["ipaddr"], attrs["ansible_host"])

            k8s_name = attrs["k8s_hostname"]
            host_entry = by_hostname.get(k8s_name)
            self.assertIsNotNone(host_entry, f"Missing host NIC DHCP reservation for {k8s_name}")
            self.assertEqual(host_entry["mac"].lower(), attrs["idrac_boot_mac"].lower())
            self.assertEqual(host_entry["ipaddr"], attrs["k8s_mgmt_ipv4"])

            host_ip = ipaddress.IPv4Address(host_entry["ipaddr"])
            self.assertFalse(
                pool_start <= int(host_ip) <= pool_end,
                f"{k8s_name} ({host_ip}) must not sit inside the dynamic DHCPv4 pool",
            )
            self.assertNotIn(host_ip, lb_reserved, f"{k8s_name} ({host_ip}) collides with LB pool .17-.24")

        # Verify :6443 kube-vip static DNS A record (k8s.int.jseba.dev -> 172.16.80.16).
        self.assertIn("int.jseba.dev", self.router_doc["router_services_local_zones"])
        kube_vip_records = [
            rec for rec in dns_hosts
            if rec.get("hostname") == "k8s" and rec.get("domain") == "int.jseba.dev"
        ]
        self.assertEqual(
            kube_vip_records,
            [
                {
                    "hostname": "k8s",
                    "domain": "int.jseba.dev",
                    "rr": "A",
                    "server": "172.16.80.16",
                    "production_only": True,
                }
            ],
        )
        vip_ip = ipaddress.IPv4Address(kube_vip_records[0]["server"])
        self.assertNotIn(vip_ip, seen_ips, "kube-vip endpoint IP collides with a DHCP static reservation")
        self.assertNotIn(vip_ip, lb_reserved, "kube-vip endpoint IP collides with workload LB pool .17-.24")
        self.assertFalse(pool_start <= int(vip_ip) <= pool_end)

    def test_switch_vlan_240_includes_all_eight_cluster_ports_and_unique_storage_subnet_ips(self):
        arista_7050s = self.switch_doc["all"]["children"]["arista_switches"]["hosts"]["arista-7050s"]
        vlan = arista_7050s["switch_storage_vlan"]
        self.assertEqual(vlan["id"], 240)
        self.assertEqual(vlan["name"], "DRBD_STORAGE")

        ports = vlan["ports"]
        self.assertEqual(len(ports), 8)
        self.assertEqual(len(ports), len(set(ports)), "Duplicate switch ports in VLAN 240")
        expected_ports = {attrs["k8s_arista_port"] for attrs in self.hosts.values()}
        self.assertEqual(set(ports), expected_ports)
        self.assertIn("Ethernet28", ports, "U16 (idrac-1VNN543 / kcp03) port Ethernet28 must be in VLAN 240")

        storage_net = ipaddress.IPv4Network("192.168.240.0/28")
        usable_hosts = set(storage_net.hosts())
        storage_ips = [ipaddress.IPv4Address(attrs["k8s_storage_vlan_ipv4"]) for attrs in self.hosts.values()]
        self.assertEqual(len(storage_ips), len(set(storage_ips)), "Duplicate VLAN 240 storage IPs")
        for ip_obj in storage_ips:
            self.assertIn(ip_obj, usable_hosts, f"{ip_obj} is outside usable 192.168.240.0/28 host addresses")

    def test_dnsmasq_and_switch_vlan_templates_render_cleanly_in_prod_and_staging(self):
        try:
            from ansible.parsing.dataloader import DataLoader
            from ansible.template import Templar, trust_as_template
        except ModuleNotFoundError:
            self.skipTest("ansible-core Templar not installed in active interpreter")

        loader = DataLoader()
        # 1. Render switch_vlans storage-vlan.j2
        arista_7050s = self.switch_doc["all"]["children"]["arista_switches"]["hosts"]["arista-7050s"]
        vlan = arista_7050s["switch_storage_vlan"]
        switch_tpl = (ROOT / "ansible/roles/switch_vlans/templates/storage-vlan.j2").read_text(encoding="utf-8")
        switch_templar = Templar(
            loader=loader,
            variables={
                "switch_storage_vlan": vlan,
                "switch_vlans_group": f"KOSMOS_VLAN_{vlan['id']}",
                "switch_vlans_allowed": f"1,{vlan['id']}",
            },
        )
        rendered_switch = switch_templar.template(trust_as_template(switch_tpl))
        self.assertIn("vlan 240\n   name DRBD_STORAGE\n   trunk group KOSMOS_VLAN_240", rendered_switch)
        for port_num in range(21, 29):
            self.assertIn(
                f"interface Ethernet{port_num}\n"
                "   switchport mode trunk\n"
                "   switchport trunk allowed vlan 1,240\n"
                "   switchport trunk group KOSMOS_VLAN_240",
                rendered_switch,
            )

        # 2. Render router_dnsmasq dnsmasq.conf.j2 in both production and staging modes
        routers_group = loader.load_from_file(str(ROOT / "ansible/group_vars/routers.yml"))
        dnsmasq_defaults = loader.load_from_file(str(ROOT / "ansible/roles/router_dnsmasq/defaults/main.yml"))
        router_host_vars = loader.load_from_file(str(ROUTER_HOST_VARS))
        staging_overrides = loader.load_from_file(str(ROOT / "ansible/staging.yml"))
        dnsmasq_tpl = (ROOT / "ansible/roles/router_dnsmasq/templates/dnsmasq.conf.j2").read_text(encoding="utf-8")

        def trust_recursive(value):
            if isinstance(value, str):
                return trust_as_template(value)
            if isinstance(value, list):
                return [trust_recursive(item) for item in value]
            if isinstance(value, dict):
                return {key: trust_recursive(val) for key, val in value.items()}
            return value

        enrollment_hosts = sorted(resolve_group_hosts(self.children, "idrac_talos_enrollment"))
        base_vars = trust_recursive({
            **dnsmasq_defaults,
            **routers_group,
            **router_host_vars,
            "playbook_dir": str(ROOT / "ansible"),
            "groups": {"idrac_talos_enrollment": enrollment_hosts},
            "hostvars": self.hosts,
        })

        prod_rendered = Templar(loader=loader, variables=base_vars).template(trust_as_template(dnsmasq_tpl))
        self.assertIn("host-record=k8s.int.jseba.dev,172.16.80.16", prod_rendered)
        for attrs in self.hosts.values():
            name = attrs["k8s_hostname"]
            ip = attrs["k8s_mgmt_ipv4"]
            mac = attrs["idrac_boot_mac"]
            self.assertIn(f"host-record={name}.int.jseba.dev,{ip}", prod_rendered)
            self.assertIn(f"dhcp-host={mac},{name},{ip}", prod_rendered)
            self.assertIn(f"dhcp-mac=set:talos-enroll,{mac}", prod_rendered)

        stage_vars = trust_recursive({**base_vars, **staging_overrides})
        stage_rendered = Templar(loader=loader, variables=stage_vars).template(trust_as_template(dnsmasq_tpl))
        self.assertNotIn("172.16.80.16", stage_rendered)
        for attrs in self.hosts.values():
            name = attrs["k8s_hostname"]
            ip = attrs["k8s_mgmt_ipv4"]
            mac = attrs["idrac_boot_mac"]
            self.assertNotIn(ip, stage_rendered)
            self.assertIn(f"dhcp-host={mac},{name}\n", stage_rendered)

    def test_idrac_storage_playbook_and_task_files_compile_cleanly(self):
        try:
            from ansible.inventory.manager import InventoryManager
            from ansible.parsing.dataloader import DataLoader
            from ansible.playbook import Playbook
            from ansible.plugins.loader import init_plugin_loader
            from ansible.vars.manager import VariableManager
        except ModuleNotFoundError:
            self.skipTest("ansible-core Playbook loader not installed in active interpreter")

        init_plugin_loader()
        loader = DataLoader()
        loader.set_basedir(str(ROOT / "ansible"))
        inv = InventoryManager(loader=loader, sources=[str(IDRAC_INVENTORY)])
        var_mgr = VariableManager(loader=loader, inventory=inv)
        pb = Playbook.load(str(ROOT / "ansible/idrac-storage.yml"), variable_manager=var_mgr, loader=loader)
        plays = pb.get_plays()
        self.assertEqual(len(plays), 1)
        self.assertIn(plays[0].hosts, ("idrac_r640", ["idrac_r640"]))
        for task_file in (
            "storage.yml",
            "storage_discover.yml",
            "storage_plan.yml",
            "storage_apply.yml",
            "storage_apply_step.yml",
        ):
            parsed = yaml.safe_load((ROOT / "ansible/roles/idrac/tasks" / task_file).read_text(encoding="utf-8"))
            self.assertIsInstance(parsed, list, f"{task_file} must parse as a list of Ansible tasks")
            self.assertGreater(len(parsed), 0)


if __name__ == "__main__":
    unittest.main()
