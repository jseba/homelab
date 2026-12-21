import pathlib
import shutil
import subprocess
import unittest

import yaml


REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
IDRAC_INVENTORY = REPO_ROOT / "ansible" / "idrac-inventory.yml"
K8S_INVENTORY = REPO_ROOT / "ansible" / "k8s-inventory.yml"
MANIFEST_DIR = REPO_ROOT / "k8s" / "apps" / "cluster-autoscaler"
SERVICE_DIR = REPO_ROOT / "services" / "idrac-externalgrpc"
OPENBAO_POLICIES = REPO_ROOT / "tofu" / "openbao" / "policies.tf"
ARGO_CORE_PROJECT = REPO_ROOT / "k8s" / "bootstrap" / "argocd" / "projects" / "core-services.yaml"


def _load_yaml_docs(path: pathlib.Path) -> list[dict]:
    return [doc for doc in yaml.safe_load_all(path.read_text()) if doc is not None]


class IdracExternalGrpcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        idrac_inv = yaml.safe_load(IDRAC_INVENTORY.read_text())
        idracs = idrac_inv["all"]["children"]["idracs"]
        cls.idrac_hosts = idracs["hosts"]
        cls.elastic_idrac_tags = set(idracs["children"]["k8s_worker_elastic"]["hosts"].keys())

        cls.elastic_by_name = {}
        cls.non_elastic_ips = set()
        cls.non_elastic_names = set()
        for tag, cfg in cls.idrac_hosts.items():
            name = cfg["k8s_hostname"]
            ip = cfg["ansible_host"]
            if tag in cls.elastic_idrac_tags:
                cls.elastic_by_name[name] = {
                    "ip": ip,
                    "uuid": cfg["idrac_system_uuid"],
                    "rack_u": cfg["rack_u"],
                }
            else:
                cls.non_elastic_ips.add(ip)
                cls.non_elastic_names.add(name)

    def test_provider_config_matches_elastic_inventory_only(self) -> None:
        cm = yaml.safe_load((MANIFEST_DIR / "provider-config.yaml").read_text())
        self.assertEqual(cm["kind"], "ConfigMap")
        cfg = yaml.safe_load(cm["data"]["config.yaml"])

        nodes = cfg["nodes"]
        self.assertEqual(len(nodes), 3)
        seen = {}
        for node in nodes:
            name = node["name"]
            self.assertIn(name, self.elastic_by_name)
            self.assertNotIn(name, self.non_elastic_names)
            expected = self.elastic_by_name[name]
            self.assertEqual(node["idracEndpoint"], f"https://{expected['ip']}")
            self.assertEqual(node["systemUUID"].lower(), expected["uuid"].lower())
            self.assertEqual(node["rackU"], expected["rack_u"])
            self.assertEqual(node["model"], "PowerEdge R640")
            seen[name] = node
        self.assertEqual(set(seen.keys()), {"kew01", "kew02", "kew03"})

        # Verify thermal wake priorities match ADR-0001: U13 (kew02) 1st, U15 (kew03) 2nd, U11 (kew01) 3rd.
        self.assertEqual(seen["kew02"]["labels"]["k8s.jseba.dev/elastic-wake-priority"], "1")
        self.assertEqual(seen["kew03"]["labels"]["k8s.jseba.dev/elastic-wake-priority"], "2")
        self.assertEqual(seen["kew01"]["labels"]["k8s.jseba.dev/elastic-wake-priority"], "3")

    def test_no_non_elastic_idrac_ip_or_secret_in_cluster_autoscaler_manifests(self) -> None:
        for path in sorted(MANIFEST_DIR.glob("*.yaml")):
            text = path.read_text()
            for forbidden_ip in self.non_elastic_ips:
                self.assertNotIn(
                    forbidden_ip,
                    text,
                    f"Non-elastic iDRAC IP {forbidden_ip} must never appear in {path.name}",
                )

    def test_cilium_egress_network_policy_strictly_scoped_to_elastic_idracs(self) -> None:
        docs = _load_yaml_docs(MANIFEST_DIR / "network-policy.yaml")
        default_deny = [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "default-deny-all"]
        self.assertEqual(len(default_deny), 1)
        self.assertEqual(default_deny[0]["spec"]["egress"], [])
        self.assertEqual(default_deny[0]["spec"]["ingress"], [])

        cnps = [d for d in docs if d["kind"] == "CiliumNetworkPolicy"]
        self.assertEqual(len(cnps), 1)
        egress = cnps[0]["spec"]["egress"]

        cidr_rules = [r for r in egress if "toCIDR" in r]
        self.assertEqual(len(cidr_rules), 1)
        allowed_cidrs = set(cidr_rules[0]["toCIDR"])
        expected_cidrs = {f"{info['ip']}/32" for info in self.elastic_by_name.values()}
        self.assertEqual(allowed_cidrs, expected_cidrs)
        ports = cidr_rules[0]["toPorts"][0]["ports"]
        self.assertEqual(ports, [{"port": "443", "protocol": "TCP"}])

        entity_rules = [r for r in egress if "toEntities" in r]
        self.assertEqual(len(entity_rules), 1)
        self.assertEqual(entity_rules[0]["toEntities"], ["kube-apiserver"])

    def test_external_secret_and_rbac_strictly_scoped_to_elastic_nodes(self) -> None:
        secret_docs = _load_yaml_docs(MANIFEST_DIR / "secrets.yaml")
        ext_secrets = [d for d in secret_docs if d["kind"] == "ExternalSecret"]
        self.assertEqual(len(ext_secrets), 1)
        keys = {item["secretKey"] for item in ext_secrets[0]["spec"]["data"]}
        self.assertEqual(
            keys,
            {
                "kew01-username",
                "kew01-password",
                "kew02-username",
                "kew02-password",
                "kew03-username",
                "kew03-password",
            },
        )
        for item in ext_secrets[0]["spec"]["data"]:
            self.assertEqual(item["remoteRef"]["key"], "services/cluster-autoscaler/idrac")

        stores = [d for d in secret_docs if d["kind"] == "SecretStore"]
        self.assertEqual(len(stores), 1)
        self.assertEqual(
            stores[0]["spec"]["provider"]["vault"]["auth"]["kubernetes"]["role"],
            "eso-openbao-cluster-autoscaler",
        )

        rbac_docs = _load_yaml_docs(MANIFEST_DIR / "rbac.yaml")
        roles = [d for d in rbac_docs if d["kind"] == "ClusterRole"]
        self.assertEqual(len(roles), 1)
        node_rules = [r for r in roles[0]["rules"] if "nodes" in r["resources"]]
        self.assertEqual(len(node_rules), 1)
        self.assertEqual(set(node_rules[0]["resourceNames"]), {"kew01", "kew02", "kew03"})
        self.assertEqual(set(node_rules[0]["verbs"]), {"get", "delete"})

    def test_deployment_hardening_and_control_plane_pinning(self) -> None:
        docs = _load_yaml_docs(MANIFEST_DIR / "provider-deployment.yaml")
        deploys = [d for d in docs if d["kind"] == "Deployment"]
        self.assertEqual(len(deploys), 1)
        pod_spec = deploys[0]["spec"]["template"]["spec"]

        self.assertEqual(pod_spec["nodeSelector"], {"node-role.kubernetes.io/control-plane": ""})
        self.assertTrue(pod_spec["securityContext"]["runAsNonRoot"])
        self.assertEqual(pod_spec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

        container = pod_spec["containers"][0]
        self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])

    def test_openbao_policy_and_argocd_project_integration(self) -> None:
        tf_text = OPENBAO_POLICIES.read_text()
        self.assertIn("eso-openbao-cluster-autoscaler", tf_text)
        self.assertIn('kv_path         = "services/cluster-autoscaler/idrac"', tf_text)

        project = yaml.safe_load(ARGO_CORE_PROJECT.read_text())
        dest_ns = {d["namespace"] for d in project["spec"]["destinations"]}
        self.assertIn("cluster-autoscaler", dest_ns)

    def test_dockerfile_is_nonroot_distroless(self) -> None:
        dockerfile = (SERVICE_DIR / "Dockerfile").read_text()
        self.assertIn("CGO_ENABLED=0", dockerfile)
        self.assertIn("gcr.io/distroless/static-debian12:nonroot", dockerfile)
        self.assertIn("USER 65532:65532", dockerfile)

    def test_kustomize_builds_cleanly(self) -> None:
        kubectl = shutil.which("kubectl")
        if not kubectl:
            self.skipTest("kubectl not available")
        res = subprocess.run(
            [kubectl, "kustomize", str(MANIFEST_DIR)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        rendered = [doc for doc in yaml.safe_load_all(res.stdout) if doc is not None]
        kinds = {doc["kind"] for doc in rendered}
        self.assertTrue(
            {"Namespace", "ConfigMap", "Deployment", "Service", "ClusterRole", "ExternalSecret", "CiliumNetworkPolicy"}
            <= kinds
        )

    def test_go_unit_tests_pass(self) -> None:
        go_bin = shutil.which("go")
        if not go_bin:
            self.skipTest("go toolchain not available")
        res = subprocess.run(
            [go_bin, "test", "-C", str(SERVICE_DIR), "-race", "./..."],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_cluster_autoscaler_hysteresis_priority_wake_and_alerts(self) -> None:
        ca_docs = _load_yaml_docs(MANIFEST_DIR / "autoscaler-deployment.yaml")
        deploys = [d for d in ca_docs if d["kind"] == "Deployment"]
        self.assertEqual(len(deploys), 1)
        pod_spec = deploys[0]["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["nodeSelector"], {"node-role.kubernetes.io/control-plane": ""})
        cmd = set(pod_spec["containers"][0]["command"])
        for required_flag in (
            "--cloud-provider=externalgrpc",
            "--expander=priority",
            "--max-node-provision-time=10m",
            "--scale-down-unneeded-time=30m",
            "--scale-down-delay-after-add=30m",
            "--daemonset-eviction-for-occupied-nodes=false",
            "--daemonset-eviction-for-empty-nodes=false",
        ):
            self.assertIn(required_flag, cmd)

        cfg_docs = _load_yaml_docs(MANIFEST_DIR / "autoscaler-config.yaml")
        prio_cm = next(d for d in cfg_docs if d["metadata"]["name"] == "cluster-autoscaler-priority-expander")
        priorities = yaml.safe_load(prio_cm["data"]["priorities"])
        self.assertEqual(priorities[30], ["^kew02$"])
        self.assertEqual(priorities[20], ["^kew03$"])
        self.assertEqual(priorities[10], ["^kew01$"])

        wake_docs = _load_yaml_docs(MANIFEST_DIR / "maintenance-wake.yaml")
        cronjobs = {d["metadata"]["name"]: d for d in wake_docs if d["kind"] == "CronJob"}
        self.assertEqual(set(cronjobs.keys()), {"elastic-wake-kew01", "elastic-wake-kew02", "elastic-wake-kew03"})
        for name, cj in cronjobs.items():
            self.assertEqual(cj["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"], 1200)
            target = name.removeprefix("elastic-wake-")
            ns = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]["nodeSelector"]
            self.assertEqual(ns["kubernetes.io/hostname"], target)
            self.assertEqual(ns["k8s.jseba.dev/elastic"], "true")

        mon_docs = _load_yaml_docs(MANIFEST_DIR / "monitoring.yaml")
        sm_names = {d["metadata"]["name"] for d in mon_docs if d["kind"] == "ServiceMonitor"}
        self.assertEqual(sm_names, {"idrac-externalgrpc", "cluster-autoscaler"})
        rules_doc = next(d for d in mon_docs if d["kind"] == "PrometheusRule")
        alert_names = {r["alert"] for r in rules_doc["spec"]["groups"][0]["rules"]}
        self.assertTrue(
            {
                "IdracExternalGrpcStuckScaleDown",
                "IdracExternalGrpcActiveJobAbort",
                "IdracExternalGrpcProvisionTimeout",
                "ClusterAutoscalerFailedScaleUp",
            }
            <= alert_names
        )

        apps_docs = _load_yaml_docs(REPO_ROOT / "k8s" / "bootstrap" / "argocd" / "applications" / "k8s-apps.yaml")
        app_names = {d["metadata"]["name"] for d in apps_docs if d["kind"] == "Application"}
        self.assertIn("cluster-autoscaler", app_names)


if __name__ == "__main__":
    unittest.main()
