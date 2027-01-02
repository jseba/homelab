"""Validate SeaweedFS foundation manifests without live cluster access."""
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
SEAWEEDFS_DIR = ROOT / "k8s/apps/seaweedfs"


def yq(expr: str, path: Path) -> str:
    res = subprocess.run(
        ["yq", expr, str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return res.stdout.strip()


class SeaweedfsFoundationManifestTests(unittest.TestCase):
    def test_postgres_cluster_invariants(self):
        pg = SEAWEEDFS_DIR / "postgres.yaml"
        self.assertEqual(yq(".kind", pg), "Cluster")
        self.assertEqual(yq(".metadata.name", pg), "seaweedfs-db")
        self.assertEqual(yq(".metadata.namespace", pg), "seaweedfs")
        self.assertEqual(yq(".spec.instances", pg), "3")
        self.assertEqual(yq(".spec.storage.storageClass", pg), "piraeus-local-flash")
        self.assertEqual(yq(".spec.affinity.podAntiAffinityType", pg), "required")
        self.assertEqual(yq(".spec.enableSuperuserAccess", pg), "false")
        self.assertIn("@sha256:", yq(".spec.imageName", pg))
        self.assertEqual(yq(".spec.postgresql.parameters.ssl_min_protocol_version", pg), "TLSv1.3")
        self.assertIn("hostnossl all all all reject", yq(".spec.postgresql.pg_hba[0]", pg))
        self.assertEqual(yq(".spec.plugins[0].name", pg), "barman-cloud.cloudnative-pg.io")
        self.assertEqual(yq(".spec.plugins[0].parameters.barmanObjectName", pg), "seaweedfs-backups")
        self.assertEqual(yq(".spec.plugins[0].parameters.serverName", pg), "seaweedfs-db-g2")
        self.assertIn("@sha256:", yq(".spec.plugins[0].parameters.sidecarImage", pg))

    def test_postgres_backup_and_network_manifests(self):
        bkp = SEAWEEDFS_DIR / "backup.yaml"
        self.assertEqual(
            yq('select(.kind == "ObjectStore") | .spec.configuration.destinationPath', bkp),
            "s3://sebalabs-k8s-seaweedfs-backups-530259686333/postgres",
        )
        self.assertEqual(
            yq('select(.kind == "ObjectStore") | .spec.configuration.s3Credentials.inheritFromIAMRole', bkp),
            "true",
        )
        self.assertEqual(
            yq('select(.kind == "ScheduledBackup") | .spec.cluster.name', bkp),
            "seaweedfs-db",
        )

        net = SEAWEEDFS_DIR / "postgres-network.yaml"
        self.assertEqual(
            yq('select(.metadata.name == "seaweedfs-postgres-ingress") | .spec.ingress[0].ports[0].port', net),
            "5432",
        )
        self.assertEqual(
            yq('select(.metadata.name == "seaweedfs-postgres-metrics") | .spec.ingress[0].ports[0].port', net),
            "9187",
        )
        self.assertEqual(
            yq('select(.kind == "PodMonitor") | .metadata.labels.release', net),
            "prometheus-stack",
        )

    def test_internal_tls_hierarchy_and_sans(self):
        tls = SEAWEEDFS_DIR / "tls.yaml"
        self.assertEqual(
            yq('select(.kind == "Certificate" and .metadata.name == "seaweedfs-ca") | .spec.isCA', tls),
            "true",
        )
        sans = yq(
            'select(.kind == "Certificate" and .metadata.name == "seaweedfs-s3-tls") | .spec.dnsNames | join(",")',
            tls,
        )
        for expected in (
            "seaweedfs-s3",
            "seaweedfs-s3.seaweedfs",
            "seaweedfs-s3.seaweedfs.svc",
            "seaweedfs-s3.seaweedfs.svc.cluster.local",
        ):
            self.assertIn(expected, sans.split(","))

    def test_openbao_secrets_and_trust_bundle(self):
        sec = SEAWEEDFS_DIR / "secrets.yaml"
        self.assertEqual(
            yq('select(.kind == "ServiceAccount") | .automountServiceAccountToken', sec),
            "false",
        )
        self.assertEqual(
            yq('select(.kind == "SecretStore") | .spec.provider.vault.auth.kubernetes.role', sec),
            "eso-openbao-seaweedfs",
        )
        self.assertEqual(
            yq('select(.kind == "SecretStore") | .spec.provider.vault.server', sec),
            "https://openbao.apps.jseba.dev:8200",
        )
        self.assertEqual(
            yq('select(.kind == "SecretStore") | .spec.provider.vault.caProvider // "none"', sec),
            "none",
        )
        tpl = yq('select(.kind == "ExternalSecret") | .spec.target.template.data["s3.json"]', sec)
        for identity in (
            '"name": "admin"',
            '"name": "backups"',
            '"name": "observability"',
            '"name": "forgejo"',
            '"name": "woodpecker"',
            '"name": "zot"',
        ):
            self.assertIn(identity, tpl)
        for scoped_action in (
            '"Read:forgejo-storage"',
            '"Write:forgejo-storage"',
            '"List:forgejo-storage"',
            '"Tagging:forgejo-storage"',
            '"Read:woodpecker-cache"',
            '"Write:woodpecker-cache"',
            '"List:woodpecker-cache"',
            '"Tagging:woodpecker-cache"',
            '"Read:zot-storage"',
            '"Write:zot-storage"',
            '"List:zot-storage"',
            '"Tagging:zot-storage"',
        ):
            self.assertIn(scoped_action, tpl)

        zot_ak_ref = yq(
            'select(.kind == "ExternalSecret") | .spec.data[] | select(.secretKey == "zot_access_key") | .remoteRef.key + ":" + .remoteRef.property',
            sec,
        )
        zot_sk_ref = yq(
            'select(.kind == "ExternalSecret") | .spec.data[] | select(.secretKey == "zot_secret_key") | .remoteRef.key + ":" + .remoteRef.property',
            sec,
        )
        self.assertEqual(zot_ak_ref, "services/zot/s3:access_key")
        self.assertEqual(zot_sk_ref, "services/zot/s3:secret_key")

        ns_text = (SEAWEEDFS_DIR / "namespace.yaml").read_text(encoding="utf-8")
        self.assertIn("/srv/k8s-hdd-01/seaweedfs", ns_text)
        self.assertIn("khdd01", ns_text)
