"""Offline unit tests for the kubeadm_cluster Ansible role, kube-vip, VAP guardrail, and etcd backups."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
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
KUBEADM_ROLE = ROOT / "ansible/roles/kubeadm_cluster"
KUBEADM_PLAYBOOK = ROOT / "ansible/kubeadm-cluster.yml"
UPGRADE_PLAYBOOK = ROOT / "ansible/k8s-upgrade.yml"


def trust_recursive(obj):
    if isinstance(obj, str):
        return trust_as_template(obj)
    if isinstance(obj, list):
        return [trust_recursive(item) for item in obj]
    if isinstance(obj, dict):
        return {k: trust_recursive(v) for k, v in obj.items()}
    return obj


class KubeadmClusterRoleTests(unittest.TestCase):
    def setUp(self):
        self.loader = DataLoader()
        self.inv = InventoryManager(loader=self.loader, sources=[str(K8S_INVENTORY)])
        self.var_mgr = VariableManager(loader=self.loader, inventory=self.inv)
        self.defaults = trust_recursive(
            yaml.safe_load((KUBEADM_ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
        )

    def render(self, host_name: str, template_name: str, extra: dict | None = None) -> str:
        host = self.inv.get_host(host_name)
        variables = dict(self.defaults)
        variables.update(trust_recursive(self.var_mgr.get_vars(host=host)))
        if extra:
            variables.update(trust_recursive(extra))
        templar = Templar(loader=self.loader, variables=variables)
        tpl = (KUBEADM_ROLE / "templates" / template_name).read_text(encoding="utf-8")
        return templar.template(trust_as_template(tpl))

    def test_kubeadm_init_v1beta4_config_supports_dual_key_rotation_oidc_and_etcd_tuning(self):
        rendered = self.render(
            "kcp01",
            "kubeadm-init.yaml.j2",
            extra={"kubeadm_sa_extra_key_files": ["/etc/kubernetes/pki/sa-previous.pub"]},
        )
        docs = [d for d in yaml.safe_load_all(rendered) if d is not None]
        self.assertEqual(len(docs), 3)
        init_cfg, cluster_cfg, kubelet_cfg = docs

        self.assertEqual(init_cfg["apiVersion"], "kubeadm.k8s.io/v1beta4")
        self.assertEqual(init_cfg["kind"], "InitConfiguration")
        self.assertEqual(init_cfg["localAPIEndpoint"]["advertiseAddress"], "172.16.80.1")
        self.assertEqual(init_cfg["skipPhases"], ["addon/kube-proxy"])
        init_args = {a["name"]: a["value"] for a in init_cfg["nodeRegistration"]["kubeletExtraArgs"]}
        self.assertEqual(init_args["node-ip"], "172.16.80.1")
        self.assertIn("k8s.jseba.dev/l2-announcer=true", init_args["node-labels"])
        self.assertEqual(init_args["system-reserved"], "cpu=1000m,memory=4Gi")

        self.assertEqual(cluster_cfg["apiVersion"], "kubeadm.k8s.io/v1beta4")
        self.assertEqual(cluster_cfg["kind"], "ClusterConfiguration")
        self.assertEqual(cluster_cfg["controlPlaneEndpoint"], "k8s.int.jseba.dev:6443")
        self.assertEqual(cluster_cfg["networking"]["podSubnet"], "10.244.0.0/16")
        self.assertIn("k8s.int.jseba.dev", cluster_cfg["apiServer"]["certSANs"])
        self.assertIn("172.16.80.16", cluster_cfg["apiServer"]["certSANs"])

        # Ordered v1beta4 extraArgs list supports duplicate service-account-key-file
        # and dual service-account-issuer entries during OIDC migration.
        api_args = cluster_cfg["apiServer"]["extraArgs"]
        sa_key_files = [a["value"] for a in api_args if a["name"] == "service-account-key-file"]
        self.assertEqual(
            sa_key_files,
            ["/etc/kubernetes/pki/sa.pub", "/etc/kubernetes/pki/sa-previous.pub"],
        )
        sa_issuers = [a["value"] for a in api_args if a["name"] == "service-account-issuer"]
        self.assertEqual(
            sa_issuers,
            ["https://oidc.apps.jseba.dev", "https://k8s.int.jseba.dev"],
        )
        api_arg_map = {a["name"]: a["value"] for a in api_args}
        self.assertEqual(api_arg_map["encryption-provider-config"], "/etc/kubernetes/enc/encryption-config.yaml")
        self.assertEqual(api_arg_map["oidc-issuer-url"], "https://sso.jseba-auth.dev/application/o/kubernetes/")
        self.assertEqual(api_arg_map["oidc-ca-file"], "/etc/kubernetes/pki/oidc-ca-bundle.pem")
        self.assertEqual(api_arg_map["oidc-username-claim"], "preferred_username")

        cm_args = {a["name"]: a["value"] for a in cluster_cfg["controllerManager"]["extraArgs"]}
        sched_args = {a["name"]: a["value"] for a in cluster_cfg["scheduler"]["extraArgs"]}
        self.assertEqual(cm_args["bind-address"], "0.0.0.0")
        self.assertEqual(sched_args["bind-address"], "0.0.0.0")

        etcd_args = {a["name"]: a["value"] for a in cluster_cfg["etcd"]["local"]["extraArgs"]}
        self.assertEqual(etcd_args["heartbeat-interval"], "250")
        self.assertEqual(etcd_args["election-timeout"], "2500")
        self.assertEqual(etcd_args["listen-metrics-urls"], "http://0.0.0.0:2381")

        self.assertEqual(kubelet_cfg["apiVersion"], "kubelet.config.k8s.io/v1beta1")
        self.assertEqual(kubelet_cfg["cgroupDriver"], "systemd")
        self.assertEqual(kubelet_cfg["volumePluginDir"], "/var/lib/kubelet/volumeplugins")
        self.assertIs(kubelet_cfg["rotateCertificates"], True)
        self.assertIs(kubelet_cfg["serverTLSBootstrap"], True)
        self.assertEqual(kubelet_cfg["systemReserved"], {"cpu": "1000m", "memory": "4Gi"})

    def test_kubeadm_join_pins_node_ip_l2_announcer_and_per_role_reservations(self):
        expected_reserved = {
            "kcp02": "cpu=1000m,memory=4Gi",
            "kcp03": "cpu=1000m,memory=4Gi",
            "kssd01": "cpu=1000m,memory=36Gi",
            "khdd01": "cpu=1000m,memory=4Gi",
            "kew01": "cpu=500m,memory=2Gi",
            "kew02": "cpu=500m,memory=2Gi",
            "kew03": "cpu=500m,memory=2Gi",
        }
        for host_name, expected_sysres in expected_reserved.items():
            cfg = yaml.safe_load(self.render(host_name, "kubeadm-join.yaml.j2"))
            self.assertEqual(cfg["apiVersion"], "kubeadm.k8s.io/v1beta4")
            self.assertEqual(cfg["kind"], "JoinConfiguration")
            args = {a["name"]: a["value"] for a in cfg["nodeRegistration"]["kubeletExtraArgs"]}
            self.assertRegex(args["node-ip"], r"^172\.16\.80\.\d+$")
            self.assertNotIn("192.168.240.", args["node-ip"])
            self.assertEqual(args["system-reserved"], expected_sysres)
            labels = set(args["node-labels"].split(","))
            self.assertIn("k8s.jseba.dev/storage-vlan-240=true", labels)
            if host_name.startswith("kcp"):
                self.assertIn("controlPlane", cfg)
                self.assertIn("k8s.jseba.dev/l2-announcer=true", labels)
            else:
                self.assertNotIn("controlPlane", cfg)
                self.assertNotIn("k8s.jseba.dev/l2-announcer=true", labels)
            if host_name.startswith("kew"):
                self.assertEqual(args["provider-id"], f"idrac://{host_name}")
            else:
                self.assertNotIn("provider-id", args)

    def test_kube_vip_encryption_and_hostpath_guardrail_manifests(self):
        for cp in ("kcp01", "kcp02", "kcp03"):
            pod = yaml.safe_load(self.render(cp, "kube-vip.yaml.j2"))
            self.assertEqual(pod["kind"], "Pod")
            self.assertEqual(pod["metadata"]["name"], "kube-vip")
            self.assertTrue(pod["spec"]["hostNetwork"])
            c = pod["spec"]["containers"][0]
            env = {e["name"]: e["value"] for e in c["env"]}
            self.assertEqual(env["address"], "172.16.80.16")
            self.assertEqual(env["port"], "6443")
            self.assertEqual(env["vip_interface"], "eno1np0")
            self.assertEqual(env["cp_enable"], "true")
            self.assertEqual(env["svc_enable"], "false")
            self.assertEqual(env["vip_leaderelection"], "true")
            self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])
            self.assertEqual(c["securityContext"]["capabilities"]["add"], ["NET_ADMIN", "NET_RAW"])
            self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)

        enc = yaml.safe_load(
            self.render("kcp01", "encryption-config.yaml.j2", extra={"kubeadm_encryption_key_secret": "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE="})
        )
        self.assertEqual(enc["kind"], "EncryptionConfiguration")
        providers = enc["resources"][0]["providers"]
        self.assertIn("aesgcm", providers[0])
        self.assertEqual(providers[1], {"identity": {}})

        vap_docs = list(yaml.safe_load_all(self.render("kcp01", "hostpath-guardrail.yaml.j2")))
        self.assertEqual(len(vap_docs), 2)
        vap, binding = vap_docs
        self.assertEqual(vap["kind"], "ValidatingAdmissionPolicy")
        self.assertEqual(vap["metadata"]["name"], "restrict-hostpath-volumes")
        self.assertEqual(vap["spec"]["failurePolicy"], "Fail")
        expr = vap["spec"]["validations"][0]["expression"]
        self.assertIn("/srv/k8s-hdd-01/seaweedfs", expr)
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])

    def test_etcd_io_weight_and_sops_backup_scripts_behave_cleanly(self):
        io_script = self.render("kcp01", "etcd-io-weight.sh.j2")
        backup_script = self.render("kcp01", "etcd-backup.sh.j2")
        sops_cfg_text = self.render("kcp01", "etcd-backup-sops.yaml.j2")

        # Verify SOPS backup config mirrors all 4 public age recipients from repo .sops.yaml.
        repo_sops = yaml.safe_load((ROOT / ".sops.yaml").read_text(encoding="utf-8"))
        rendered_sops = yaml.safe_load(sops_cfg_text)
        expected_recipients = [r.strip() for r in repo_sops["creation_rules"][0]["age"].split(",")]
        actual_recipients = [r.strip() for r in rendered_sops["creation_rules"][0]["age"].split(",")]
        self.assertEqual(actual_recipients, expected_recipients)
        self.assertNotIn("AGE-SECRET-KEY", sops_cfg_text)

        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            io_path = tmp / "etcd-io-weight.sh"
            io_path.write_text(io_script, encoding="utf-8")
            io_path.chmod(0o755)
            self.assertEqual(subprocess.run(["bash", "-n", str(io_path)], capture_output=True).returncode, 0)

            proc_dir = tmp / "proc" / "4242"
            proc_dir.mkdir(parents=True)
            (proc_dir / "cgroup").write_text("0::/kubepods.slice/etcd.scope\n", encoding="utf-8")
            cg_dir = tmp / "cgroup" / "kubepods.slice" / "etcd.scope"
            cg_dir.mkdir(parents=True)
            io_weight_file = cg_dir / "io.weight"
            io_weight_file.write_text("default 100\n", encoding="utf-8")

            res_io = subprocess.run(
                [str(io_path)],
                env=dict(
                    os.environ,
                    ETCD_PID_OVERRIDE="4242",
                    ETCD_PROC_ROOT=str(tmp / "proc"),
                    ETCD_CGROUP_ROOT=str(tmp / "cgroup"),
                ),
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(res_io.returncode, 0, res_io.stderr)
            self.assertEqual(io_weight_file.read_text(encoding="utf-8").strip(), "default 1000")

            # Test etcd-backup.sh behavior with synthetic stubs (follower skip + leader encrypt & upload).
            bkp_path = tmp / "etcd-backup.sh"
            bkp_path.write_text(backup_script, encoding="utf-8")
            bkp_path.chmod(0o755)
            self.assertEqual(subprocess.run(["bash", "-n", str(bkp_path)], capture_output=True).returncode, 0)

            sops_file = tmp / "sops.yaml"
            sops_file.write_text(sops_cfg_text, encoding="utf-8")
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            upload_log = tmp / "uploads.log"

            (bin_dir / "etcdctl").write_text(
                """#!/bin/bash
