"""Validate Forgejo (LAB-128) Kubernetes manifests without live cluster access."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
FORGEJO_DIR = ROOT / "k8s/apps/forgejo"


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


class ForgejoManifestTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("kubectl"), "kubectl not installed")
    def test_kustomize_builds_cleanly_with_zero_private_keys(self):
        res = subprocess.run(
            ["kubectl", "kustomize", str(FORGEJO_DIR)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.strip())
        self.assertNotRegex(res.stdout, r"-----BEGIN ([A-Z0-9 ]+ )?PRIVATE KEY-----")

    def test_namespaces_enforce_psa_restricted(self):
        docs = yq_docs(FORGEJO_DIR / "namespaces.yaml")
        by_name = {d["metadata"]["name"]: d for d in docs}
        self.assertEqual(set(by_name.keys()), {"forgejo", "forgejo-restore"})
        for name, ns in by_name.items():
            labels = ns["metadata"]["labels"]
            self.assertEqual(labels["pod-security.kubernetes.io/enforce"], "restricted", name)
            self.assertEqual(labels["pod-security.kubernetes.io/audit"], "restricted", name)
            self.assertEqual(labels["pod-security.kubernetes.io/warn"], "restricted", name)

    def test_cnpg_postgres_and_s3_backups_follow_platform_invariants(self):
        pg = yq_docs(FORGEJO_DIR / "postgres.yaml")[0]
        self.assertEqual(pg["metadata"]["name"], "forgejo-db")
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
        self.assertEqual(plugin["parameters"]["barmanObjectName"], "forgejo-backups")
        self.assertEqual(plugin["parameters"]["serverName"], "forgejo-db-g1")
        self.assertIn("@sha256:", plugin["parameters"]["sidecarImage"])

        bkp_docs = yq_docs(FORGEJO_DIR / "backup.yaml")
        stores = {d["metadata"]["namespace"]: d for d in bkp_docs if d.get("kind") == "ObjectStore"}
        self.assertEqual(set(stores.keys()), {"forgejo", "forgejo-restore"})
        for ns, expected_role in (
            ("forgejo", "arn:aws:iam::530259686333:role/sebalabs-k8s-forgejo-backup"),
            ("forgejo-restore", "arn:aws:iam::530259686333:role/sebalabs-k8s-forgejo-restore"),
        ):
            st = stores[ns]
            self.assertEqual(
                st["spec"]["configuration"]["destinationPath"],
                "s3://sebalabs-k8s-forgejo-backups-530259686333/postgres",
            )
            self.assertIs(st["spec"]["configuration"]["s3Credentials"]["inheritFromIAMRole"], True)
            env = {e["name"]: e["value"] for e in st["spec"]["instanceSidecarConfiguration"]["env"]}
            self.assertEqual(env["AWS_ROLE_ARN"], expected_role)
            self.assertEqual(env["AWS_WEB_IDENTITY_TOKEN_FILE"], "/projected/aws/token")

        sched = next(d for d in bkp_docs if d.get("kind") == "ScheduledBackup")
        self.assertEqual(sched["spec"]["cluster"]["name"], "forgejo-db")

    def test_workload_is_rootless_psa_restricted_and_configures_sha256_s3_and_oidc(self):
        docs = yq_docs(FORGEJO_DIR / "workload.yaml")
        pvc = next(d for d in docs if d.get("kind") == "PersistentVolumeClaim")
        self.assertEqual(pvc["spec"]["storageClassName"], "piraeus-replicated")

        cm = next(d for d in docs if d.get("kind") == "ConfigMap")
        ini = cm["data"]["app.base.ini"]
        for expected in (
            "DOMAIN = git.apps.jseba.dev",
            "ROOT_URL = https://git.apps.jseba.dev/",
            "SSH_DOMAIN = ssh.git.apps.jseba.dev",
            "SSH_PORT = 22",
            "SSH_LISTEN_PORT = 2222",
            "START_SSH_SERVER = true",
            "SSL_MODE = verify-full",
            "DEFAULT_PRIVATE = private",
            "DEFAULT_OBJECT_FORMAT = sha256",
            "[actions]\nENABLED = false",
            "[mirror]\nENABLED = true",
            "[packages]\nENABLED = true",
            "MINIO_ENDPOINT = seaweedfs-s3.seaweedfs.svc.cluster.local:8333",
            "MINIO_BUCKET = forgejo-storage",
            "MINIO_BUCKET_LOOKUP = path",
            "MINIO_USE_SSL = true",
            "SERVE_DIRECT = false",
            "[metrics]\nENABLED = true",
        ):
            self.assertIn(expected, ini)
        # Do not shadow [storage] with bare per-subsystem STORAGE_TYPE=minio blocks.
        self.assertNotIn("[attachment]\nSTORAGE_TYPE = minio", ini)
        self.assertNotIn("[lfs]\nSTORAGE_TYPE = minio", ini)
        self.assertNotIn("[packages]\nENABLED = true\nSTORAGE_TYPE = minio", ini)

        dep = next(d for d in docs if d.get("kind") == "Deployment")
        pod = dep["spec"]["template"]["spec"]
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["runAsUser"], 1000)
        self.assertEqual(pod["securityContext"]["fsGroup"], 1000)
        self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

        for c in pod["initContainers"] + pod["containers"]:
            self.assertIn("codeberg.org/forgejo/forgejo:17.0.5-rootless@sha256:", c["image"])
            self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])

        init_script = pod["initContainers"][0]["command"][2]
        self.assertIn("environment-to-ini", init_script)
        self.assertIn("--config /etc/forgejo-config/app.base.ini", init_script)
        self.assertIn("--out /tmp/gitea/app.ini.tmp", init_script)
        self.assertIn("https://sso.jseba-auth.dev/application/o/forgejo/.well-known/openid-configuration", init_script)
        self.assertIn('--admin-group "authentik Admins"', init_script)
        self.assertIn("--group-claim-name groups", init_script)

    def test_endpoints_network_policies_and_monitoring(self):
        route = yq_docs(FORGEJO_DIR / "httproute.yaml")[0]
        self.assertEqual(route["spec"]["hostnames"], ["git.apps.jseba.dev"])
        self.assertEqual(
            route["spec"]["parentRefs"][0],
            {"name": "private-workloads", "namespace": "workload-gateway", "sectionName": "forgejo-https"},
        )

        ssh_svc = yq_docs(FORGEJO_DIR / "ssh-service.yaml")[0]
        self.assertEqual(ssh_svc["metadata"]["name"], "forgejo-ssh")
        self.assertEqual(ssh_svc["spec"]["type"], "LoadBalancer")
        self.assertEqual(ssh_svc["spec"]["loadBalancerClass"], "io.cilium/l2-announcer")
        self.assertIs(ssh_svc["spec"]["allocateLoadBalancerNodePorts"], False)
        self.assertEqual(
            ssh_svc["spec"]["loadBalancerSourceRanges"],
            ["172.16.8.29/32", "172.16.0.68/32", "100.64.0.0/10"],
        )
        self.assertEqual(ssh_svc["spec"]["ports"][0]["port"], 22)

        np_docs = yq_docs(FORGEJO_DIR / "network-policy.yaml")
        self.assertEqual(
            {d["kind"] for d in np_docs},
            {"NetworkPolicy", "CiliumNetworkPolicy"},
        )

        mon_docs = yq_docs(FORGEJO_DIR / "monitoring.yaml")
        self.assertEqual({d["kind"] for d in mon_docs}, {"ServiceMonitor", "PrometheusRule"})
        for d in mon_docs:
            self.assertEqual(d["metadata"]["labels"]["release"], "prometheus-stack")


if __name__ == "__main__":
    unittest.main()
