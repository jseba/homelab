# Kubernetes Manifests and Day-2 Runbooks (`k8s/`)

This directory holds the declarative Kubernetes configuration for the bare-metal openSUSE Leap Micro 6.2 + upstream `kubeadm` cluster (`k8s.int.jseba.dev` / `172.16.80.16:6443`). It is packaged as a single-layer OCI artifact (`oci://us-central1-docker.pkg.dev/project-1ddac4e9-eb29-4bf1-b5b/kosmos-gitops/homelab-manifests`) by [`.github/workflows/publish-gitops-oci.yml`](../.github/workflows/publish-gitops-oci.yml).

See [ADR 0001](../docs/adr/0001-leap-micro-upstream-kubernetes.md) for the architecture decision record and [`ansible/KUBERNETES.md`](../ansible/KUBERNETES.md) for bare-metal Leap Micro 6.2, `kubeadm`, `etcd`, and host-storage operations.

## Ownership Boundary (Layer-0 Flux vs. Layer-1 Argo CD)

To eliminate circular self-management, reconciliation is strictly split into two layers:

- **`k8s/bootstrap/` (Layer-0 — permanently reconciled by Flux)**:
  - `flux-system/` & `waves/`: Flux `OCIRepository/homelab-manifests` and ordered dependency waves (`bootstrap-secrets-tls-operators` -> `bootstrap-trust-manager` -> `bootstrap-secrets-tls` -> `bootstrap-piraeus-operator` -> `bootstrap-piraeus` -> `bootstrap-core-runtime` -> `bootstrap-operators` -> `bootstrap-operators-argocd`). Applying `k8s/bootstrap/waves/` from scratch converges every wave in dependency order automatically.
  - `cilium/`: Cilium CNI (`kubeProxyReplacement: true`, `k8s.int.jseba.dev:6443`, VLAN 240 bypass) and Gateway API CRD renderer.
  - `secrets/`: External Secrets Operator, `cert-manager`, `trust-manager`, `google-cas-issuer`, OpenBao (`piraeus-replicated`), and GCP WIF bootstrap stores.
  - `piraeus/`: Piraeus/LINSTOR operator (`leap-micro-storage`, `flash-lvm-thin`, `k8s-ssd-01`, `elastic-diskless` with `AutoplaceTarget=false`), VLAN 240 `storage` interface reconciler, and unified `piraeus-replicated` (`Immediate`) / `piraeus-local-flash` (`WaitForFirstConsumer`) StorageClasses.
  - `workload-endpoints/`: Shared private LAN Gateway (`172.16.80.17`), Cilium L2 announcement policy, ACME issuers, and ExternalDNS.
  - `cnpg/`: CloudNativePG operator and Barman Cloud plugin.
  - `kured/`: Transactional reboot daemon (`--start-time=03:00 --end-time=05:00 --time-zone=UTC --concurrency=1 --drain-grace-period=120`).
  - `kube-rbac/`: OIDC admin/viewer `ClusterRoleBinding`s (`oidc:josh_admin`, etc.).
  - `argocd/`: Argo CD installation, `core-services` `AppProject`, and root `Application` definitions pointing solely at `k8s/apps/*`.
- **`k8s/apps/` (Layer-1 — reconciled by Argo CD)**:
  - `logging/`: VictoriaLogs (`piraeus-replicated`) and Vector DaemonSet (`spc_t` SELinux label, fail-closed `ValidatingAdmissionPolicy` in `vector-admission.yaml`).
  - `monitoring/`: `kube-prometheus-stack` (`piraeus-replicated`, direct `etcd`/`kube-scheduler`/`kube-controller-manager` `ScrapeConfig`s, elastic-aware LINSTOR alerts, `etcd` `wal_fsync` alerts).
  - `authentik/`, `nautobot/`, `seaweedfs/`: Stateful platform services using `piraeus-local-flash` (`-g2` CNPG Barman backup generations) and host-native ZFS mounts on `khdd01` (`/srv/k8s-hdd-01/seaweedfs`).
  - `cluster-autoscaler/`: Upstream `cluster-autoscaler` (`v1.36.2`, `--expander=priority`) paired with `idrac-externalgrpc` for guarded elastic R640 power management (`kew01`–`kew03`).

## Day-2 Operational Runbooks

### 1. Cluster Authentication (`k8s-oidc` vs. `k8s-admin`)

