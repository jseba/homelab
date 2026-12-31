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
        self.assertIn("--group-claim-name groups", init_script)
        self.assertIn("--required-claim-name groups", init_script)
        self.assertIn("--required-claim-value forgejo-users", init_script)
        self.assertIn('--admin-group "forgejo-admins"', init_script)
        self.assertIn(
            """--group-team-map '{"forgejo-sebalabs-owners":{"sebalabs":["Owners"]},"forgejo-sebalabs-maintainers":{"sebalabs":["maintainers"]},"platform-admins":{"sebalabs":["platform-admins"]}}'""",
            init_script,
        )
        self.assertIn("--group-team-map-removal", init_script)
        self.assertNotIn("authentik Admins", init_script)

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
        prom_rule = next(d for d in mon_docs if d.get("kind") == "PrometheusRule")
        alert_names = {r["alert"] for r in prom_rule["spec"]["groups"][0]["rules"]}
        self.assertTrue(
            {
                "ForgejoDown",
                "ForgejoPostgresNotReady",
                "ForgejoPostgresArchiveFailing",
                "ForgejoGitBackupFailed",
                "ForgejoGitBackupStale",
            }.issubset(alert_names)
        )

    def test_encrypted_git_backup_cronjob_and_postgres_restore_template(self):
        secret_docs = yq_docs(FORGEJO_DIR / "secrets.yaml")
        ext_names = {d["metadata"]["name"] for d in secret_docs if d.get("kind") == "ExternalSecret"}
        self.assertIn("forgejo-backup-recipients", ext_names)

        backup_docs = yq_docs(FORGEJO_DIR / "git-backup.yaml")
        self.assertEqual(
            {d["kind"] for d in backup_docs},
            {"ServiceAccount", "CronJob", "NetworkPolicy", "CiliumNetworkPolicy"},
        )
        sa = next(d for d in backup_docs if d.get("kind") == "ServiceAccount")
        self.assertEqual(sa["metadata"]["name"], "forgejo-git-backup")
        self.assertIs(sa["automountServiceAccountToken"], False)

        cj = next(d for d in backup_docs if d.get("kind") == "CronJob")
        self.assertEqual(cj["metadata"]["name"], "forgejo-git-backup")
        pod = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        pod_labels = cj["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
        # Must not match forgejo-postgres-ingress selector (app.kubernetes.io/name: forgejo).
        self.assertNotEqual(pod_labels["app.kubernetes.io/name"], "forgejo")
        self.assertEqual(pod["serviceAccountName"], "forgejo-git-backup")
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["runAsUser"], 1000)
        self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")

        # Co-scheduled on Forgejo pod node with container-level read-only mount (PVC-level
        # readOnly is omitted so LINSTOR CSI can co-mount the active ext4 DRBD device).
        aff = pod["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"][0]
        self.assertEqual(aff["labelSelector"]["matchLabels"]["app.kubernetes.io/name"], "forgejo")
        pvc_vol = next(v for v in pod["volumes"] if v["name"] == "forgejo-data")
        self.assertFalse(pvc_vol["persistentVolumeClaim"].get("readOnly", False))

        # Both Forgejo and forgejo-git-backup must pin the exact same SELinux MCS level
        # so concurrent PVC co-mounts never relabel forgejo-data out from under Forgejo.
        forgejo_dep = next(
            d for d in yq_docs(FORGEJO_DIR / "workload.yaml") if d.get("kind") == "Deployment"
        )
        forgejo_selinux = forgejo_dep["spec"]["template"]["spec"]["securityContext"]["seLinuxOptions"]
        backup_selinux = pod["securityContext"]["seLinuxOptions"]
        self.assertEqual(forgejo_selinux["level"], "s0:c710,c810")
        self.assertEqual(backup_selinux["level"], forgejo_selinux["level"])

        # All 3 privilege-separated stages pinned by digest and PSA restricted.
        containers = {c["name"]: c for c in pod["initContainers"] + pod["containers"]}
        self.assertEqual(set(containers.keys()), {"snapshot-git", "encrypt-age", "upload-s3"})
        snap_data_mount = next(
            m for m in containers["snapshot-git"]["volumeMounts"] if m["name"] == "forgejo-data"
        )
        self.assertIs(snap_data_mount["readOnly"], True)
        for name, c in containers.items():
            self.assertIn("@sha256:", c["image"], name)
            self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False, name)
            self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True, name)
            self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"], name)

        # Privilege separation: only snapshot-git sees PVC, only encrypt-age sees recipients,
        # only upload-s3 sees AWS IRSA token.
        self.assertNotIn("aws-token", {m["name"] for m in containers["snapshot-git"]["volumeMounts"]})
        self.assertNotIn("forgejo-data", {m["name"] for m in containers["encrypt-age"]["volumeMounts"]})
        self.assertNotIn("aws-token", {m["name"] for m in containers["encrypt-age"]["volumeMounts"]})
        self.assertNotIn("forgejo-data", {m["name"] for m in containers["upload-s3"]["volumeMounts"]})
        self.assertIn("aws-token", {m["name"] for m in containers["upload-s3"]["volumeMounts"]})
        self.assertIn("rm -f /work/forgejo-repos.tar.gz", containers["encrypt-age"]["command"][2])
        upload_env = {e["name"]: e["value"] for e in containers["upload-s3"]["env"]}
        self.assertEqual(
            upload_env["AWS_ROLE_ARN"],
            "arn:aws:iam::530259686333:role/sebalabs-k8s-forgejo-git-backup",
        )

        # On-demand postgres-restore template excluded from kustomization.yaml.
        kust = yq_docs(FORGEJO_DIR / "kustomization.yaml")[0]
        self.assertIn("git-backup.yaml", kust["resources"])
        self.assertNotIn("postgres-restore.yaml", kust["resources"])

        pg_restore = yq_docs(FORGEJO_DIR / "postgres-restore.yaml")[0]
        self.assertEqual(pg_restore["metadata"]["name"], "forgejo-db-restore")
        self.assertEqual(pg_restore["metadata"]["namespace"], "forgejo-restore")
        self.assertEqual(pg_restore["spec"]["storage"]["storageClass"], "piraeus-local-flash")
        self.assertEqual(pg_restore["spec"]["bootstrap"]["recovery"]["source"], "forgejo-db")
        self.assertEqual(
            pg_restore["spec"]["externalClusters"][0]["plugin"]["parameters"]["barmanObjectName"],
            "forgejo-backups",
        )
        self.assertEqual(
            pg_restore["spec"]["externalClusters"][0]["plugin"]["parameters"]["serverName"],
            "forgejo-db-g1",
        )
        self.assertEqual(
            pg_restore["spec"]["projectedVolumeTemplate"]["sources"][0]["serviceAccountToken"]["audience"],
            "sts.amazonaws.com",
        )


if __name__ == "__main__":
    unittest.main()
