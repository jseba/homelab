"""Unit tests for idempotent local-path SSD init DaemonSet and Piraeus interface reconciler."""
from pathlib import Path
import json
import os
import stat
import subprocess
import tempfile
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
LOCAL_PATH_YAML = ROOT / "omni/local-path/storage.yaml"
PIRAEUS_IFACES_YAML = ROOT / "omni/piraeus/storage-interfaces.yaml"
PATCHES_DIR = ROOT / "omni/patches"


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


class LocalPathInitDaemonSetTests(unittest.TestCase):
    def _get_daemonset(self) -> dict:
        docs = yq_docs(LOCAL_PATH_YAML)
        ds_list = [
            d
            for d in docs
            if d.get("kind") == "DaemonSet" and d.get("metadata", {}).get("name") == "local-path-ssd-init"
        ]
        self.assertEqual(len(ds_list), 1, "expected DaemonSet/local-path-ssd-init in storage.yaml")
        return ds_list[0]

    def _run_init_script(
        self,
        *,
        mountinfo: str,
        ssd_dev: str = "100",
        parent_dev: str = "200",
        ssd_meta: str = "0:0:755",
        marker_owner: str = "0:0",
        preexisting_marker: str | None = None,
        preexisting_symlink: bool = False,
    ) -> tuple[subprocess.CompletedProcess, Path]:
        ds = self._get_daemonset()
        raw_script = ds["spec"]["template"]["spec"]["initContainers"][0]["args"][0]

        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        ssd_dir = root / "ssd"
        parent_dir = root / "parent"
        bin_dir = root / "bin"
        ssd_dir.mkdir()
        parent_dir.mkdir()
        bin_dir.mkdir()
        mountinfo_file = root / "mountinfo"
        mountinfo_file.write_text(mountinfo, encoding="utf-8")

        marker_path = ssd_dir / ".kosmos-local-path-ssd"
        if preexisting_symlink:
            target = root / "evil"
            target.write_text("kosmos-local-path-ssd-v1\n", encoding="utf-8")
            marker_path.symlink_to(target)
        elif preexisting_marker is not None:
            marker_path.write_text(preexisting_marker, encoding="utf-8")
            marker_path.chmod(0o444)

        # Stub Linux GNU/busybox stat, df, ln -T, and mktemp so the container script
        # runs identically on macOS hosts without requiring root.
        (bin_dir / "stat").write_text(
            f"""#!/bin/sh
set -eu
fmt=$2
path=$3
case "$fmt:$path" in
  "%d:{ssd_dir}") echo "{ssd_dev}" ;;
  "%d:{parent_dir}") echo "{parent_dev}" ;;
  "%u:%g:%a:{ssd_dir}") echo "{ssd_meta}" ;;
  "%u:%g:%a:{marker_path}")
    mode=$(/usr/bin/stat -f '%Lp' "$path")
    echo "{marker_owner}:$mode"
    ;;
  *) echo "unexpected stat call: $*" >&2; exit 2 ;;
esac
""",
            encoding="utf-8",
        )
        (bin_dir / "df").write_text(
            "#!/bin/sh\necho 'Filesystem 1B-blocks Used Available Use% Mounted on'\n",
            encoding="utf-8",
        )
        (bin_dir / "ln").write_text(
            """#!/bin/sh
set -eu
if [ "${1:-}" = "-T" ]; then
  shift
fi
exec /bin/ln "$@"
""",
            encoding="utf-8",
        )
        for tool in ("stat", "df", "ln"):
            (bin_dir / tool).chmod(0o755)

        script = (
            raw_script.replace("/proc/self/mountinfo", str(mountinfo_file))
            .replace("/ssd/.kosmos-local-path-ssd", str(marker_path))
            .replace("stat -c '%d' /ssd", f"stat -c '%d' {ssd_dir}")
            .replace("stat -c '%d' /parent", f"stat -c '%d' {parent_dir}")
            .replace("stat -c '%u:%g:%a' /ssd", f"stat -c '%u:%g:%a' {ssd_dir}")
            .replace("df -B1 /ssd", f"df -B1 {ssd_dir}")
        )
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        env["NODE_NAME"] = "talos-test-001"
        res = subprocess.run(
            ["/bin/sh", "-ec", script],
            capture_output=True,
            text=True,
            env=env,
            timeout=5,
        )
        return res, marker_path

    def test_mark_ssd_script_removed_and_unreferenced(self):
        self.assertFalse((ROOT / "omni/local-path/mark-ssd.sh").exists())
        for doc in (ROOT / "omni/README.md", ROOT / "omni/secrets/openbao-backup.sh"):
            self.assertNotIn("mark-ssd.sh", doc.read_text(encoding="utf-8"))

    def test_daemonset_spec_security_and_targeting(self):
        ds = self._get_daemonset()
        self.assertEqual(ds["metadata"]["namespace"], "local-path-storage")
        pod_spec = ds["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["nodeSelector"], {"k8s.jseba.dev/local-path-ssd": "true"})
        self.assertIs(pod_spec["automountServiceAccountToken"], False)
        self.assertEqual(pod_spec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

        volumes = {v["name"]: v["hostPath"] for v in pod_spec["volumes"]}
        self.assertEqual(volumes["ssd"], {"path": "/var/mnt/local-path", "type": "Directory"})
        self.assertEqual(volumes["parent"], {"path": "/var/mnt", "type": "Directory"})

        init_c = pod_spec["initContainers"][0]
        self.assertIn("@sha256:", init_c["image"])
        self.assertIs(init_c["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertIs(init_c["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(init_c["securityContext"]["capabilities"]["drop"], ["ALL"])
        init_mounts = {m["name"]: m for m in init_c["volumeMounts"]}
        self.assertFalse(init_mounts["ssd"].get("readOnly", False))
        self.assertTrue(init_mounts["parent"].get("readOnly", False))

        verify_c = pod_spec["containers"][0]
        self.assertIn("@sha256:", verify_c["image"])
        self.assertIs(verify_c["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertIs(verify_c["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(verify_c["securityContext"]["capabilities"]["drop"], ["ALL"])
        verify_mounts = {m["name"]: m for m in verify_c["volumeMounts"]}
        self.assertTrue(verify_mounts["ssd"].get("readOnly", False))
        self.assertTrue(verify_mounts["parent"].get("readOnly", False))

        for label, script in (
            ("init-marker", init_c["args"][0]),
            ("readinessProbe", verify_c["readinessProbe"]["exec"]["command"][2]),
        ):
            res = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True, timeout=5)
            self.assertEqual(res.returncode, 0, f"{label} syntax error: {res.stderr}")

    def test_init_script_creates_marker_and_is_idempotent(self):
        valid_mountinfo = (
            "101 25 8:5 / /ssd rw,relatime - xfs /dev/sda5 rw,attr2,inode64\n"
            "102 25 8:4 / /parent ro,relatime - xfs /dev/sda4 rw\n"
        )
        res, marker = self._run_init_script(mountinfo=valid_mountinfo)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("source=/dev/sda5", res.stdout)
        self.assertIn("status=created", res.stdout)
        self.assertEqual(marker.read_text(encoding="utf-8"), "kosmos-local-path-ssd-v1\n")
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o444)

        # Second run with pre-existing valid marker must succeed unchanged.
        res2, _ = self._run_init_script(
            mountinfo=valid_mountinfo,
            preexisting_marker="kosmos-local-path-ssd-v1\n",
        )
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertIn("status=unchanged", res2.stdout)

    def test_init_script_accepts_md_raid_device_on_r740xd(self):
        md_mountinfo = "201 25 259:5 / /ssd rw,relatime - xfs /dev/md127p5 rw,attr2,inode64\n"
        res, marker = self._run_init_script(mountinfo=md_mountinfo)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("source=/dev/md127p5", res.stdout)
        self.assertTrue(marker.is_file())

    def test_init_script_rejects_invalid_mounts_and_markers(self):
        cases = [
            (
                "non-xfs",
                {"mountinfo": "101 25 8:5 / /ssd rw - ext4 /dev/sda5 rw\n"},
                "unexpected /ssd mount",
            ),
            (
                "non-root-bind-mount",
                {"mountinfo": "101 25 8:5 /sub /ssd rw - xfs /dev/sda5 rw\n"},
                "unexpected /ssd mount",
            ),
            (
                "non-block-source",
                {"mountinfo": "101 25 0:40 / /ssd rw - xfs tmpfs rw\n"},
                "unexpected /ssd mount",
            ),
            (
                "same-device-as-parent",
                {
                    "mountinfo": "101 25 8:5 / /ssd rw - xfs /dev/sda5 rw\n",
                    "ssd_dev": "100",
                    "parent_dev": "100",
                },
                "same device",
            ),
            (
                "unsafe-permissions",
                {
                    "mountinfo": "101 25 8:5 / /ssd rw - xfs /dev/sda5 rw\n",
                    "ssd_meta": "0:0:777",
                },
                "unsafe /ssd ownership or permissions",
            ),
            (
                "corrupted-marker",
                {
                    "mountinfo": "101 25 8:5 / /ssd rw - xfs /dev/sda5 rw\n",
                    "preexisting_marker": "wrong-marker\n",
                },
                "existing marker is invalid",
            ),
            (
                "symlink-marker",
                {
                    "mountinfo": "101 25 8:5 / /ssd rw - xfs /dev/sda5 rw\n",
                    "preexisting_symlink": True,
                },
                "existing marker is invalid",
            ),
        ]
        for label, kwargs, expected_err in cases:
            with self.subTest(case=label):
                res, _ = self._run_init_script(**kwargs)
                self.assertNotEqual(res.returncode, 0, f"{label} unexpectedly succeeded")
                self.assertIn(expected_err, res.stderr)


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

    def test_interfaces_config_matches_talos_vlan_240_patches(self):
        docs = yq_docs(PIRAEUS_IFACES_YAML)
        cm = next(d for d in docs if d.get("kind") == "ConfigMap")
        cfg = json.loads(cm["data"]["interfaces.json"])

        expected_from_patches: dict[str, str] = {}
        for patch_path in sorted(PATCHES_DIR.glob("talos-*-config.yaml")):
            pdocs = yq_docs(patch_path)
            host_doc = next(d for d in pdocs if d.get("kind") == "HostnameConfig")
            kube_docs = [d for d in pdocs if d.get("kind") == "KubeNodeConfig"]
            labels = kube_docs[0].get("labels") or {} if kube_docs else {}
            vlan_docs = [d for d in pdocs if d.get("kind") == "VLANConfig" and d.get("vlanID") == 240]
            if str(labels.get("k8s.jseba.dev/storage-vlan-240", "")) == "true":
                self.assertEqual(len(vlan_docs), 1, f"{patch_path.name} missing VLAN 240 config")
                ip_only = vlan_docs[0]["addresses"][0]["address"].split("/", 1)[0]
                expected_from_patches[host_doc["hostname"]] = ip_only

        self.assertEqual(cfg["interface_name"], "storage")
        self.assertEqual(cfg["cidr"], "192.168.240.0/28")
        self.assertEqual(
            cfg["nodes"],
            expected_from_patches,
            "omni/piraeus/storage-interfaces.yaml drifted from omni/patches/talos-*-config.yaml",
        )

    def test_readme_replaces_manual_interface_commands(self):
        readme = (ROOT / "omni/piraeus/README.md").read_text(encoding="utf-8")
        self.assertNotIn("node interface create", readme)
        self.assertIn("storage-interfaces.yaml", readme)

    def test_load_config_validation(self):
        mod = load_piraeus_reconciler_module()
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            p = Path(tmpdir) / "interfaces.json"
            # Valid
            p.write_text(
                json.dumps(
                    {
                        "interface_name": "storage",
                        "cidr": "192.168.240.0/28",
                        "nodes": {"talos-ng8-g89": "192.168.240.8"},
                    }
                ),
                encoding="utf-8",
            )
            iface, net, nodes = mod.load_config(str(p))
            self.assertEqual(iface, "storage")
            self.assertEqual(str(net), "192.168.240.0/28")
            self.assertEqual(nodes, {"talos-ng8-g89": "192.168.240.8"})

            # Reject default-ipv4, out-of-range, broadcast, duplicates
            bad_configs = [
                {"interface_name": "default-ipv4", "cidr": "192.168.240.0/28", "nodes": {"a": "192.168.240.8"}},
                {"interface_name": "storage", "cidr": "192.168.240.0/28", "nodes": {"a": "172.16.1.1"}},
                {"interface_name": "storage", "cidr": "192.168.240.0/28", "nodes": {"a": "192.168.240.15"}},
                {
                    "interface_name": "storage",
                    "cidr": "192.168.240.0/28",
                    "nodes": {"a": "192.168.240.8", "b": "192.168.240.8"},
                },
            ]
            for bad in bad_configs:
                p.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    mod.load_config(str(p))

    def test_reconcile_creates_missing_and_keeps_matching(self):
        mod = load_piraeus_reconciler_module()
        nodes_state = {
            "talos-yl7-iyo": {
                "name": "talos-yl7-iyo",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [
                    {"name": "default-ipv4", "address": "172.16.9.10", "is_active": True},
                    {"name": "storage", "address": "192.168.240.10", "is_active": False},
                ],
            },
            "talos-ng8-g89": {
                "name": "talos-ng8-g89",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [
                    {"name": "default-ipv4", "address": "172.16.1.236", "is_active": True},
                ],
            },
        }
        posts = []

        def fake_request(base_url, method, path, payload=None, timeout=10.0):
            if method == "GET" and path == "/v1/nodes":
                return list(nodes_state.values())
            if method == "POST" and path == "/v1/nodes/talos-ng8-g89/net-interfaces":
                posts.append((path, payload))
                nodes_state["talos-ng8-g89"]["net_interfaces"].append(dict(payload))
                return [{"ret_code": 1073741825, "message": "New netInterface registered"}]
            if method == "GET" and path == "/v1/nodes/talos-ng8-g89/net-interfaces":
                return nodes_state["talos-ng8-g89"]["net_interfaces"]
            raise AssertionError(f"unexpected request: {method} {path}")

        with mock.patch.object(mod, "request_json", side_effect=fake_request):
            results = mod.reconcile(
                "http://linstor-controller:3370",
                "storage",
                {"talos-yl7-iyo": "192.168.240.10", "talos-ng8-g89": "192.168.240.8"},
                wait_timeout=5.0,
                poll_interval=0.01,
            )

        self.assertEqual(results, {"talos-yl7-iyo": "unchanged", "talos-ng8-g89": "created"})
        self.assertEqual(
            posts,
            [
                (
                    "/v1/nodes/talos-ng8-g89/net-interfaces",
                    {"name": "storage", "address": "192.168.240.8", "is_active": False},
                )
            ],
        )

    def test_reconcile_refuses_to_overwrite_mismatched_ip(self):
        mod = load_piraeus_reconciler_module()
        nodes_state = [
            {
                "name": "talos-ng8-g89",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [
                    {"name": "default-ipv4", "address": "172.16.1.236", "is_active": True},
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
                    {"talos-ng8-g89": "192.168.240.8"},
                    wait_timeout=5.0,
                    poll_interval=0.01,
                )
        self.assertEqual(posts, [])

    def test_reconcile_fails_on_unconfigured_satellite(self):
        mod = load_piraeus_reconciler_module()
        nodes_state = [
            {
                "name": "talos-ng8-g89",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [{"name": "default-ipv4", "address": "172.16.1.236", "is_active": True}],
            },
            {
                "name": "talos-extra-999",
                "type": "SATELLITE",
                "connection_status": "ONLINE",
                "net_interfaces": [{"name": "default-ipv4", "address": "172.16.1.250", "is_active": True}],
            },
        ]

        with mock.patch.object(mod, "request_json", return_value=nodes_state):
            with self.assertRaisesRegex(RuntimeError, "unconfigured LINSTOR satellite"):
                mod.reconcile(
                    "http://linstor-controller:3370",
                    "storage",
                    {"talos-ng8-g89": "192.168.240.8"},
                    wait_timeout=5.0,
                    poll_interval=0.01,
                )

    def test_reconcile_waits_for_offline_satellite_then_succeeds(self):
        mod = load_piraeus_reconciler_module()
        calls = {"n": 0}

        def fake_request(base_url, method, path, payload=None, timeout=10.0):
            if method == "GET" and path == "/v1/nodes":
                calls["n"] += 1
                status = "OFFLINE" if calls["n"] == 1 else "ONLINE"
                return [
                    {
                        "name": "talos-ng8-g89",
                        "type": "SATELLITE",
                        "connection_status": status,
                        "net_interfaces": [
                            {"name": "default-ipv4", "address": "172.16.1.236", "is_active": True},
                            {"name": "storage", "address": "192.168.240.8", "is_active": False},
                        ],
                    }
                ]
            raise AssertionError(f"unexpected request: {method} {path}")

        with mock.patch.object(mod, "request_json", side_effect=fake_request):
            results = mod.reconcile(
                "http://linstor-controller:3370",
                "storage",
                {"talos-ng8-g89": "192.168.240.8"},
                wait_timeout=5.0,
                poll_interval=0.01,
            )

        self.assertEqual(calls["n"], 2)
        self.assertEqual(results, {"talos-ng8-g89": "unchanged"})


if __name__ == "__main__":
    unittest.main()
