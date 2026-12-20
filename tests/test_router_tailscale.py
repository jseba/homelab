"""Offline validation of router_tailscale jail config, pf.conf NAT/state rules, and route/DNS hardening."""
import ipaddress
import os
from pathlib import Path
import re
import tempfile
import unittest

os.environ.setdefault("ANSIBLE_LOCAL_TEMP", str(Path(tempfile.gettempdir()) / "ansible-local"))

ROOT = Path(__file__).resolve().parents[1]
ROUTER_GROUP_VARS = ROOT / "ansible/group_vars/routers.yml"
ROUTER_HOST_VARS = ROOT / "ansible/host_vars/router.yml"
ROUTER_STAGING_VARS = ROOT / "ansible/staging.yml"
ROUTER_NETWORK_DEFAULTS = ROOT / "ansible/roles/router_network/defaults/main.yml"
ROUTER_NETWORK_TASKS = ROOT / "ansible/roles/router_network/tasks/main.yml"
PF_CONF_TEMPLATE = ROOT / "ansible/roles/router_network/templates/pf.conf.j2"
APPLY_NETWORK_TEMPLATE = ROOT / "ansible/roles/router_network/templates/apply-network.sh.j2"
BASTILLE_DEFAULTS = ROOT / "ansible/roles/bastille/defaults/main.yml"
BASTILLE_CONFIGURE = ROOT / "ansible/roles/bastille/tasks/configure.yml"
TAILSCALE_DEFAULTS = ROOT / "ansible/roles/router_tailscale/defaults/main.yml"
TAILSCALE_CONFIGURE = ROOT / "ansible/roles/router_tailscale/tasks/configure.yml"


def trust_recursive(value, trust_fn):
    if isinstance(value, str):
        return trust_fn(value)
    if isinstance(value, list):
        return [trust_recursive(item, trust_fn) for item in value]
    if isinstance(value, dict):
        return {key: trust_recursive(val, trust_fn) for key, val in value.items()}
    return value


def find_task(tasks, name):
    for task in tasks:
        if task.get("name") == name:
            return task
        for section in ("block", "rescue", "always"):
            if section in task:
                found = find_task(task[section], name)
                if found is not None:
                    return found
    return None


class RouterTailscaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ansible.parsing.dataloader import DataLoader
        from ansible.template import Templar, trust_as_template

        cls.loader = DataLoader()
        cls.Templar = Templar
        cls.trust_as_template = staticmethod(trust_as_template)

        cls.routers_group = cls.loader.load_from_file(str(ROUTER_GROUP_VARS))
        cls.router_host = cls.loader.load_from_file(str(ROUTER_HOST_VARS))
        cls.router_staging = cls.loader.load_from_file(str(ROUTER_STAGING_VARS))
        cls.network_defaults = cls.loader.load_from_file(str(ROUTER_NETWORK_DEFAULTS))
        cls.network_tasks = cls.loader.load_from_file(str(ROUTER_NETWORK_TASKS))
        cls.bastille_defaults = cls.loader.load_from_file(str(BASTILLE_DEFAULTS))
        cls.bastille_configure = cls.loader.load_from_file(str(BASTILLE_CONFIGURE))
        cls.tailscale_defaults = cls.loader.load_from_file(str(TAILSCALE_DEFAULTS))
        cls.tailscale_configure = cls.loader.load_from_file(str(TAILSCALE_CONFIGURE))

    def build_vars(self, staging=False, extra_vars=None):
        merged = {
            **self.network_defaults,
            **self.bastille_defaults,
            **self.tailscale_defaults,
            **self.routers_group,
            **self.router_host,
            "ansible_managed": "Ansible managed",
            "playbook_dir": str(ROOT / "ansible"),
        }
        if staging:
            merged.update(self.router_staging)
        if extra_vars:
            merged.update(extra_vars)
        return merged

    def make_templar(self, variables):
        trusted = trust_recursive(variables, self.trust_as_template)
        return self.Templar(loader=self.loader, variables=trusted), trusted

    def render_template(self, template_path, staging=False, extra_vars=None):
        variables = self.build_vars(staging=staging, extra_vars=extra_vars)
        templar, _ = self.make_templar(variables)
        tpl = Path(template_path).read_text(encoding="utf-8")
        return templar.template(self.trust_as_template(tpl))

    def test_pf_conf_production_tailscale_nat_ordering_and_rules(self):
        rendered = self.render_template(PF_CONF_TEMPLATE, staging=False)
        lines = [line.strip() for line in rendered.splitlines() if line.strip() and not line.strip().startswith("#")]

        # FreeBSD pf(5) old-fork syntax only (no OpenBSD match ... nat-to).
        self.assertNotIn("nat-to", rendered)
        self.assertIn("set state-policy if-bound", lines)

        # Tailscale macros resolve to production jail addresses and tailnet CIDRs.
        self.assertIn('tailscale_v4   = "172.16.0.68"', lines)
        self.assertIn('tailscale_v6   = "fd26:a8:6010::68"', lines)
        self.assertIn('tailscale_net4 = "100.64.0.0/10"', lines)
        self.assertIn('tailscale_net6 = "fd7a:115c:a1e0::/48"', lines)

        # Static-port UDP NAT must precede general $lan_net NAT (first-match in PF).
        static_v4 = "nat on $ext_if inet  proto udp from $tailscale_v4 to any -> ($ext_if:0) static-port"
        static_v6 = "nat on $ext_if inet6 proto udp from $tailscale_v6 to any -> ($ext_if:0) static-port"
        lan_nat_v4 = "nat on $ext_if inet  from $lan_net  to any -> ($ext_if:0)"
        lan_nat_v6 = "nat on $ext_if inet6 from $lan_net6 to any -> ($ext_if:0)"
        exit_nat_v4 = "nat on $ext_if inet  from $tailscale_net4 to any -> ($ext_if:0)"
        exit_nat_v6 = "nat on $ext_if inet6 from $tailscale_net6 to any -> ($ext_if:0)"
        snat_v4 = "nat on $lan_if inet  from $tailscale_net4 to $lan_net  -> $tailscale_v4"
        snat_v6 = "nat on $lan_if inet6 from $tailscale_net6 to $lan_net6 -> $tailscale_v6"

        for rule in (static_v4, static_v6, lan_nat_v4, lan_nat_v6, exit_nat_v4, exit_nat_v6, snat_v4, snat_v6):
            self.assertIn(rule, lines)

        self.assertLess(lines.index(static_v4), lines.index(lan_nat_v4))
        self.assertLess(lines.index(static_v6), lines.index(lan_nat_v6))

        # Gateway DNS redirects admit both LAN and tailnet CIDRs (v4 + v6).
        rdr_dns_v4 = "rdr pass on $lan_if inet  proto { udp, tcp } from { $lan_net, $tailscale_net4 } to ($lan_if) port 53 -> $dns_v4 port 53"
        rdr_dns_v6 = "rdr pass on $lan_if inet6 proto { udp, tcp } from { $lan_net6, $tailscale_net6 } to ($lan_if) port 53 -> $dns_v6 port 53"
        self.assertIn(rdr_dns_v4, lines)
        self.assertIn(rdr_dns_v6, lines)

        # FreeBSD pf.conf(5) strict section ordering: all nat/rdr precede all pass/block filter rules.
        last_translation_idx = max(i for i, l in enumerate(lines) if l.startswith(("nat ", "rdr ")))
        first_filter_idx = min(i for i, l in enumerate(lines) if l.startswith(("pass ", "block ")))
        self.assertLess(last_translation_idx, first_filter_idx)

        # Zero inbound WAN ports opened for Tailscale; WAN default block stays active.
        wan_inbound = [l for l in lines if l.startswith(("rdr on $ext_if", "pass in")) and "$ext_if" in l]
        self.assertTrue(wan_inbound)
        for rule in wan_inbound:
            self.assertNotIn("41641", rule)
            self.assertNotIn("tailscale", rule)
        self.assertIn("block in log on $ext_if all", lines)

        # Bridged tailnet <-> LAN stateless rules precede generic stateful $lan_if rules,
        # while leaving PF_OUT from $tailscale_net -> $lan_net stateful for optional host SNAT.
        stateless_rules = [
            "pass in  quick on $lan_if inet  from $tailscale_net4 to $lan_net        no state",
            "pass in  quick on $lan_if inet  from $lan_net        to $tailscale_net4 no state",
            "pass out quick on $lan_if inet  from $lan_net        to $tailscale_net4 no state",
            "pass in  quick on $lan_if inet6 from $tailscale_net6 to $lan_net6       no state",
            "pass in  quick on $lan_if inet6 from $lan_net6       to $tailscale_net6 no state",
            "pass out quick on $lan_if inet6 from $lan_net6       to $tailscale_net6 no state",
        ]
        pass_in_lan_idx = lines.index("pass in  on $lan_if all")
        pass_out_lan_idx = lines.index("pass out on $lan_if all")
        for rule in stateless_rules:
            self.assertIn(rule, lines)
            self.assertLess(lines.index(rule), pass_in_lan_idx)
            self.assertLess(lines.index(rule), pass_out_lan_idx)
        self.assertNotIn("pass out quick on $lan_if inet  from $tailscale_net4 to $lan_net", rendered)
        self.assertNotIn("pass out quick on $lan_if inet6 from $tailscale_net6 to $lan_net6", rendered)

    def test_pf_conf_optional_tailscale_nat_toggles(self):
        no_static = self.render_template(PF_CONF_TEMPLATE, extra_vars={"router_tailscale_static_port_nat": False})
        self.assertNotIn("static-port", no_static)
        self.assertIn("nat on $ext_if inet  from $tailscale_net4 to any -> ($ext_if:0)", no_static)

        no_snat = self.render_template(PF_CONF_TEMPLATE, extra_vars={"router_tailscale_snat_lan": False})
        self.assertIn("static-port", no_snat)
        self.assertNotIn("nat on $lan_if inet  from $tailscale_net4 to $lan_net  -> $tailscale_v4", no_snat)
        self.assertNotIn("nat on $lan_if inet6 from $tailscale_net6 to $lan_net6 -> $tailscale_v6", no_snat)

    def test_pf_conf_staging_uses_staging_addresses_without_production_leak(self):
        rendered = self.render_template(PF_CONF_TEMPLATE, staging=True)
        self.assertIn('tailscale_v4   = "192.168.0.68"', rendered)
        self.assertIn('tailscale_v6   = "fd26:a8:4000::68"', rendered)
        self.assertIn('lan_net        = "192.168.0.0/24"', rendered)
        self.assertNotIn("172.16.0.68", rendered)
        self.assertNotIn("fd26:a8:6010::68", rendered)

    def test_bastille_tailscale_jail_invariants_and_return_routes(self):
        jails = {jail["name"]: jail for jail in self.bastille_defaults["router_jails"]}
        self.assertIn("tailscale", jails)
        ts_jail = jails["tailscale"]

        templar, _ = self.make_templar(self.build_vars(staging=False))
        self.assertEqual(templar.template(self.trust_as_template(ts_jail["ipv4"])), "172.16.0.68")
        self.assertEqual(templar.template(self.trust_as_template(ts_jail["ipv6"])), "fd26:a8:6010::68")
        self.assertEqual(int(templar.template(self.trust_as_template(ts_jail["devfs_ruleset"]))), 1002)
        self.assertEqual(ts_jail["securelevel"], 2)
        self.assertTrue(ts_jail["forwarding"])

        # devfs ruleset 1002 exposes tun* ONLY (no bpf*, no pf device).
        devfs_task = find_task(
            self.bastille_configure,
            "Add scoped devfs rulesets (1001 bpf for dnsmasq, 1002 tun-only for tailscale)",
        )
        self.assertIsNotNone(devfs_task)
        devfs_block = templar.template(self.trust_as_template(devfs_task["ansible.builtin.blockinfile"]["block"]))
        tun_section = devfs_block.split("[freebsd_router_tun=1002]", 1)[1]
        self.assertIn("add path 'tun*' unhide", tun_section)
        self.assertNotIn("bpf", tun_section)
        self.assertNotIn("pf", tun_section)

        # Bridge pfil placement and host return routes in apply-network.sh and rc.conf.
        pfil_sysctls = {item["key"]: item["value"] for item in self.network_defaults["router_bridge_pfil_sysctls"]}
        self.assertEqual(
            pfil_sysctls,
            {
                "net.link.bridge.pfil_bridge": 1,
                "net.link.bridge.pfil_member": 0,
                "net.link.bridge.pfil_local_phys": 0,
                "net.link.bridge.pfil_onlyip": 0,
            },
        )
        apply_script = self.render_template(APPLY_NETWORK_TEMPLATE, staging=False)
        self.assertIn('ROUTE4="100.64.0.0/10|172.16.0.68"', apply_script)
        self.assertIn('ROUTE6="fd7a:115c:a1e0::/48|fd26:a8:6010::68"', apply_script)

    def test_tailscale_advertised_routes_narrowed_and_staging_suppressed(self):
        # Production mode: narrowed to actual LAN CIDRs (no 172.17.0.0/16 Docker overlap).
        prod_templar, prod_vars = self.make_templar(self.build_vars(staging=False))
        active_routes = prod_templar.template(prod_vars["router_services_active_tailscale_advertise_routes"])
        exit_node = prod_templar.template(prod_vars["router_services_active_tailscale_advertise_exit_node"])

        self.assertEqual(active_routes, "172.16.0.0/16,fd26:a8:6010::/56")
        self.assertTrue(exit_node)
        self.assertFalse(prod_vars["router_services_tailscale_accept_dns"])
        self.assertFalse(prod_vars["router_services_tailscale_accept_routes"])

        docker_bridge = ipaddress.ip_network("172.17.0.0/16")
        parsed = [ipaddress.ip_network(cidr, strict=True) for cidr in active_routes.split(",")]
        self.assertEqual(parsed, [ipaddress.ip_network("172.16.0.0/16"), ipaddress.ip_network("fd26:a8:6010::/56")])
        for net in parsed:
            if net.version == 4:
                self.assertFalse(net.overlaps(docker_bridge))

        # Staging mode: suppresses both advertised routes and exit-node advertisement.
        stage_templar, stage_vars = self.make_templar(self.build_vars(staging=True))
        self.assertEqual(stage_templar.template(stage_vars["router_services_active_tailscale_advertise_routes"]), "")
        self.assertFalse(stage_templar.template(stage_vars["router_services_active_tailscale_advertise_exit_node"]))

    def _eval_configure_prefs(self, staging=False, extra_vars=None, prefs_json=None):
        variables = self.build_vars(staging=staging, extra_vars=extra_vars)
        if prefs_json is not None:
            variables["router_services_ts_prefs_json"] = prefs_json

        norm_task = find_task(self.tailscale_configure, "Normalize active tailscale advertise-routes")
        csv_task = find_task(self.tailscale_configure, "Format active tailscale advertise-routes CSV")
        desired_task = find_task(
            self.tailscale_configure, "Compose desired advertise-routes (exit node implies 0/0 routes)"
        )
        drift_task = find_task(self.tailscale_configure, "Detect tailscale preference drift")
        set_task = find_task(self.tailscale_configure, "Reconcile tailscale node preferences")
        key_up_task = find_task(self.tailscale_configure, "Login tailscale node with staged auth key")
        int_up_task = find_task(self.tailscale_configure, "Authenticate tailscale interactively (bounded login URL)")

        for task in (norm_task, csv_task, desired_task, drift_task, set_task, key_up_task, int_up_task):
            self.assertIsNotNone(task)

        # Evaluate each set_fact stage sequentially, mirroring Ansible task execution.
        templar, _ = self.make_templar(variables)
        variables["router_services_ts_active_routes_list"] = templar.template(
            self.trust_as_template(norm_task["ansible.builtin.set_fact"]["router_services_ts_active_routes_list"])
        )
        templar, _ = self.make_templar(variables)
        variables["router_services_ts_active_routes_csv"] = templar.template(
            self.trust_as_template(csv_task["ansible.builtin.set_fact"]["router_services_ts_active_routes_csv"])
        )
        templar, _ = self.make_templar(variables)
        variables["router_services_ts_desired_advertise_routes"] = templar.template(
            self.trust_as_template(
                desired_task["ansible.builtin.set_fact"]["router_services_ts_desired_advertise_routes"]
            )
        )

        drift = None
        if prefs_json is not None:
            templar, _ = self.make_templar(variables)
            drift = templar.template(
                self.trust_as_template(drift_task["ansible.builtin.set_fact"]["router_services_ts_prefs_drift"])
            )

        templar, _ = self.make_templar(variables)
        # Reconcile block task vs inner command task share the name; locate inner command task explicitly.
        reconcile_cmd = [
            t
            for t in set_task["block"]
            if t.get("name") == "Reconcile tailscale node preferences" and "ansible.builtin.command" in t
        ][0]
        set_argv = templar.template(trust_recursive(reconcile_cmd["ansible.builtin.command"]["argv"], self.trust_as_template))
        key_up_argv = templar.template(trust_recursive(key_up_task["ansible.builtin.command"]["argv"], self.trust_as_template))
        int_up_argv = templar.template(trust_recursive(int_up_task["ansible.builtin.command"]["argv"], self.trust_as_template))

        return {
            "routes_list": variables["router_services_ts_active_routes_list"],
            "routes_csv": variables["router_services_ts_active_routes_csv"],
            "desired_routes": variables["router_services_ts_desired_advertise_routes"],
            "drift": drift,
            "set_argv": set_argv,
            "key_up_argv": key_up_argv,
            "int_up_argv": int_up_argv,
        }

    def test_router_tailscale_configure_expressions_handle_multi_cidr_and_accept_dns_idempotently(self):
        # No hardcoded --accept-dns=true remains anywhere in configure.yml.
        raw_configure = TAILSCALE_CONFIGURE.read_text(encoding="utf-8")
        self.assertNotIn("--accept-dns=true", raw_configure)
        self.assertNotIn("CorpDNS != true", raw_configure)

        # Auth key staging keeps 0600 permissions, no_log protection, and always cleanup.
        stage_task = find_task(self.tailscale_configure, "Stage tailscale auth key as 0600 file in jail")
        cleanup_task = find_task(self.tailscale_configure, "Remove staged tailscale auth key")
        self.assertEqual(stage_task["ansible.builtin.copy"]["mode"], "0600")
        self.assertTrue(stage_task["no_log"])
        self.assertEqual(cleanup_task["ansible.builtin.file"]["state"], "absent")

        # 1. Production converged state (routes in unsorted order from tailscaled): drift == False.
        converged = self._eval_configure_prefs(
            staging=False,
            prefs_json={
                "Hostname": "Router",
                "RouteAll": False,
                "CorpDNS": False,
                "AdvertiseRoutes": ["fd26:a8:6010::/56", "::/0", "172.16.0.0/16", "0.0.0.0/0"],
            },
        )
        self.assertEqual(converged["routes_list"], ["172.16.0.0/16", "fd26:a8:6010::/56"])
        self.assertEqual(converged["routes_csv"], "172.16.0.0/16,fd26:a8:6010::/56")
        self.assertEqual(converged["desired_routes"], ["0.0.0.0/0", "172.16.0.0/16", "::/0", "fd26:a8:6010::/56"])
        self.assertFalse(converged["drift"])
        for argv in (converged["set_argv"], converged["key_up_argv"], converged["int_up_argv"]):
            self.assertIn("--accept-dns=false", argv)
            self.assertIn("--accept-routes=false", argv)
            self.assertIn("--advertise-exit-node=true", argv)
            self.assertIn("--advertise-routes=172.16.0.0/16,fd26:a8:6010::/56", argv)

        # 2. Drift detected when CorpDNS is still true (legacy --accept-dns=true).
        dns_drift = self._eval_configure_prefs(
            staging=False,
            prefs_json={
                "Hostname": "router",
                "RouteAll": False,
                "CorpDNS": True,
                "AdvertiseRoutes": ["0.0.0.0/0", "172.16.0.0/16", "::/0", "fd26:a8:6010::/56"],
            },
        )
        self.assertTrue(dns_drift["drift"])

        # 3. Drift detected when legacy 172.16.0.0/12 route is still advertised.
        route_drift = self._eval_configure_prefs(
            staging=False,
            prefs_json={
                "Hostname": "router",
                "RouteAll": False,
                "CorpDNS": False,
                "AdvertiseRoutes": ["0.0.0.0/0", "172.16.0.0/12", "::/0"],
            },
        )
        self.assertTrue(route_drift["drift"])

        # 4. Staging mode withdraws all routes and exit node cleanly.
        staging_res = self._eval_configure_prefs(
            staging=True,
            prefs_json={
                "Hostname": "router-staging",
                "RouteAll": False,
                "CorpDNS": False,
                "AdvertiseRoutes": [],
            },
        )
        self.assertEqual(staging_res["routes_list"], [])
        self.assertEqual(staging_res["routes_csv"], "")
        self.assertEqual(staging_res["desired_routes"], [])
        self.assertFalse(staging_res["drift"])
        for argv in (staging_res["set_argv"], staging_res["key_up_argv"], staging_res["int_up_argv"]):
            self.assertIn("--accept-dns=false", argv)
            self.assertIn("--advertise-exit-node=false", argv)
            self.assertIn("--advertise-routes=", argv)

        # 5. YAML list input and explicit accept_dns override are both handled cleanly.
        list_res = self._eval_configure_prefs(
            staging=False,
            extra_vars={
                "router_services_tailscale_advertise_routes": ["172.16.0.0/16", "172.17.250.0/29", "fd26:a8:6010::/56"],
                "router_services_tailscale_accept_dns": True,
            },
            prefs_json={
                "Hostname": "router",
                "RouteAll": False,
                "CorpDNS": True,
                "AdvertiseRoutes": ["0.0.0.0/0", "172.16.0.0/16", "172.17.250.0/29", "::/0", "fd26:a8:6010::/56"],
            },
        )
        self.assertEqual(list_res["routes_csv"], "172.16.0.0/16,172.17.250.0/29,fd26:a8:6010::/56")
        self.assertFalse(list_res["drift"])
        self.assertIn("--accept-dns=true", list_res["set_argv"])


if __name__ == "__main__":
    unittest.main()
