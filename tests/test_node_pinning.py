"""Verify Talos hostname pins, capability label patches, and label-based manifests."""
from pathlib import Path
import json
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "omni/patches"

TALOS_HOSTNAME_RE = re.compile(r"\btalos-[a-z0-9]{3}-[a-z0-9]{3}\b")

MACHINE_PATCHES = {
    "talos-rkz-x08": PATCHES / "talos-rkz-x08-config.yaml",
    "talos-87f-5l9": PATCHES / "talos-87f-5l9-config.yaml",
    "talos-ckb-axc": PATCHES / "talos-ckb-axc-config.yaml",
    "talos-h5q-d7w": PATCHES / "talos-h5q-d7w-config.yaml",
    "talos-nr3-a2u": PATCHES / "talos-nr3-a2u-config.yaml",
    "talos-x9q-80x": PATCHES / "talos-x9q-80x-config.yaml",
    "talos-yl7-iyo": PATCHES / "talos-yl7-iyo-config.yaml",
    "talos-ng8-g89": PATCHES / "talos-ng8-g89-config.yaml",
}

CAPABILITY_TARGETED_FILES = [
    ROOT / "omni/piraeus/cluster.yaml",
    ROOT / "omni/piraeus/storage-path.yaml",
    ROOT / "omni/local-path/storage.yaml",
    ROOT / "omni/logging/values.yaml",
    ROOT / "omni/workload-endpoints/announce.yaml",
    ROOT / "omni/monitoring/values.yaml",
    ROOT / "omni/monitoring/storage/storage-rules.yaml",
    ROOT / "omni/hdd-storage/scrub.yaml",
    ROOT / "omni/hdd-storage/reconcile.sh",
    ROOT / "omni/ssd-storage/reconcile.sh",
]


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