- **Routine operator access**: use the Authentik OIDC kubeconfig context (`kubectl --context k8s-oidc ...`), which authenticates via `kubelogin` against `https://sso.jseba-auth.dev/application/o/kubernetes/` (`client-id: k8s-oidc-kubectl`). The control-plane nodes trust the issuer CA via `/etc/kubernetes/pki/oidc-ca-bundle.pem` (`container_file_t`), managed declaratively by `ansible/kubeadm-cluster.yml`.
- **Break-glass access**: when Authentik or external DNS/TLS is unavailable, fall back to `kubectl --context k8s-admin ...` (backed by the cluster admin client certificate). Never share or commit kubeconfigs.

### 2. Publishing and Reconciling Manifest Changes

Merges touching `k8s/**` on `main` trigger [`.github/workflows/publish-gitops-oci.yml`](../.github/workflows/publish-gitops-oci.yml), which verifies zero plaintext private keys exist under `k8s/`, packs `k8s/` deterministically, and pushes `homelab-manifests:sha-<12>,main` to GAR via keyless WIF.

To force immediate reconciliation after a push:

```sh
# Layer-0 (Flux)
kubectl --context k8s-oidc -n flux-system annotate ocirepository homelab-manifests \
  reconcile.fluxframework.org/requestedAt="$(date -u +%Y-%m-%dT%H:%M:%SZ)" --overwrite
kubectl --context k8s-oidc -n flux-system get kustomizations

# Layer-1 (Argo CD)
kubectl --context k8s-oidc -n argocd annotate app <app-name> \
  argocd.argoproj.io/refresh=hard --overwrite
kubectl --context k8s-oidc -n argocd get applications
```

### 3. Piraeus / LINSTOR Block Storage

- **`piraeus-replicated`** (`autoPlace: 2`, `allowRemoteVolumeAccess: true`, `volumeBindingMode: Immediate`): places 2 diskful replicas across the always-on `lvm-thin-flash` pool (`kcp01`–`kcp03`, `kssd01`) and attaches disklessly over VLAN 240 (`192.168.240.0/28`) on any node, including scale-from-zero elastic workers.
- **`piraeus-local-flash`** (`autoPlace: 1`, `allowRemoteVolumeAccess: false`, `volumeBindingMode: WaitForFirstConsumer`): local flash for multi-replica stateful workloads with native replication (CloudNativePG `-g2` clusters).
- **Elastic node safety**: `LinstorSatelliteConfiguration/elastic-diskless` sets `DrbdOptions/AutoEvictAfterTime=2` on `k8s.jseba.dev/elastic=true` so LINSTOR automatically migrates any stray quorum tiebreaker off a powered-off elastic host within 2 minutes while keeping on-demand diskless CSI attachments and VLAN 240 `storage` interfaces intact across sleep/wake cycles (`deletionPolicy: Retain`).

Routine health checks:

```sh
kubectl --context k8s-oidc get linstorsatellites
kubectl --context k8s-oidc -n piraeus-datastore exec deploy/linstor-controller -- linstor node list
kubectl --context k8s-oidc -n piraeus-datastore exec deploy/linstor-controller -- linstor resource list
```

### 4. Elastic Power-Autoscaling (`cluster-autoscaler` + `idrac-externalgrpc`)

The three elastic R640 workers (`kew01` `U11`, `kew02` `U13`, `kew03` `U15`) scale `0 <-> 1` individually via `idrac-externalgrpc` (`services/idrac-externalgrpc/`):

- **Thermal wake priority (`--expander=priority`)**:
  1. `kew02` (`U13`, priority `30`) — wakes first; thermally isolated from the 6×20 TB spinning HDDs at `U9-10`.
  2. `kew03` (`U15`, priority `20`) — wakes second.
  3. `kew01` (`U11`, priority `10`) — wakes last; directly above `khdd01` (`U9-10`).
- **Hysteresis & drain safety**: `--max-node-provision-time=10m`, `--scale-down-unneeded-time=30m`, `--scale-down-delay-after-add=30m`, `--daemonset-eviction-for-occupied-nodes=false`, `--daemonset-eviction-for-empty-nodes=false`. Keeping CNI/CSI DaemonSets alive during drain ensures stateful pods unmount Piraeus/DRBD volumes cleanly before Redfish `GracefulShutdown`.
- **Hardware guards**: every Redfish power write verifies `System.Embedded.1`, `UUID`, `Model`, `BootSourceOverrideEnabled == "Disabled"`, and zero active/scheduled `JID_*` iDRAC jobs. Shutdown issues solely `GracefulShutdown` (never `ForceOff`) and waits asynchronously for `PowerState == "Off"` before deleting the `Node` object.
- **Weekly maintenance wake**: `CronJob/elastic-wake-kew02` (`04:00 UTC`), `elastic-wake-kew03` (`04:30 UTC`), and `elastic-wake-kew01` (`05:00 UTC`) on Sundays wake each elastic worker for 20 minutes (`activeDeadlineSeconds: 1200`) to refresh kubelet certificates and accept `ansible/elastic-maintenance.yml` transactional OS patches before scaling back to `0`.

