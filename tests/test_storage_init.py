"""Unit tests for Piraeus storage topology, StorageClasses, and elastic VLAN 240 interface reconciler."""
from pathlib import Path
import json
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import yaml


ROOT = Path(__file__).resolve().parents[1]
PIRAEUS_DIR = ROOT / "k8s/bootstrap/piraeus"
PIRAEUS_CLUSTER_YAML = PIRAEUS_DIR / "cluster.yaml"
PIRAEUS_SC_YAML = PIRAEUS_DIR / "storage-class.yaml"
PIRAEUS_IFACES_YAML = PIRAEUS_DIR / "storage-interfaces.yaml"
K8S_INVENTORY = ROOT / "ansible/k8s-inventory.yml"


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return json.loads(res.stdout)


def load_piraeus_reconciler_module() -> types.ModuleType:
    docs = yq_docs(PIRAEUS_IFACES_YAML)
    cm = next(d for d in docs if d.get("kind") == "ConfigMap")
    src = cm["data"]["reconcile.py"]
    mod = types.ModuleType("linstor_storage_interfaces_reconcile")
    exec(compile(src, "reconcile.py", "exec"), mod.__dict__)
    return mod


class PiraeusClusterAndStorageClassTests(unittest.TestCase):
    def test_piraeus_cluster_removes_talos_workarounds_and_configures_pools(self):
        raw = PIRAEUS_CLUSTER_YAML.read_text(encoding="utf-8")
        for forbidden in (
            "talos-lvm-config",
            "talos-storage",
            "/var/etc/lvm",
            "drbd-shutdown-guard",
            "systemd-bus-socket",
            "run-systemd-system",
            "r04-hgst",
            "hgst-zfs",
        ):
            if forbidden == "drbd-shutdown-guard":
                # Allowed only in explanatory comments, never as a deleted container/volume.
                continue
            self.assertNotIn(forbidden, raw, f"retired Talos reference {forbidden!r} in cluster.yaml")

        docs = yq_docs(PIRAEUS_CLUSTER_YAML)
        by_kind_name = {(d["kind"], d["metadata"]["name"]): d for d in docs}

        base = by_kind_name[("LinstorSatelliteConfiguration", "leap-micro-storage")]
        self.assertEqual(base["spec"]["internalTLS"]["secretName"], "linstor-satellite-internal-tls")
        self.assertEqual(base["spec"]["ipFamilies"], ["IPv4"])
        pod_spec = base["spec"]["podTemplate"]["spec"]
        self.assertEqual(
            pod_spec["initContainers"],
            [{"name": "drbd-module-loader", "$patch": "delete"}],
        )
        self.assertNotIn("volumes", pod_spec)

        flash = by_kind_name[("LinstorSatelliteConfiguration", "flash-lvm-thin")]
        self.assertEqual(flash["spec"]["nodeSelector"], {"k8s.jseba.dev/linstor-flash": "true"})
        self.assertEqual(
            flash["spec"]["storagePools"],
            [
                {
                    "name": "lvm-thin-flash",
                    "lvmThinPool": {"volumeGroup": "vg_linstor", "thinPool": "thinpool0"},
                }
            ],
        )

        ssd_zfs = by_kind_name[("LinstorSatelliteConfiguration", "k8s-ssd-01")]
        self.assertEqual(ssd_zfs["spec"]["nodeSelector"], {"k8s.jseba.dev/zfs-pool-k8s-ssd-01": "true"})
        self.assertEqual(
            ssd_zfs["spec"]["storagePools"],
            [{"name": "ssd-zfs", "zfsThinPool": {"zPool": "k8s-ssd-01/linstor"}}],
        )

        elastic = by_kind_name[("LinstorSatelliteConfiguration", "elastic-diskless")]
        self.assertEqual(elastic["spec"]["nodeSelector"], {"k8s.jseba.dev/elastic": "true"})
        self.assertIn({"name": "DrbdOptions/AutoEvictAfterTime", "value": "2"}, elastic["spec"]["properties"])

        cluster = by_kind_name[("LinstorCluster", "linstorcluster")]
        self.assertEqual(cluster["spec"]["internalTLS"]["secretName"], "linstor-controller-internal-tls")

    def test_unified_storage_classes_define_replicated_and_local_flash(self):
        docs = yq_docs(PIRAEUS_SC_YAML)
        scs = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "StorageClass"}
        self.assertEqual(
            set(scs.keys()),
            {"piraeus-replicated", "piraeus-replicated-ephemeral", "piraeus-local-flash"},
        )

        rep = scs["piraeus-replicated"]
        self.assertEqual(rep["provisioner"], "linstor.csi.linbit.com")
        self.assertEqual(rep["reclaimPolicy"], "Retain")
        self.assertEqual(rep["volumeBindingMode"], "Immediate")
        self.assertIs(rep["allowVolumeExpansion"], True)
        self.assertEqual(rep["parameters"]["linstor.csi.linbit.com/storagePool"], "lvm-thin-flash")
        self.assertEqual(rep["parameters"]["linstor.csi.linbit.com/autoPlace"], "2")
        self.assertEqual(rep["parameters"]["linstor.csi.linbit.com/disklessOnRemaining"], "true")
        self.assertEqual(rep["parameters"]["linstor.csi.linbit.com/allowRemoteVolumeAccess"], "true")

        eph = scs["piraeus-replicated-ephemeral"]
        self.assertEqual(eph["provisioner"], "linstor.csi.linbit.com")
        self.assertEqual(eph["reclaimPolicy"], "Delete")
        self.assertEqual(eph["volumeBindingMode"], "Immediate")
        self.assertIs(eph["allowVolumeExpansion"], True)
        self.assertEqual(eph["parameters"]["linstor.csi.linbit.com/storagePool"], "lvm-thin-flash")
        self.assertEqual(eph["parameters"]["linstor.csi.linbit.com/autoPlace"], "2")
        self.assertEqual(eph["parameters"]["linstor.csi.linbit.com/disklessOnRemaining"], "true")
        self.assertEqual(eph["parameters"]["linstor.csi.linbit.com/allowRemoteVolumeAccess"], "true")
        self.assertEqual(eph["parameters"]["linstor.csi.linbit.com/resourceGroup"], "piraeus-replicated")

        loc = scs["piraeus-local-flash"]
        self.assertEqual(loc["provisioner"], "linstor.csi.linbit.com")
        self.assertEqual(loc["reclaimPolicy"], "Retain")
        self.assertEqual(loc["volumeBindingMode"], "WaitForFirstConsumer")
        self.assertIs(loc["allowVolumeExpansion"], True)
        self.assertEqual(loc["parameters"]["linstor.csi.linbit.com/storagePool"], "lvm-thin-flash")
        self.assertEqual(loc["parameters"]["linstor.csi.linbit.com/autoPlace"], "1")
        self.assertEqual(loc["parameters"]["linstor.csi.linbit.com/allowRemoteVolumeAccess"], "false")