set -euo pipefail
for arg in "$@"; do
  if [ "$arg" = "status" ]; then
    if [ "${MOCK_IS_LEADER:-0}" = "1" ]; then
      echo '[{"Status":{"header":{"member_id":101},"leader":101}}]'
    else
      echo '[{"Status":{"header":{"member_id":102},"leader":101}}]'
    fi
    exit 0
  fi
done
# snapshot save <dest>
dest="${!#}"
printf 'FAKE-ETCD-SNAPSHOT' > "$dest"
""",
                encoding="utf-8",
            )
            (bin_dir / "etcdutl").write_text("#!/bin/sh\necho '{\"hash\":123}'\n", encoding="utf-8")
            (bin_dir / "sops").write_text(
                """#!/bin/bash
set -euo pipefail
echo '{"data":"ENC[AES256_GCM,data:ZmFrZQ==]","sops":{"age":[{"recipient":"age1test"}]}}'
""",
                encoding="utf-8",
            )
            (bin_dir / "aws").write_text(
                f"""#!/bin/bash
set -euo pipefail
echo "$*" >> "{upload_log}"
""",
                encoding="utf-8",
            )
            for tool in ("etcdctl", "etcdutl", "sops", "aws"):
                (bin_dir / tool).chmod(0o755)

            base_env = dict(
                os.environ,
                PATH=f"{bin_dir}:{os.environ.get('PATH', '')}",
                ETCD_BACKUP_SOPS_CONFIG=str(sops_file),
                TMPDIR=str(tmp),
            )

            # Follower skips upload cleanly.
            res_f = subprocess.run([str(bkp_path)], env=dict(base_env, MOCK_IS_LEADER="0"), capture_output=True, text=True, timeout=5)
            self.assertEqual(res_f.returncode, 0, res_f.stderr)
            self.assertIn("not the etcd Raft leader", res_f.stdout)
            self.assertFalse(upload_log.exists())

            # Leader takes snapshot, encrypts with SOPS, and uploads conditionally to AWS S3.
            res_l = subprocess.run([str(bkp_path)], env=dict(base_env, MOCK_IS_LEADER="1"), capture_output=True, text=True, timeout=5)
            self.assertEqual(res_l.returncode, 0, res_l.stderr)
            self.assertIn("uploaded encrypted snapshot s3://sebalabs-k8s-etcd-backups-530259686333/", res_l.stdout)
            uploads = upload_log.read_text(encoding="utf-8")
            self.assertIn("--if-none-match *", uploads)
            self.assertIn("--bucket sebalabs-k8s-etcd-backups-530259686333", uploads)
            self.assertIn("--key etcd-", uploads)

    def test_bootstrap_and_rolling_upgrade_playbooks_compile_cleanly(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            init_plugin_loader()
        self.loader.set_basedir(str(ROOT / "ansible"))

        pb_boot = Playbook.load(str(KUBEADM_PLAYBOOK), variable_manager=self.var_mgr, loader=self.loader)
        self.assertEqual(len(pb_boot.get_plays()), 4)
        for play in pb_boot.get_plays():
            self.assertTrue(play.any_errors_fatal)

        pb_upg = Playbook.load(str(UPGRADE_PLAYBOOK), variable_manager=self.var_mgr, loader=self.loader)
        upg_plays = pb_upg.get_plays()
        self.assertEqual(len(upg_plays), 1)
        self.assertEqual(upg_plays[0].serial, 1)
        self.assertTrue(upg_plays[0].any_errors_fatal)

        upg_text = UPGRADE_PLAYBOOK.read_text(encoding="utf-8")
        self.assertIn("endpoint health --cluster", upg_text)
        self.assertIn('test "$healthy_count" -eq 3', upg_text)
        self.assertIn("removelock", upg_text)
        self.assertIn("addlock", upg_text)


if __name__ == "__main__":
    unittest.main()