Operational checks:

```sh
kubectl --context k8s-oidc -n cluster-autoscaler get pods,cronjobs
kubectl --context k8s-oidc -n cluster-autoscaler logs deploy/cluster-autoscaler --tail=50
kubectl --context k8s-oidc -n cluster-autoscaler logs deploy/idrac-externalgrpc --tail=50
```

To temporarily pause autoscaling during hardware work (without disabling iDRAC safety guards), scale `Deployment/cluster-autoscaler` to `0` after pausing Argo CD auto-sync on `Application/cluster-autoscaler`, or arm a BIOS/iDRAC job (which causes `idrac-externalgrpc` prechecks to refuse power writes and increment `idrac_externalgrpc_guard_aborts_total`).

### 5. Secrets, OpenBao, and CNPG `-g2` Backups

- **OpenBao**: 3-replica Raft HA (`openbao-0..2`) on `piraeus-replicated` with GCP Cloud KMS auto-unseal. KV v2 mounts enforce `cas_required=true`; always pass `-cas=<current_version>` (`0` for new paths) against `https://openbao-active.openbao.svc:8200`.
- **External Secrets Operator**: `ClusterSecretStore/eso-gcpsm` (GCP Secret Manager via WIF) and `SecretStore`s backed by OpenBao Kubernetes auth. Elastic iDRAC credentials live exclusively at `kv/services/cluster-autoscaler/idrac` (`kew01`–`kew03` only; never add always-on host credentials).
- **CloudNativePG (`-g2` generation)**: `authentik-db`, `nautobot-db`, and `seaweedfs-db` run 3-replica HA on `piraeus-local-flash` with Barman Cloud continuous WAL archiving to GCS (`ContinuousArchiving=True`, `LastBackupSucceeded=True`):

```sh
kubectl --context k8s-oidc get clusters.postgresql.cnpg.io -A
kubectl --context k8s-oidc get objectstores.barmancloud.cnpg.io -A
```

### 6. Observability & Alert Verification

- **Prometheus (`monitoring`)**: scrapes all 3 control planes directly (`172.16.80.1..3` for `etcd` `:2381`, `kube-scheduler` `:10259`, `kube-controller-manager` `:10257`), Piraeus/DRBD (`linstor-controller` + `drbd-reactor`), and `cluster-autoscaler` / `idrac-externalgrpc`.
  - Check `etcd` fsync p99: `histogram_quantile(0.99, sum(rate(etcd_disk_wal_fsync_duration_seconds_bucket[5m])) by (le, instance))` (target `< 0.025s`).
  - `LinstorSatelliteOffline` is scoped with `and on (node) kube_node_info` so powered-off elastic nodes produce zero false alerts.
- **VictoriaLogs & Vector (`logging` / `logging-agents`)**: Vector runs with SELinux `spc_t` (required to read `/var/log/pods` under Enforcing) gated by `ValidatingAdmissionPolicy/vector-hostpath-policy` in `k8s/apps/logging/vector-admission.yaml` (**do not modify** without security review).

### 7. Controlled Rolling Reboots (`kured`)

`kured` watches `/var/run/reboot-required` (written by Leap Micro `transactional-update.timer`), gates reboots on Prometheus firing alerts matching `^(etcd|Etcd|KubeAPIServer|Piraeus|Linstor).*` (`--prometheus-url=http://prometheus-stack-prometheus.monitoring.svc.cluster.local:9090 --alert-filter-match-only --alert-firing-only`), and reboots at most one node at a time (`--concurrency=1`) during `03:00–05:00 UTC` with `--drain-grace-period=120`.

- **Pause all automated reboots** (acquire the lock manually):
  ```sh
  kubectl --context k8s-oidc -n kured annotate ds kured \
    weave.works/kured-node-lock='{"nodeID":"manual-maintenance"}'
  ```
- **Resume automated reboots** (release the manual lock):
  ```sh
  kubectl --context k8s-oidc -n kured annotate ds kured weave.works/kured-node-lock-
  ```