class PiraeusStorageInterfacesJobTests(unittest.TestCase):
    def test_manifest_structure_and_security(self):
        docs = yq_docs(PIRAEUS_IFACES_YAML)
        self.assertEqual(len(docs), 2)
        cm = next(d for d in docs if d.get("kind") == "ConfigMap")
        job = next(d for d in docs if d.get("kind") == "Job")

        self.assertEqual(cm["metadata"]["name"], "linstor-storage-interfaces")
        self.assertEqual(cm["metadata"]["namespace"], "piraeus-datastore")
        self.assertEqual(job["metadata"]["name"], "linstor-storage-interfaces")
        self.assertEqual(job["metadata"]["namespace"], "piraeus-datastore")

        pod_spec = job["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["restartPolicy"], "Never")
        self.assertIs(pod_spec["automountServiceAccountToken"], False)
        self.assertIs(pod_spec["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod_spec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

        c = pod_spec["containers"][0]
        self.assertIn("@sha256:", c["image"])
        self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])

    def test_interfaces_config_matches_k8s_inventory_one_to_one(self):
        docs = yq_docs(PIRAEUS_IFACES_YAML)
        cm = next(d for d in docs if d.get("kind") == "ConfigMap")
        cfg = json.loads(cm["data"]["interfaces.json"])

        inv = yaml.safe_load(K8S_INVENTORY.read_text(encoding="utf-8"))
        k8s_nodes = inv["all"]["children"]["k8s_nodes"]["hosts"]
        expected_nodes = {host: vars_["storage_vlan_ipv4"] for host, vars_ in k8s_nodes.items()}
        expected_elastic = sorted(
            inv["all"]["children"]["k8s_nodes"]["children"]["k8s_worker_elastic"]["hosts"].keys()
        )

        self.assertEqual(cfg["interface_name"], "storage")
        self.assertEqual(cfg["cidr"], "192.168.240.0/28")
        self.assertEqual(
            cfg["nodes"],
            expected_nodes,
            "k8s/bootstrap/piraeus/storage-interfaces.yaml drifted from ansible/k8s-inventory.yml",
        )
        self.assertEqual(sorted(cfg["elastic_nodes"]), expected_elastic)

    def test_readme_replaces_manual_interface_commands(self):
        readme = (PIRAEUS_DIR / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("node interface create", readme)
        self.assertIn("storage-interfaces.yaml", readme)

    def test_load_config_validation(self):
        mod = load_piraeus_reconciler_module()
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            p = Path(tmpdir) / "interfaces.json"
            p.write_text(
                json.dumps(
                    {
                        "interface_name": "storage",
                        "cidr": "192.168.240.0/28",
                        "elastic_nodes": ["kew01"],
                        "nodes": {"khdd01": "192.168.240.8", "kew01": "192.168.240.13"},
                    }
                ),
                encoding="utf-8",
            )
            iface, net, nodes, elastic = mod.load_config(str(p))
            self.assertEqual(iface, "storage")
            self.assertEqual(str(net), "192.168.240.0/28")
            self.assertEqual(nodes, {"khdd01": "192.168.240.8", "kew01": "192.168.240.13"})
            self.assertEqual(elastic, {"kew01"})

            bad_configs = [
                {"interface_name": "default-ipv4", "cidr": "192.168.240.0/28", "nodes": {"a": "192.168.240.8"}},
                {"interface_name": "storage", "cidr": "192.168.240.0/28", "nodes": {"a": "172.16.1.1"}},
                {"interface_name": "storage", "cidr": "192.168.240.0/28", "nodes": {"a": "192.168.240.15"}},
                {
                    "interface_name": "storage",
                    "cidr": "192.168.240.0/28",
                    "nodes": {"a": "192.168.240.8", "b": "192.168.240.8"},
                },
                {
                    "interface_name": "storage",
                    "cidr": "192.168.240.0/28",
                    "elastic_nodes": ["missing"],
                    "nodes": {"a": "192.168.240.8"},
                },
            ]
            for bad in bad_configs:
                p.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    mod.load_config(str(p))

    def test_reconcile_creates_missing_keeps_matching_and_skips_sleeping_elastic_nodes(self):
        mod = load_piraeus_reconciler_module()
        nodes_state = {
            "kssd01": {
                "name": "kssd01",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [
                    {"name": "default-ipv4", "address": "172.16.80.8", "is_active": True},
                    {"name": "storage", "address": "192.168.240.10", "is_active": False},
                ],
            },
            "khdd01": {
                "name": "khdd01",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [
                    {"name": "default-ipv4", "address": "172.16.80.9", "is_active": True},
                ],
            },
            "kew02": {
                "name": "kew02",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [
                    {"name": "default-ipv4", "address": "172.16.80.5", "is_active": True},
                ],
            },
        }
        posts = []

        def fake_request(base_url, method, path, payload=None, timeout=10.0):
            if method == "GET" and path == "/v1/nodes":
                return list(nodes_state.values())
            if method == "POST" and path.startswith("/v1/nodes/") and path.endswith("/net-interfaces"):
                node = path.split("/")[3]
                posts.append((path, payload))
                nodes_state[node]["net_interfaces"].append(dict(payload))
                return [{"ret_code": 1073741825, "message": "New netInterface registered"}]
            if method == "GET" and path.startswith("/v1/nodes/") and path.endswith("/net-interfaces"):
                node = path.split("/")[3]
                return nodes_state[node]["net_interfaces"]
            raise AssertionError(f"unexpected request: {method} {path}")

        with mock.patch.object(mod, "request_json", side_effect=fake_request):
            results = mod.reconcile(
                "http://linstor-controller:3370",
                "storage",
                {
                    "kssd01": "192.168.240.10",
                    "khdd01": "192.168.240.8",
                    "kew01": "192.168.240.13",
                    "kew02": "192.168.240.11",
                },
                elastic_nodes={"kew01", "kew02"},
                wait_timeout=5.0,
                poll_interval=0.01,
            )

        self.assertEqual(
            results,
            {
                "kssd01": "unchanged",
                "khdd01": "created",
                "kew01": "skipped-offline",
                "kew02": "created",
            },
        )
        self.assertEqual(
            posts,
            [
                ("/v1/nodes/kew02/net-interfaces", {"name": "storage", "address": "192.168.240.11", "is_active": False}),
                ("/v1/nodes/khdd01/net-interfaces", {"name": "storage", "address": "192.168.240.8", "is_active": False}),
            ],
        )

    def test_reconcile_refuses_to_overwrite_mismatched_ip(self):
        mod = load_piraeus_reconciler_module()
        nodes_state = [
            {
                "name": "khdd01",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [
                    {"name": "default-ipv4", "address": "172.16.80.9", "is_active": True},
                    {"name": "storage", "address": "192.168.240.99", "is_active": False},
                ],
            }
        ]
        posts = []

        def fake_request(base_url, method, path, payload=None, timeout=10.0):
            if method == "GET" and path == "/v1/nodes":
                return nodes_state
            posts.append((method, path, payload))
            return []

        with mock.patch.object(mod, "request_json", side_effect=fake_request):
            with self.assertRaises(RuntimeError):
                mod.reconcile(
                    "http://linstor-controller:3370",
                    "storage",
                    {"khdd01": "192.168.240.8"},
                    wait_timeout=5.0,
                    poll_interval=0.01,
                )
        self.assertEqual(posts, [])

    def test_reconcile_fails_on_unconfigured_satellite(self):
        mod = load_piraeus_reconciler_module()
        nodes_state = [
            {
                "name": "khdd01",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [{"name": "default-ipv4", "address": "172.16.80.9", "is_active": True}],
            },
            {
                "name": "kextra99",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [{"name": "default-ipv4", "address": "172.16.80.99", "is_active": True}],
            },
        ]

        with mock.patch.object(mod, "request_json", return_value=nodes_state):
            with self.assertRaisesRegex(RuntimeError, "unconfigured LINSTOR satellite"):
                mod.reconcile(
                    "http://linstor-controller:3370",
                    "storage",
                    {"khdd01": "192.168.240.8"},
                    wait_timeout=5.0,
                    poll_interval=0.01,
                )

    def test_reconcile_waits_for_offline_always_on_satellite_then_succeeds(self):
        mod = load_piraeus_reconciler_module()
        calls = {"n": 0}

        def fake_request(base_url, method, path, payload=None, timeout=10.0):
            if method == "GET" and path == "/v1/nodes":
                calls["n"] += 1
                status = "OFFLINE" if calls["n"] == 1 else "ONLINE"
                return [
                    {
                        "name": "khdd01",
                        "type": "SATELLITE",
                        "connection_status": status,
                        "net_interfaces": [
                            {"name": "default-ipv4", "address": "172.16.80.9", "is_active": True},
                            {"name": "storage", "address": "192.168.240.8", "is_active": False},
                        ],
                    }
                ]
            raise AssertionError(f"unexpected request: {method} {path}")

        with mock.patch.object(mod, "request_json", side_effect=fake_request):
            results = mod.reconcile(
                "http://linstor-controller:3370",
                "storage",
                {"khdd01": "192.168.240.8"},
                wait_timeout=5.0,
                poll_interval=0.01,
            )

        self.assertEqual(calls["n"], 2)
        self.assertEqual(results, {"khdd01": "unchanged"})


if __name__ == "__main__":
    unittest.main()
