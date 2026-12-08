# Deploy dedicated PostgreSQL and verify off-cluster backups

Status: resolved
Type: task
Linear: [LAB-8](https://linear.app/sebalabs/issue/LAB-8/deploy-dedicated-postgresql-and-verify-off-cluster-backups)
Blocked by: 03

Provision a PostgreSQL database in Kosmos with CloudNativePG, separately from the Authentik Helm chart. Reuse a compatible operator if present. Otherwise install a pinned compatible CNPG operator and required CRDs, and the pinned Barman plugin if chosen for backups. Declare the cluster and backup policy in repo-managed manifests.

- Use a supported pinned PostgreSQL major and minor, UTF-8, a dedicated app database and non-superuser owner, generated app credentials and the primary `-rw` Service. Use direct connections, hostname-verifying database TLS and the CNPG CA, and restrict database access to intended workloads.
- Use the validated RWO StorageClass. For `local-path-ssd`, spread database replicas across three SSD workers and document failover, retained PVC handling and rebuild. Confirm capacity and topology before claiming database availability.
- Acceptance: operator and all intended instances Ready, PVCs bound on intended nodes, and an authenticated application-role connection with TLS succeeds. Verify an off-cluster backup and WAL archival if using Barman, with an isolated sample recovery before handoff. Record service FQDN, Secret/key references, CA reference, and backup/recovery commands.

[Authentik CloudNativePG guide](https://docs.goauthentik.io/install-config/cloudnative-pg/) · [Barman backup configuration](https://cloudnative-pg.io/plugin-barman-cloud/docs/usage/)

## Answer

Deployed and verified on December 8, 2026 Pacific. CloudNativePG 1.30.2 and Barman Cloud 0.16.0 are Ready in `cnpg-system`. The Authentik database runs PostgreSQL 17.12 with two asynchronous streaming replicas. The [database runbook](../../../omni/authentik/README.md#deploy-postgresql-and-enable-archiving) records the image pins, connection settings, backup commands, failover, and node-affine volume recovery.

| Instance | SSD worker | Initial role |
| --- | --- | --- |
| `authentik-db-1` | `talos-h5q-d7w` | Primary |
| `authentik-db-2` | `talos-ckb-axc` | Replica |
| `authentik-db-3` | `talos-nr3-a2u` | Replica |

All three 20 GiB `local-path-ssd` claims are Bound and matched their pod's node affinity. At deployment, each selected worker reported about 1,275 GiB free on the dedicated local filesystem. The application-role check connected directly using `verify-full` and reported TLS 1.3, UTF-8, and the non-superuser `authentik` role. PostgreSQL rejected a plaintext connection from an admitted pod. A pod without the allowed label received no connection.

| Authentik handoff | Value |
| --- | --- |
| PostgreSQL service | `authentik-db-rw.authentik.svc.cluster.local:5432` |
| Database and owner | `authentik` |
| Credential references | `authentik/authentik-db-app`, keys `username` and `password` |
| CA reference | `authentik/authentik-db-ca`, mount only `ca.crt` |
| Backup destination | `gs://kosmos-a-authentik-backups-194267936710/postgres/authentik-db` |
| Completed base backup | `20261208T182957`, Kubernetes Backup `authentik-db-retry-2pq9h`. The GCS directory contains `backup.info` and `data.tar.gz`. |
| Backup policy | Continuous WAL archiving, base backup daily at 03:20 UTC, and Barman recovery window of 30 days |
| Restore point | `lab8_623752806a_wal`, archived segment `wals/0000000100000000/000000010000000000000009.gz` |

The first backup attempts exposed two GCS requirements. Object versioning lets Barman replace backup metadata while the older generation stays protected by seven-day retention. The dedicated writer role now also permits multipart create and abort. Each change was planned and applied in place through the authoritative encrypted foundation state. The final cloud plan reported no changes.

The isolated restore used the original base backup plus archived WAL. A TLS query returned both the base row and the row committed after the backup. The recorded database-only drill took **66 seconds** from Cluster creation to the successful query. The named WAL segment was visible in GCS **2 seconds** after the forced switch sequence started. That observation measures the drill, while routine WAL shipping follows the five-minute archive timeout and upload lag.

Both disposable restore clusters and their local backing directories were reclaimed. The source test schema and client Jobs were removed, and the source PostgreSQL cluster continued archiving WAL. The earlier failed backup records remain as execution history.
