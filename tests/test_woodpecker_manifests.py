"""Validate Woodpecker CI (LAB-130) Kubernetes manifests without live cluster access."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
WOODPECKER_DIR = ROOT / "k8s/apps/woodpecker"


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return [d for d in json.loads(res.stdout) if isinstance(d, dict)]


class WoodpeckerManifestTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("kubectl"), "kubectl not installed")
    def test_kustomize_builds_cleanly_with_zero_private_keys(self):
        res = subprocess.run(
            ["kubectl", "kustomize", str(WOODPECKER_DIR)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.strip())
        self.assertNotRegex(res.stdout, r"-----BEGIN ([A-Z0-9 ]+ )?PRIVATE KEY-----")

    def test_namespaces_enforce_psa_restricted_and_disable_runs_default_token(self):
        docs = yq_docs(WOODPECKER_DIR / "namespaces.yaml")
        ns_by_name = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "Namespace"}
        self.assertEqual(
            set(ns_by_name.keys()),
            {
                "woodpecker",
                "woodpecker-restore",
                "woodpecker-runs",
                "woodpecker-gitops-publish",
                "woodpecker-registry-publish",
            },
        )
        for name, ns in ns_by_name.items():
            labels = ns["metadata"]["labels"]
            self.assertEqual(labels["pod-security.kubernetes.io/enforce"], "restricted", name)
            self.assertEqual(labels["pod-security.kubernetes.io/audit"], "restricted", name)
            self.assertEqual(labels["pod-security.kubernetes.io/warn"], "restricted", name)

        sas = {(d["metadata"]["namespace"], d["metadata"]["name"]): d for d in docs if d.get("kind") == "ServiceAccount"}
        self.assertEqual(
            set(sas.keys()),
            {
                ("woodpecker-runs", "default"),
                ("woodpecker-gitops-publish", "default"),
                ("woodpecker-gitops-publish", "ecr-publisher"),
                ("woodpecker-registry-publish", "default"),
            },
        )
        for key, sa in sas.items():
            self.assertIs(sa["automountServiceAccountToken"], False, key)

    def test_cnpg_postgres_and_s3_backups_follow_platform_invariants(self):
        pg = yq_docs(WOODPECKER_DIR / "postgres.yaml")[0]
        self.assertEqual(pg["metadata"]["name"], "woodpecker-db")
        self.assertEqual(pg["spec"]["instances"], 3)
        self.assertEqual(pg["spec"]["storage"]["storageClass"], "piraeus-local-flash")
        self.assertEqual(pg["spec"]["affinity"]["podAntiAffinityType"], "required")
        self.assertIs(pg["spec"]["enablePDB"], True)
        self.assertIs(pg["spec"]["enableSuperuserAccess"], False)
        self.assertIn("@sha256:", pg["spec"]["imageName"])
        self.assertEqual(pg["spec"]["postgresql"]["parameters"]["ssl_min_protocol_version"], "TLSv1.3")
        self.assertIn("hostnossl all all all reject", pg["spec"]["postgresql"]["pg_hba"][0])
        self.assertEqual(
            pg["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            "sts.amazonaws.com",
        )
        plugin = pg["spec"]["plugins"][0]
        self.assertEqual(plugin["name"], "barman-cloud.cloudnative-pg.io")
        self.assertEqual(plugin["parameters"]["barmanObjectName"], "woodpecker-backups")
        self.assertEqual(plugin["parameters"]["serverName"], "woodpecker-db-g1")
        self.assertIn("@sha256:", plugin["parameters"]["sidecarImage"])

        bkp_docs = yq_docs(WOODPECKER_DIR / "backup.yaml")
        stores = {d["metadata"]["namespace"]: d for d in bkp_docs if d.get("kind") == "ObjectStore"}
        self.assertEqual(set(stores.keys()), {"woodpecker", "woodpecker-restore"})
        for ns, expected_role in (
            ("woodpecker", "arn:aws:iam::530259686333:role/sebalabs-k8s-woodpecker-backup"),
            ("woodpecker-restore", "arn:aws:iam::530259686333:role/sebalabs-k8s-woodpecker-restore"),
        ):
            st = stores[ns]
            self.assertEqual(
                st["spec"]["configuration"]["destinationPath"],
                "s3://sebalabs-k8s-woodpecker-backups-530259686333/postgres",
            )
            self.assertIs(st["spec"]["configuration"]["s3Credentials"]["inheritFromIAMRole"], True)
            env = {e["name"]: e["value"] for e in st["spec"]["instanceSidecarConfiguration"]["env"]}
            self.assertEqual(env["AWS_ROLE_ARN"], expected_role)
            self.assertEqual(env["AWS_WEB_IDENTITY_TOKEN_FILE"], "/projected/aws/token")

        sched = next(d for d in bkp_docs if d.get("kind") == "ScheduledBackup")
        self.assertEqual(sched["spec"]["cluster"]["name"], "woodpecker-db")

    def test_server_is_post_cve_digest_pinned_psa_restricted_and_wired_to_forgejo(self):
        docs = yq_docs(WOODPECKER_DIR / "server.yaml")
        dep = next(d for d in docs if d.get("kind") == "Deployment")
        pod = dep["spec"]["template"]["spec"]
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["runAsUser"], 1000)
        self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

        for c in pod["initContainers"] + pod["containers"]:
            self.assertIn("@sha256:", c["image"])
            self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])

        srv = pod["containers"][0]
        self.assertIn("woodpeckerci/woodpecker-server:v3.21.0@sha256:", srv["image"])
        env = {e["name"]: e["value"] for e in srv["env"]}
        self.assertEqual(env["WOODPECKER_HOST"], "https://ci.apps.jseba.dev")
        self.assertEqual(env["WOODPECKER_FORGEJO"], "true")
        self.assertEqual(env["WOODPECKER_FORGEJO_URL"], "https://git.apps.jseba.dev")
        self.assertEqual(env["WOODPECKER_ADMIN"], "josh_admin,forgejo-admin")
        self.assertEqual(env["WOODPECKER_METRICS_SERVER_ADDR"], ":9001")
        self.assertEqual(env["WOODPECKER_DISABLE_USER_AGENT_REGISTRATION"], "true")
        self.assertEqual(
            env["WOODPECKER_SECRET_EXTENSION_ENDPOINT"],
            "http://woodpecker-openbao-bridge.woodpecker.svc.cluster.local:8080/secrets",
        )
        self.assertEqual(env["WOODPECKER_SECRET_EXTENSION_NETRC"], "false")
        self.assertEqual(
            env["WOODPECKER_EXTENSIONS_ALLOWED_HOSTS"],
            "woodpecker-openbao-bridge.woodpecker.svc.cluster.local",
        )
        self.assertIn("woodpeckerci/plugin-git:2.12.1@sha256:", env["WOODPECKER_DEFAULT_CLONE_IMAGE"])
        self.assertEqual(env["WOODPECKER_STATUS_CONTEXT"], "ci/woodpecker")

    def test_general_agent_hardens_woodpecker_runs_and_mitigates_cve_2026_61549(self):
        docs = yq_docs(WOODPECKER_DIR / "agent-general.yaml")
        kinds = {d["kind"] for d in docs}
        self.assertTrue(
            {
                "ServiceAccount",
                "Role",
                "RoleBinding",
                "MutatingAdmissionPolicy",
                "MutatingAdmissionPolicyBinding",
                "ValidatingAdmissionPolicy",
                "ValidatingAdmissionPolicyBinding",
                "Deployment",
            }.issubset(kinds)
        )

        role = next(d for d in docs if d.get("kind") == "Role")
        self.assertEqual(role["metadata"]["namespace"], "woodpecker-runs")

        map_doc = next(d for d in docs if d.get("kind") == "MutatingAdmissionPolicy")
        patch_types = [m["patchType"] for m in map_doc["spec"]["mutations"]]
        self.assertEqual(patch_types, ["ApplyConfiguration", "JSONPatch", "JSONPatch", "JSONPatch"])
        self.assertNotIn("capabilities", map_doc["spec"]["mutations"][0]["applyConfiguration"]["expression"])
        self.assertIn('drop: ["ALL"]', map_doc["spec"]["mutations"][1]["jsonPatch"]["expression"])
        self.assertIn("init-workdir", map_doc["spec"]["mutations"][2]["jsonPatch"]["expression"])
        self.assertIn("seaweedfs-ca", map_doc["spec"]["mutations"][3]["jsonPatch"]["expression"])

        dep = next(d for d in docs if d.get("kind") == "Deployment")
        pod = dep["spec"]["template"]["spec"]
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
        c = pod["containers"][0]
        self.assertIn("woodpeckerci/woodpecker-agent:v3.21.0@sha256:", c["image"])
        self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])

        env = {e["name"]: e["value"] for e in c["env"]}
        self.assertEqual(env["WOODPECKER_BACKEND"], "kubernetes")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_NAMESPACE"], "woodpecker-runs")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_STORAGE_CLASS"], "piraeus-replicated-ephemeral")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_STORAGE_RWX"], "false")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_PULL_SECRET_NAMES"], "forgejo-oci-pull,zot-oci-pull")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_SECCTX_NONROOT"], "true")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_SERVICE_ACCOUNT_NAME_ALLOW_FROM_STEP"], "false")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_ALLOW_NATIVE_SECRETS"], "false")
        self.assertIn("@sha256:", env["WOODPECKER_BACKEND_K8S_PERMISSION_INIT_IMAGE"])
        self.assertIn("node-role.kubernetes.io/control-plane", env["WOODPECKER_BACKEND_K8S_POD_AFFINITY"])
        self.assertIn("DoesNotExist", env["WOODPECKER_BACKEND_K8S_POD_AFFINITY"])
        self.assertIn("elastic-wake-priority", env["WOODPECKER_BACKEND_K8S_POD_AFFINITY"])

    def test_endpoints_network_policies_and_monitoring(self):
        route = yq_docs(WOODPECKER_DIR / "httproute.yaml")[0]
        self.assertEqual(route["spec"]["hostnames"], ["ci.apps.jseba.dev"])
        self.assertEqual(
            route["spec"]["parentRefs"][0],
            {"name": "private-workloads", "namespace": "workload-gateway", "sectionName": "woodpecker-https"},
        )

        np_docs = yq_docs(WOODPECKER_DIR / "network-policy.yaml")
        runs_cnp = next(d for d in np_docs if d["metadata"]["name"] == "woodpecker-runs-egress")
        self.assertEqual(runs_cnp["metadata"]["namespace"], "woodpecker-runs")
        cidr_rule = next(r for r in runs_cnp["spec"]["egress"] if "toCIDRSet" in r)
        excepts = set(cidr_rule["toCIDRSet"][0]["except"])
        self.assertTrue({"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"}.issubset(excepts))

        mon_docs = yq_docs(WOODPECKER_DIR / "monitoring.yaml")
        self.assertEqual({d["kind"] for d in mon_docs}, {"ServiceMonitor", "PrometheusRule"})
        for d in mon_docs:
            self.assertEqual(d["metadata"]["labels"]["release"], "prometheus-stack")

    def test_gitops_publisher_agent_and_main_only_boundary(self):
        agent_docs = yq_docs(WOODPECKER_DIR / "agent-gitops-publisher.yaml")
        dep = next(d for d in agent_docs if d.get("kind") == "Deployment")
        pod = dep["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "woodpecker-agent-gitops-publish")
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        c = pod["containers"][0]
        self.assertIn("woodpeckerci/woodpecker-agent:v3.21.0@sha256:", c["image"])
        env = {e["name"]: e["value"] for e in c["env"]}
        self.assertEqual(env["WOODPECKER_AGENT_LABELS"], "platform=linux/amd64,!role=gitops-publisher")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_NAMESPACE"], "woodpecker-gitops-publish")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_STORAGE_CLASS"], "piraeus-replicated-ephemeral")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_STORAGE_RWX"], "false")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_PULL_SECRET_NAMES"], "forgejo-oci-pull,zot-oci-pull")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_SERVICE_ACCOUNT_NAME_ALLOW_FROM_STEP"], "false")

        pol_docs = yq_docs(WOODPECKER_DIR / "gitops-publisher-policy.yaml")
        role = next(d for d in pol_docs if d.get("kind") == "Role")
        self.assertEqual(role["metadata"]["namespace"], "woodpecker-gitops-publish")

        map_doc = next(d for d in pol_docs if d.get("kind") == "MutatingAdmissionPolicy")
        self.assertEqual(map_doc["metadata"]["name"], "woodpecker-gitops-publish-defaults")
        self.assertEqual(
            [m["patchType"] for m in map_doc["spec"]["mutations"]],
            ["ApplyConfiguration", "JSONPatch", "JSONPatch", "JSONPatch"],
        )
        self.assertIn('serviceAccountName: "ecr-publisher"', map_doc["spec"]["mutations"][0]["applyConfiguration"]["expression"])
        self.assertIn("sebalabs-k8s-gitops-publisher", map_doc["spec"]["mutations"][3]["jsonPatch"]["expression"])
        self.assertIn("alias/sebalabs-k8s-gitops-cosign", map_doc["spec"]["mutations"][3]["jsonPatch"]["expression"])

        vap_doc = next(d for d in pol_docs if d.get("kind") == "ValidatingAdmissionPolicy")
        self.assertEqual(vap_doc["metadata"]["name"], "woodpecker-gitops-publish-guardrail")
        exprs = "\n".join(v["expression"] for v in vap_doc["spec"]["validations"])
        self.assertIn("woodpecker-agent-gitops-publish", exprs)
        self.assertIn("ecr-publisher", exprs)
        self.assertIn("CI_PIPELINE_EVENT", exprs)
        self.assertIn("CI_COMMIT_BRANCH", exprs)

        pub_np = next(d for d in pol_docs if d["metadata"]["name"] == "woodpecker-gitops-publish-default-deny")
        self.assertEqual(pub_np["metadata"]["namespace"], "woodpecker-gitops-publish")
        pub_cnp = next(d for d in pol_docs if d["metadata"]["name"] == "woodpecker-gitops-publish-egress")
        self.assertEqual(pub_cnp["metadata"]["namespace"], "woodpecker-gitops-publish")
        cidr_rule = next(r for r in pub_cnp["spec"]["egress"] if "toCIDRSet" in r)
        self.assertTrue({"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"}.issubset(set(cidr_rule["toCIDRSet"][0]["except"])))

    def test_forgejo_oci_pull_secrets_seaweedfs_ca_and_toolchain_apko_spec(self):
        sec_docs = yq_docs(WOODPECKER_DIR / "secrets.yaml")
        pull_es = {
            d["metadata"]["namespace"]: d
            for d in sec_docs
            if d.get("kind") == "ExternalSecret" and d["metadata"]["name"] == "forgejo-oci-pull"
        }
        self.assertEqual(
            set(pull_es.keys()),
            {"woodpecker", "woodpecker-runs", "woodpecker-gitops-publish", "woodpecker-registry-publish"},
        )
        for ns, es in pull_es.items():
            self.assertEqual(es["spec"]["target"]["template"]["type"], "kubernetes.io/dockerconfigjson", ns)

        zot_pull_es = {
            d["metadata"]["namespace"]: d
            for d in sec_docs
            if d.get("kind") == "ExternalSecret" and d["metadata"]["name"] == "zot-oci-pull"
        }
        self.assertEqual(
            set(zot_pull_es.keys()),
            {"woodpecker", "woodpecker-runs", "woodpecker-gitops-publish", "woodpecker-registry-publish"},
        )
        for ns, es in zot_pull_es.items():
            self.assertEqual(es["spec"]["target"]["template"]["type"], "kubernetes.io/dockerconfigjson", ns)

        reader_role = next(
            d for d in sec_docs if d.get("kind") == "Role" and d["metadata"]["name"] == "forgejo-oci-pull-reader"
        )
        self.assertEqual(reader_role["metadata"]["namespace"], "woodpecker")
        secret_rule = next(r for r in reader_role["rules"] if "secrets" in r["resources"])
        self.assertEqual(secret_rule["resourceNames"], ["forgejo-oci-pull"])

        # Push secret must sync ONLY to woodpecker and woodpecker-registry-publish (never woodpecker-runs or gitops-publish).
        push_es = {
            d["metadata"]["namespace"]: d
            for d in sec_docs
            if d.get("kind") == "ExternalSecret" and d["metadata"]["name"] == "forgejo-oci-push"
        }
        self.assertEqual(set(push_es.keys()), {"woodpecker", "woodpecker-registry-publish"})
        for ns, es in push_es.items():
            self.assertEqual(es["spec"]["target"]["template"]["type"], "kubernetes.io/dockerconfigjson", ns)

        push_role = next(
            d for d in sec_docs if d.get("kind") == "Role" and d["metadata"]["name"] == "forgejo-oci-push-reader"
        )
        self.assertEqual(push_role["metadata"]["namespace"], "woodpecker")
        push_secret_rule = next(r for r in push_role["rules"] if "secrets" in r["resources"])
        self.assertEqual(push_secret_rule["resourceNames"], ["forgejo-oci-push"])
        push_rb = next(
            d for d in sec_docs if d.get("kind") == "RoleBinding" and d["metadata"]["name"] == "forgejo-oci-push-reader"
        )
        self.assertEqual(
            push_rb["subjects"],
            [
                {
                    "kind": "ServiceAccount",
                    "name": "eso-forgejo-push-reader",
                    "namespace": "woodpecker-registry-publish",
                }
            ],
        )

        ca_docs = yq_docs(WOODPECKER_DIR / "seaweedfs-ca.yaml")
        self.assertEqual(len(ca_docs), 1)
        self.assertEqual(ca_docs[0]["kind"], "ConfigMap")
        self.assertEqual(ca_docs[0]["metadata"]["namespace"], "woodpecker-runs")
        self.assertIn("BEGIN CERTIFICATE", ca_docs[0]["data"]["ca.crt"])
        self.assertNotIn("PRIVATE KEY", ca_docs[0]["data"]["ca.crt"])

        apko_doc = yq_docs(WOODPECKER_DIR / "toolchain/apko.yaml")[0]
        self.assertEqual(apko_doc["accounts"]["run-as"], 1000)
        self.assertEqual(apko_doc["archs"], ["amd64"])
        pkgs = set(apko_doc["contents"]["packages"])
        for expected_pkg in ("kubectl-1.36", "helm-3", "yq", "jq", "opentofu-1.11", "sops", "age", "oras", "cosign", "aws-cli-2", "gnutar"):
            self.assertIn(expected_pkg, pkgs)

    def test_registry_publisher_agent_and_protected_branch_boundary(self):
        agent_docs = yq_docs(WOODPECKER_DIR / "agent-registry-publisher.yaml")
        dep = next(d for d in agent_docs if d.get("kind") == "Deployment")
        pod = dep["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "woodpecker-agent-registry-publish")
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        c = pod["containers"][0]
        self.assertIn("woodpeckerci/woodpecker-agent:v3.21.0@sha256:", c["image"])
        env = {e["name"]: e["value"] for e in c["env"]}
        self.assertEqual(env["WOODPECKER_AGENT_LABELS"], "platform=linux/amd64,!role=registry-publisher")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_NAMESPACE"], "woodpecker-registry-publish")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_STORAGE_CLASS"], "piraeus-replicated-ephemeral")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_STORAGE_RWX"], "false")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_PULL_SECRET_NAMES"], "forgejo-oci-pull,zot-oci-pull")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_SERVICE_ACCOUNT_NAME_ALLOW_FROM_STEP"], "false")
        self.assertEqual(env["WOODPECKER_BACKEND_K8S_ALLOW_NATIVE_SECRETS"], "false")

        pol_docs = yq_docs(WOODPECKER_DIR / "registry-publisher-policy.yaml")
        role = next(d for d in pol_docs if d.get("kind") == "Role")
        self.assertEqual(role["metadata"]["namespace"], "woodpecker-registry-publish")

        map_doc = next(d for d in pol_docs if d.get("kind") == "MutatingAdmissionPolicy")
        self.assertEqual(map_doc["metadata"]["name"], "woodpecker-registry-publish-defaults")
        self.assertEqual(
            [m["patchType"] for m in map_doc["spec"]["mutations"]],
            ["ApplyConfiguration", "JSONPatch", "JSONPatch", "JSONPatch"],
        )
        push_expr = map_doc["spec"]["mutations"][3]["jsonPatch"]["expression"]
        self.assertIn("CI_STEP_NAME", push_expr)
        self.assertIn("publish-", push_expr)
        self.assertIn("forgejo-oci-push", push_expr)
        self.assertIn("/run/secrets/forgejo-push", push_expr)
        self.assertIn("DOCKER_CONFIG", push_expr)

        vap_doc = next(d for d in pol_docs if d.get("kind") == "ValidatingAdmissionPolicy")
        self.assertEqual(vap_doc["metadata"]["name"], "woodpecker-registry-publish-guardrail")
        exprs = "\n".join(v["expression"] for v in vap_doc["spec"]["validations"])
        self.assertIn("woodpecker-agent-registry-publish", exprs)
        self.assertIn("CI_PIPELINE_EVENT", exprs)
        self.assertIn("CI_COMMIT_BRANCH", exprs)
        self.assertIn("sebalabs/", exprs)
        self.assertIn("forgejo-oci-push", exprs)
        self.assertIn("publish-", exprs)

        pub_np = next(d for d in pol_docs if d["metadata"]["name"] == "woodpecker-registry-publish-default-deny")
        self.assertEqual(pub_np["metadata"]["namespace"], "woodpecker-registry-publish")
        pub_cnp = next(d for d in pol_docs if d["metadata"]["name"] == "woodpecker-registry-publish-egress")
        self.assertEqual(pub_cnp["metadata"]["namespace"], "woodpecker-registry-publish")
        cidr_rule = next(r for r in pub_cnp["spec"]["egress"] if "toCIDRSet" in r)
        self.assertTrue({"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"}.issubset(set(cidr_rule["toCIDRSet"][0]["except"])))

    def test_openbao_secret_bridge_is_hardened_and_network_isolated(self):
        docs = yq_docs(WOODPECKER_DIR / "bridge.yaml")
        sa = next(d for d in docs if d.get("kind") == "ServiceAccount")
        self.assertEqual(sa["metadata"]["name"], "woodpecker-openbao-bridge")
        self.assertIs(sa["automountServiceAccountToken"], False)

        dep = next(d for d in docs if d.get("kind") == "Deployment")
        pod = dep["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "woodpecker-openbao-bridge")
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
        c = pod["containers"][0]
        self.assertIn("git.apps.jseba.dev/sebalabs/woodpecker-openbao-bridge:", c["image"])
        self.assertIn("@sha256:", c["image"])
        self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])
        env = {e["name"]: e["value"] for e in c["env"]}
        self.assertEqual(env["OPENBAO_ADDR"], "https://openbao.apps.jseba.dev:8200")
        self.assertEqual(env["OPENBAO_CI_MOUNT"], "ci")
        self.assertEqual(env["OPENBAO_ROLE"], "woodpecker-openbao-bridge")
        self.assertEqual(env["BRIDGE_ALLOWED_ORGS"], "sebalabs")

        np_docs = yq_docs(WOODPECKER_DIR / "network-policy.yaml")
        bridge_np = next(d for d in np_docs if d["metadata"]["name"] == "woodpecker-openbao-bridge")
        self.assertEqual(bridge_np["spec"]["ingress"][0]["from"][0]["podSelector"]["matchLabels"]["app.kubernetes.io/component"], "server")
        runs_np = next(d for d in np_docs if d["metadata"]["name"] == "woodpecker-runs-default-deny")
        self.assertNotIn("openbao-bridge", json.dumps(runs_np))


if __name__ == "__main__":
    unittest.main()