class NodePinningAndCapabilityTests(unittest.TestCase):
    def test_every_node_has_deterministic_hostname_pin(self):
        for expected_hostname, patch_path in MACHINE_PATCHES.items():
            docs = yq_docs(patch_path)
            host_docs = [d for d in docs if d.get("kind") == "HostnameConfig"]
            self.assertEqual(
                len(host_docs),
                1,
                f"{patch_path.name} must define exactly one HostnameConfig",
            )
            self.assertEqual(host_docs[0].get("hostname"), expected_hostname)
            self.assertEqual(host_docs[0].get("auto"), "off")

    def test_capability_targeted_manifests_do_not_hardcode_hostnames(self):
        for path in CAPABILITY_TARGETED_FILES:
            text = path.read_text()
            matches = TALOS_HOSTNAME_RE.findall(text)
            self.assertEqual(
                matches,
                [],
                f"{path.relative_to(ROOT)} still references hardcoded hostnames: {matches}",
            )

    def test_local_path_uses_default_map_and_capability_topology(self):
        docs = yq_docs(ROOT / "omni/local-path/storage.yaml")
        cm = next(d for d in docs if d.get("kind") == "ConfigMap")
        cfg = json.loads(cm["data"]["config.json"])
        self.assertEqual(
            cfg["nodePathMap"],
            [{"node": "DEFAULT_PATH_FOR_NON_LISTED_NODES", "paths": ["/var/mnt/local-path"]}],
        )
        sc = next(d for d in docs if d.get("kind") == "StorageClass")
        self.assertEqual(
            sc["allowedTopologies"],
            [
                {
                    "matchLabelExpressions": [
                        {"key": "k8s.jseba.dev/local-path-ssd", "values": ["true"]}
                    ]
                }
            ],
        )

    def test_shell_scripts_parse_cleanly(self):
        for script in (
            ROOT / "omni/hdd-storage/reconcile.sh",
            ROOT / "omni/ssd-storage/reconcile.sh",
            ROOT / "omni/scripts/cluster.sh",
        ):
            cmd = ["bash", "-n", str(script)] if script.name == "cluster.sh" else ["sh", "-n", str(script)]
            res = subprocess.run(
                cmd,
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_cluster_template_patches_and_labels_match_talos_configs(self):
        cluster_docs = yq_docs(ROOT / "omni/cluster.yaml")
        machines = [d for d in cluster_docs if d.get("kind") == "Machine"]
        workers = [d for d in cluster_docs if d.get("kind") == "Workers"]
        self.assertEqual(len(machines), len(MACHINE_PATCHES))

        # Every Workers set has exactly one consolidated <worker-name>-config.yaml
        # patch, and every Machine has exactly one consolidated <hostname>-config.yaml
        # patch (no inline patches or scattered fragments).
        expected_worker_patches = {
            "workers": "omni/patches/workers-config.yaml",
            "ssd-storage": "omni/patches/ssd-storage-config.yaml",
            "hdd-storage": "omni/patches/hdd-storage-config.yaml",
        }
        for w in workers:
            wname = w.get("name", "workers")
            wpatches = w.get("patches") or []
            self.assertEqual(
                wpatches,
                [{"file": expected_worker_patches[wname]}],
                f"Workers '{wname}' must reference only its consolidated config patch",
            )

        referenced_config_patches = set()
        for m in machines:
            mpatches = m.get("patches") or []
            self.assertEqual(
                len(mpatches),
                1,
                f"Machine {m.get('name')} must reference exactly one consolidated config patch",
            )
            fpath = mpatches[0].get("file")
            self.assertIsNotNone(fpath, f"Machine {m.get('name')} must use a file patch, not inline")
            self.assertTrue((ROOT / fpath).is_file(), f"missing patch file: {fpath}")
            self.assertTrue(fpath.endswith("-config.yaml"), f"unexpected machine patch name: {fpath}")
            referenced_config_patches.add(ROOT / fpath)

        for doc in cluster_docs:
            for patch in doc.get("patches") or []:
                fpath = patch.get("file")
                if fpath:
                    self.assertTrue((ROOT / fpath).is_file(), f"missing patch file: {fpath}")

        self.assertEqual(referenced_config_patches, set(MACHINE_PATCHES.values()))

        # Both R740xd boot-RAID storage machines must explicitly pin their
        # install.diskSelector to the MD RAID1 boot mirror so Omni never
        # auto-selects a ZFS data drive or single mirror member on reprovision.
        expected_boot_selector = "'/dev/disk/by-id/md-name-talos:boot' in disk.symlinks"
        for storage_patch in (
            "omni/patches/talos-yl7-iyo-config.yaml",
            "omni/patches/talos-ng8-g89-config.yaml",
        ):
            machine_doc = next(
                m
                for m in machines
                if any(p.get("file") == storage_patch for p in (m.get("patches") or []))
            )
            self.assertEqual(
                (machine_doc.get("install") or {}).get("diskSelector"),
                expected_boot_selector,
                f"missing boot-RAID install.diskSelector on machine using {storage_patch}",
            )

        # Every worker Machine (and NOT the control plane) must be on VLAN 240
        # with a unique /28 storage address.
        cp_uuids = set(
            next(d for d in cluster_docs if d.get("kind") == "ControlPlane")["machines"]
        )
        vlan_ips = set()
        for m in machines:
            labels = {k: str(v) for k, v in (m.get("labels") or {}).items()}
            pdocs = yq_docs(ROOT / m["patches"][0]["file"])
            vlan_docs = [d for d in pdocs if d.get("kind") == "VLANConfig"]
            if m["name"] in cp_uuids:
                self.assertNotIn("k8s.jseba.dev/storage-vlan-240", labels)
                self.assertEqual(vlan_docs, [])
            else:
                self.assertEqual(labels.get("k8s.jseba.dev/storage-vlan-240"), "true")
                self.assertEqual(len(vlan_docs), 1)
                self.assertEqual(vlan_docs[0].get("vlanID"), 240)
                ip = vlan_docs[0]["addresses"][0]["address"]
                self.assertNotIn(ip, vlan_ips, f"duplicate VLAN 240 IP: {ip}")
                vlan_ips.add(ip)

        # Omni labels on Workers and Machine documents must stay in sync with
        # the Talos KubeNodeConfig labels in their attached patches.
        for group in workers + machines:
            omni_labels = {k: str(v) for k, v in (group.get("labels") or {}).items()}
            talos_labels = {}
            for patch in group.get("patches") or []:
                fpath = patch.get("file")
                if not fpath:
                    continue
                for pdoc in yq_docs(ROOT / fpath):
                    if pdoc.get("kind") == "KubeNodeConfig":
                        for k, v in (pdoc.get("labels") or {}).items():
                            talos_labels[k] = str(v)
            self.assertEqual(
                omni_labels,
                talos_labels,
                f"Omni labels diverge from KubeNodeConfig labels on {group.get('kind')} {group.get('name', '<default>')}",
            )

    @unittest.skipUnless(shutil.which("omnictl"), "omnictl not installed")
    def test_cluster_template_validates_with_omnictl(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stage = Path(tmpdir)
            shutil.copytree(PATCHES, stage / "omni/patches")
            shutil.copy2(ROOT / "omni/cluster.yaml", stage / "cluster.yaml")
            res = subprocess.run(
                ["omnictl", "cluster", "template", "validate", "-f", str(stage / "cluster.yaml")],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_authentik_trusted_proxy_cidrs_and_ingress_policy_boundary(self):
        values = yq_docs(ROOT / "omni/authentik/values.yaml")[0]
        env_map = {e["name"]: e.get("value") for e in values["global"]["env"]}
        self.assertEqual(
            env_map["AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS"],
            "127.0.0.1/32,::1/128,10.244.0.0/16",
        )

        bootstrap_docs = yq_docs(ROOT / "omni/authentik/bootstrap-access.yaml")
        netpol = next(d for d in bootstrap_docs if d.get("kind") == "NetworkPolicy")
        self.assertEqual(netpol["spec"]["ingress"], [])

        route_docs = yq_docs(ROOT / "omni/authentik/edge/application-route.yaml")
        cnp = next(d for d in route_docs if d.get("kind") == "CiliumNetworkPolicy")
        self.assertEqual(len(cnp["spec"]["ingress"]), 1)
        self.assertEqual(cnp["spec"]["ingress"][0]["fromEntities"], ["ingress"])

    @unittest.skipUnless(shutil.which("talosctl"), "talosctl not installed")
    def test_talos_patches_merge_and_validate_per_node_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            subprocess.run(
                ["talosctl", "gen", "config", "kosmos-test", "https://127.0.0.1:6443", "-o", str(tmp), "--force"],
                capture_output=True,
                text=True,
                check=True,
                timeout=15,
            )

            profiles = [
                (
                    "talos-rkz-x08",
                    tmp / "controlplane.yaml",
                    [
                        PATCHES / "hypervisor-users.yaml",
                        PATCHES / "cilium/disable-flannel.yaml",
                        PATCHES / "cilium/disable-kube-proxy.yaml",
                        PATCHES / "talos-rkz-x08-config.yaml",
                    ],
                    {},
                ),
                (
                    "talos-87f-5l9",
                    tmp / "worker.yaml",
                    [
                        PATCHES / "hypervisor-users.yaml",
                        PATCHES / "workers-config.yaml",
                        PATCHES / "talos-87f-5l9-config.yaml",
                    ],
                    {
                        "k8s.jseba.dev/worker-pool": "r640",
                        "k8s.jseba.dev/local-path-ssd": "true",
                        "k8s.jseba.dev/storage-vlan-240": "true",
                        "k8s.jseba.dev/piraeus": "diskless",
                        "k8s.jseba.dev/prometheus": "true",
                    },
                ),
                (
                    "talos-h5q-d7w",
                    tmp / "worker.yaml",
                    [
                        PATCHES / "hypervisor-users.yaml",
                        PATCHES / "workers-config.yaml",
                        PATCHES / "talos-h5q-d7w-config.yaml",
                    ],
                    {
                        "k8s.jseba.dev/worker-pool": "r640",
                        "k8s.jseba.dev/local-path-ssd": "true",
                        "k8s.jseba.dev/storage-vlan-240": "true",
                        "k8s.jseba.dev/piraeus": "diskless",
                        "k8s.jseba.dev/l2-announcer": "true",
                    },
                ),
                (
                    "talos-yl7-iyo",
                    tmp / "worker.yaml",
                    [
                        PATCHES / "hypervisor-users.yaml",
                        PATCHES / "ssd-storage-config.yaml",
                        PATCHES / "talos-yl7-iyo-config.yaml",
                    ],
                    {
                        "k8s.jseba.dev/worker-pool": "ssd-storage",
                        "k8s.jseba.dev/local-path-ssd": "true",
                        "k8s.jseba.dev/zfs": "true",
                        "k8s.jseba.dev/storage-vlan-240": "true",
                        "k8s.jseba.dev/piraeus": "diskful",
                        "k8s.jseba.dev/zfs-pool-r04-hgst": "true",
                    },
                ),
                (
                    "talos-ng8-g89",
                    tmp / "worker.yaml",
                    [
                        PATCHES / "hypervisor-users.yaml",
                        PATCHES / "hdd-storage-config.yaml",
                        PATCHES / "talos-ng8-g89-config.yaml",
                    ],
                    {
                        "k8s.jseba.dev/worker-pool": "hdd-storage",
                        "k8s.jseba.dev/zfs": "true",
                        "k8s.jseba.dev/storage-vlan-240": "true",
                        "k8s.jseba.dev/piraeus": "diskless",
                        "k8s.jseba.dev/zfs-pool-kosmos-hdd": "true",
                    },
                ),
            ]

            for hostname, base_cfg, patch_files, expected_labels in profiles:
                out_cfg = tmp / f"{hostname}.yaml"
                cmd = ["talosctl", "machineconfig", "patch", str(base_cfg)]
                for p in patch_files:
                    cmd.extend(["--patch", f"@{p}"])
                cmd.extend(["-o", str(out_cfg)])
                subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15)

                subprocess.run(
                    ["talosctl", "validate", "-m", "metal", "-c", str(out_cfg)],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=15,
                )

                docs = yq_docs(out_cfg)
                host_doc = next(d for d in docs if d.get("kind") == "HostnameConfig")
                self.assertEqual(host_doc.get("hostname"), hostname)
                self.assertEqual(host_doc.get("auto"), "off")

                if expected_labels:
                    kube_doc = next(d for d in docs if d.get("kind") == "KubeNodeConfig")
                    self.assertEqual(kube_doc.get("labels"), expected_labels)

                if hostname == "talos-yl7-iyo":
                    zfs_mod = next(
                        d for d in docs if d.get("kind") == "KernelModuleConfig" and d.get("name") == "zfs"
                    )
                    self.assertEqual(zfs_mod.get("parameters"), ["zfs_arc_max=34359738368"])
                    kubelet_doc = next(d for d in docs if d.get("kind") == "KubeletConfig")
                    self.assertEqual(kubelet_doc["config"]["systemReserved"]["memory"], "36Gi")
                    raid_doc = next(d for d in docs if d.get("kind") == "RAIDArrayConfig")
                    self.assertEqual(raid_doc.get("name"), "boot")
                elif hostname == "talos-ng8-g89":
                    raid_doc = next(d for d in docs if d.get("kind") == "RAIDArrayConfig")
                    self.assertEqual(raid_doc.get("name"), "boot")
                    vlan_doc = next(d for d in docs if d.get("kind") == "VLANConfig")
                    self.assertEqual(vlan_doc.get("name"), "eno1np0.240")
                    self.assertEqual(vlan_doc.get("vlanID"), 240)
                    self.assertEqual(vlan_doc["addresses"][0]["address"], "192.168.240.8/28")
                    dhcp_doc = next(d for d in docs if d.get("kind") == "DHCPv4Config")
                    self.assertEqual(dhcp_doc.get("name"), "eno1np0")
