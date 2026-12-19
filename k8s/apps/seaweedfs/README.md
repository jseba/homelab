# SeaweedFS foundation on `kosmos-a`

This directory defines the Kubernetes prerequisites for SeaweedFS (`LAB-81` and `LAB-87`):

- [`namespace.yaml`](namespace.yaml): `seaweedfs` namespace (privileged PSA enforce solely for the Volume Server's `hostPath` mount at `/srv/k8s-hdd-01/seaweedfs` on `khdd01`, with restricted audit).
- [`postgres.yaml`](postgres.yaml): 3-instance HA CloudNativePG PostgreSQL 17.12 cluster (`seaweedfs-db`) on `piraeus-local-flash` across three distinct always-on flash hosts, matching `authentik-db` and `nautobot-db`. Enforces TLSv1.3 (`hostnossl` rejected), `UTF8`, `enableSuperuserAccess: false`, PDB, and Barman Cloud WAL archiving (`barman-cloud.cloudnative-pg.io`, `serverName: seaweedfs-db-g2`) via keyless GCP Workload Identity Federation. Because `kosmos-a-seaweedfs-backups-194267936710` enforces a 7-day retention policy (`prevent_destroy = true`), increment `serverName` (`seaweedfs-db-g2` → `seaweedfs-db-g3`) before any clean-slate `initdb` rebuild so fresh timeline-1 WAL segments never collide with retained objects.
- [`backup.yaml`](backup.yaml): Public WIF external-account ADC Secret (`seaweedfs-backup-adc`), `ObjectStore/seaweedfs-backups` (`gs://kosmos-a-seaweedfs-backups-194267936710/postgres`, 30d retention), and daily `ScheduledBackup/seaweedfs-daily` (`03:50 UTC`).
- [`postgres-network.yaml`](postgres-network.yaml): NetworkPolicies limiting port `5432` to CNPG replication, SeaweedFS Filer pods, and disposable check jobs; port `8000` to `cnpg-system`; port `9187` to `monitoring/prometheus-stack-prometheus`, plus the `seaweedfs-postgres` `PodMonitor`.
- [`tls.yaml`](tls.yaml): Dedicated `cert-manager` internal CA (`seaweedfs-ca`, RSA-4096) and auto-renewed leaf serving certificate (`seaweedfs-s3-tls`, 90d duration / 30d renewal) for `seaweedfs-s3.seaweedfs.svc(.cluster.local)`.
- [`secrets.yaml`](secrets.yaml): OpenBao `SecretStore` (`role: eso-openbao-seaweedfs`, trusting `openbao-ca` distributed automatically by `trust-manager` via [`Bundle/openbao-ca`](../../bootstrap/secrets/openbao-trust.yaml) because [`namespace.yaml`](namespace.yaml) carries `k8s.jseba.dev/openbao-ca: "true"`) and `ExternalSecret/seaweedfs-s3-config` rendering SeaweedFS `s3.json` for `admin`, `backups`, and `observability` identities from `kv/services/seaweedfs/s3`.

## Prerequisites (OpenTofu)

1. **`tofu/openbao`**: Manages `eso-openbao-seaweedfs` Kubernetes auth role and read-only policy on `kv/data/services/seaweedfs/s3` (`tofu/openbao/policies.tf`). Publish credentials to `kv/services/seaweedfs/s3` via `openbao-publisher` with `-cas=0`.
2. **`tofu/gcp`**: Manages `kosmos-a-seaweedfs-backups-194267936710`, custom roles (`kosmosSeaweedfsBackupWriter`, `kosmosSeaweedfsBackupReader`), and WIF subjects (`seaweedfs:seaweedfs-db`, `seaweedfs-restore:seaweedfs-db-restore`) in `tofu/gcp/seaweedfs.tf` and `tofu/gcp/federation.tf`.

## Deploy foundation

Apply `Secret/seaweedfs-backup-adc` and `ObjectStore/seaweedfs-backups` before `postgres.yaml`, then apply `ScheduledBackup/seaweedfs-daily` once `cluster/seaweedfs-db` reports the Barman plugin active:

```sh
k() { kubectl --context sebalabs-kosmos-a "$@"; }

k apply --server-side -f k8s/apps/seaweedfs/namespace.yaml
k apply --server-side -f k8s/apps/seaweedfs/secrets.yaml
yq 'select(.kind != "ScheduledBackup")' k8s/apps/seaweedfs/backup.yaml | k apply --server-side -f -
k apply --server-side \
  -f k8s/apps/seaweedfs/postgres.yaml \
  -f k8s/apps/seaweedfs/postgres-network.yaml \
  -f k8s/apps/seaweedfs/tls.yaml

k -n seaweedfs wait --for=condition=Ready cluster/seaweedfs-db --timeout=300s
k -n seaweedfs wait --for=condition=ContinuousArchiving cluster/seaweedfs-db --timeout=300s
yq 'select(.kind == "ScheduledBackup")' k8s/apps/seaweedfs/backup.yaml | k apply --server-side -f -
k -n seaweedfs wait --for=condition=LastBackupSucceeded cluster/seaweedfs-db --timeout=180s

k -n seaweedfs wait --for=condition=Ready certificate/seaweedfs-ca --timeout=120s
k -n seaweedfs wait --for=condition=Ready certificate/seaweedfs-s3-tls --timeout=120s
k -n seaweedfs wait --for=condition=Ready secretstore/openbao --timeout=120s
k -n seaweedfs wait --for=condition=Ready externalsecret/seaweedfs-s3-config --timeout=120s
```
