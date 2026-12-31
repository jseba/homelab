"""Verify k8s/ tree security invariants, SELinux contexts, StorageClasses, monitoring rules, and GAR OCI workflow."""
from pathlib import Path
import json
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
K8S_DIR = ROOT / "k8s"
WORKFLOW_OCI = ROOT / ".github/workflows/publish-gitops-oci.yml"
TOFU_GITOPS_OCI = ROOT / "tofu/aws-admin/ecr.tf"

TALOS_HOSTNAME_RE = re.compile(r"\btalos-[a-z0-9]{3}-[a-z0-9]{3}\b")
PEM_PRIVATE_KEY_RE = re.compile(r"-----BEGIN ([A-Z0-9 ]+ )?PRIVATE KEY-----")
PINNED_ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")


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


class K8sManifestAndOciWorkflowTests(unittest.TestCase):
    def test_k8s_tree_has_no_talos_hostnames_or_plaintext_private_keys(self):
        for path in sorted(K8S_DIR.rglob("*")):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(
                PEM_PRIVATE_KEY_RE.search(text),
                f"plaintext private key header found in {path.relative_to(ROOT)}",
            )
            if path.suffix in {".yaml", ".yml", ".json", ".sh", ".py"}:
                matches = TALOS_HOSTNAME_RE.findall(text)
                self.assertEqual(
                    matches,
                    [],
                    f"{path.relative_to(ROOT)} still references retired Talos hostnames: {matches}",
                )

    def test_logging_vector_selinux_context_and_victorialogs_storage_class(self):
        vector_vals = yq_docs(K8S_DIR / "apps/logging/vector-values.yaml")[0]
        sec = vector_vals["securityContext"]
        self.assertEqual(sec["seLinuxOptions"], {"level": "s0", "type": "spc_t"})
        self.assertIs(sec["allowPrivilegeEscalation"], False)
        self.assertIs(sec["readOnlyRootFilesystem"], True)
        self.assertEqual(sec["capabilities"]["drop"], ["ALL"])

        # vector-admission.yaml retains fail-closed /var/log/pods restriction.
        admission_docs = yq_docs(K8S_DIR / "apps/logging/vector-admission.yaml")
        vap = next(d for d in admission_docs if d.get("kind") == "ValidatingAdmissionPolicy")
        exprs = "\n".join(v["expression"] for v in vap["spec"]["validations"])
        self.assertIn("volume.hostPath.path == '/var/log/pods'", exprs)
        self.assertIn("volume.hostPath.path == '/var/lib/vector-kubernetes-logs'", exprs)

        vl_vals = yq_docs(K8S_DIR / "apps/logging/values.yaml")[0]
        self.assertEqual(vl_vals["server"]["persistentVolume"]["storageClassName"], "piraeus-replicated")
        self.assertNotIn("nodeAffinity", vl_vals["server"]["affinity"])

    def test_monitoring_enables_control_plane_scrapes_and_elastic_aware_storage_rules(self):
        mon_vals = yq_docs(K8S_DIR / "apps/monitoring/values.yaml")[0]
        self.assertTrue(mon_vals["kubeEtcd"]["enabled"])
        self.assertEqual(mon_vals["kubeEtcd"]["endpoints"], ["172.16.80.1", "172.16.80.2", "172.16.80.3"])
        self.assertTrue(mon_vals["kubeControllerManager"]["enabled"])
        self.assertTrue(mon_vals["kubeScheduler"]["enabled"])
        self.assertFalse(mon_vals["kubeProxy"]["enabled"])
        self.assertTrue(mon_vals["defaultRules"]["rules"]["etcd"])
        self.assertTrue(mon_vals["defaultRules"]["rules"]["kubeControllerManager"])
        self.assertTrue(mon_vals["defaultRules"]["rules"]["kubeSchedulerAlerting"])
        self.assertFalse(mon_vals["defaultRules"]["rules"]["kubeProxy"])
        self.assertEqual(
            mon_vals["prometheus"]["prometheusSpec"]["storageSpec"]["volumeClaimTemplate"]["spec"]["storageClassName"],
            "piraeus-replicated",
        )
        self.assertNotIn("nodeSelector", mon_vals["prometheus"]["prometheusSpec"])

        rules_doc = yq_docs(K8S_DIR / "apps/monitoring/storage/storage-rules.yaml")[0]
        all_rules = {
            r["alert"]: r
            for g in rules_doc["spec"]["groups"]
            for r in g["rules"]
            if "alert" in r
        }
        self.assertIn("LinstorSatelliteOffline", all_rules)
        self.assertIn("and on (node) kube_node_info", all_rules["LinstorSatelliteOffline"]["expr"])
        self.assertIn("EtcdWalFsyncDurationHigh", all_rules)
        self.assertIn("etcd_disk_wal_fsync_duration_seconds_bucket", all_rules["EtcdWalFsyncDurationHigh"]["expr"])
        self.assertIn("EtcdWalFsyncDurationCritical", all_rules)
        self.assertNotIn("LocalPathSSDFreeBytesLow", all_rules)

        dashboard = json.loads((K8S_DIR / "apps/monitoring/storage/storage.json").read_text(encoding="utf-8"))
        dash_text = json.dumps(dashboard)
        self.assertNotIn("local-path-ssd", dash_text)
        self.assertNotIn("r04-hgst", dash_text)
        self.assertIn("lvm-thin-flash", dash_text)
        self.assertIn("etcd_disk_wal_fsync_duration_seconds_bucket", dash_text)

    def test_l2_announcement_policy_targets_leap_micro_uplinks_without_vlan_240(self):
        announce = yq_docs(K8S_DIR / "bootstrap/workload-endpoints/announce.yaml")[0]
        self.assertEqual(
            announce["spec"]["interfaces"],
            ["^eno1np0$", "^enp24s0f1np1$"],
        )

    def test_authentik_trusted_proxy_cidrs_and_ingress_policy_boundary(self):
        values = yq_docs(K8S_DIR / "apps/authentik/values.yaml")[0]
        env_map = {e["name"]: e.get("value") for e in values["global"]["env"]}
        self.assertEqual(
            env_map["AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS"],
            "127.0.0.1/32,::1/128,10.244.0.0/16",
        )

        bootstrap_docs = yq_docs(K8S_DIR / "apps/authentik/bootstrap-access.yaml")
        netpol = next(d for d in bootstrap_docs if d.get("kind") == "NetworkPolicy")
        self.assertEqual(netpol["spec"]["ingress"], [])

        route_docs = yq_docs(K8S_DIR / "apps/authentik/edge/application-route.yaml")
        cnp = next(d for d in route_docs if d.get("kind") == "CiliumNetworkPolicy")
        self.assertEqual(len(cnp["spec"]["ingress"]), 1)
        self.assertEqual(cnp["spec"]["ingress"][0]["fromEntities"], ["ingress"])

    def test_gitops_oci_publish_workflow_and_tofu_contract(self):
        wf = yq_docs(WORKFLOW_OCI)[0]
        self.assertEqual(wf["permissions"], {"contents": "read", "id-token": "write"})
        self.assertEqual(list(wf["on"].keys()), ["workflow_dispatch"])
        self.assertNotIn("push", wf["on"])
        self.assertEqual(
            wf["env"]["ECR_REPOSITORY"],
            "530259686333.dkr.ecr.us-west-2.amazonaws.com/sebalabs/gitops-manifests",
        )
        self.assertEqual(
            wf["env"]["AWS_ROLE_ARN"],
            "arn:aws:iam::530259686333:role/sebalabs-github-gitops-publisher",
        )
        self.assertEqual(
            wf["env"]["GITOPS_COSIGN_KMS_KEY"],
            "awskms:///arn:aws:kms:us-west-2:530259686333:alias/sebalabs-k8s-gitops-cosign",
        )

        job = wf["jobs"]["publish"]
        self.assertEqual(job["if"], "github.ref == 'refs/heads/main'")
        for step in job["steps"]:
            if "uses" in step:
                self.assertRegex(
                    step["uses"],
                    PINNED_ACTION_RE,
                    f"workflow step action must be pinned by full 40-char SHA: {step['uses']}",
                )

        wf_text = WORKFLOW_OCI.read_text(encoding="utf-8")
        self.assertIn("org.opencontainers.image.revision=", wf_text)
        self.assertIn("org.opencontainers.image.source=", wf_text)
        self.assertIn("application/vnd.oci.image.layer.v1.tar+gzip", wf_text)
        self.assertIn("cosign sign --yes", wf_text)
        self.assertIn("k8s", wf_text)

        tf_text = TOFU_GITOPS_OCI.read_text(encoding="utf-8")
        self.assertIn('name                 = "sebalabs/gitops-manifests"', tf_text)
        self.assertIn('name               = "sebalabs-github-gitops-publisher"', tf_text)
        self.assertIn("values   = [var.github_oidc_subject]", tf_text)
        self.assertIn('name               = "sebalabs-k8s-flux-source-controller"', tf_text)


if __name__ == "__main__":
    unittest.main()
