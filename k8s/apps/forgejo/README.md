# Forgejo on `kosmos-a`

Self-hosted SHA-256 Git forge and OCI/package registry (`ADR 0003`, `LAB-128`), reconciled by Argo CD (`AppProject/core-services`) from AWS ECR `sebalabs/gitops-manifests`.

## Architecture

- **Database ([postgres.yaml](postgres.yaml), [backup.yaml](backup.yaml))**: 3-instance HA CloudNativePG PostgreSQL `17.12` cluster (`forgejo-db`) on `piraeus-local-flash` across three distinct always-on flash hosts, enforcing `TLSv1.3` (`hostnossl` rejected), PDB, `enableSuperuserAccess: false`, and keyless AWS IRSA Barman Cloud WAL archiving + daily `ScheduledBackup` (`04:10 UTC`, 30d retention) to `s3://sebalabs-k8s-forgejo-backups-530259686333/postgres` (`serverName: forgejo-db-g1`).
- **Application ([workload.yaml](workload.yaml))**: Digest-pinned rootless `codeberg.org/forgejo/forgejo:17.0.5-rootless` running under `PSA restricted` (`UID/GID 1000`, `readOnlyRootFilesystem: true`, `RuntimeDefault` seccomp, `automountServiceAccountToken: false`). Bare Git repositories live on HA `piraeus-replicated` flash (`forgejo-data`, `50Gi`), while Git LFS, attachments, avatars, and OCI/package registry blobs offload to in-cluster SeaweedFS S3 (`seaweedfs-s3.seaweedfs.svc.cluster.local:8333`, bucket `forgejo-storage`) over internal TLS trusting [seaweedfs-ca.yaml](seaweedfs-ca.yaml).
- **Declarative Bootstrap**: `init-bootstrap` combines the system public CA bundle with `seaweedfs-ca`, renders `app.ini` (`0600`) from `ConfigMap/forgejo-app-ini` + mounted ESO secrets (`forgejo-app-secrets`, `forgejo-s3-secrets`, `forgejo-oidc-secret`, `forgejo-db-app`), runs `forgejo migrate`, reconciles the break-glass local admin `forgejo-admin`, and configures the Authentik OIDC auth source (`authentik`, `kosmos-forgejo`, `--group-claim-name groups`, `--admin-group "authentik Admins"`). Built-in Forgejo Actions are disabled (`[actions] ENABLED = false`), new repositories default to private `object-format=sha256`, and push-mirroring is enabled.
- **Endpoints & Network Policy ([httproute.yaml](httproute.yaml), [ssh-service.yaml](ssh-service.yaml), [network-policy.yaml](network-policy.yaml))**:
  - HTTPS Web UI, Git-over-HTTPS, and OCI/package registry: `https://git.apps.jseba.dev` via `Gateway/private-workloads` (`172.16.80.17:443`).
  - Git-over-SSH: `ssh://git@ssh.git.apps.jseba.dev:22` via dedicated Cilium L2 LoadBalancer `Service/forgejo-ssh` (`172.16.80.19:22` → `2222`, `allocateLoadBalancerNodePorts: false`, `loadBalancerSourceRanges` pinned to trusted LAN/Tailscale sources).
- **Observability ([monitoring.yaml](monitoring.yaml), [postgres-network.yaml](postgres-network.yaml))**: Prometheus `ServiceMonitor/forgejo` (`/metrics`), `PodMonitor/forgejo-postgres`, and `PrometheusRule/forgejo` alerts in `monitoring`.

## Clean-Slate Rebuild Notes

- **Barman `serverName` generation**: Before any clean-slate `initdb` rebuild of `forgejo-db`, increment `serverName` (`forgejo-db-g1` → `forgejo-db-g2`) in [postgres.yaml](postgres.yaml) so fresh timeline-1 WAL segments never collide with versioned objects retained in `s3://sebalabs-k8s-forgejo-backups-530259686333/postgres`.
- **SeaweedFS CA refresh**: If `seaweedfs/seaweedfs-ca-tls` is regenerated during a clean-slate SeaweedFS rebuild, refresh the public `ca.crt` PEM in [seaweedfs-ca.yaml](seaweedfs-ca.yaml).
