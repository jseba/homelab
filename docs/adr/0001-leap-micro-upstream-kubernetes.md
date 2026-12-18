# ADR 0001: Re-platform Bare-Metal Kubernetes onto openSUSE Leap Micro 6.2, Upstream `kubeadm`, and Layered OCI GitOps

* **Status**: Accepted
* **Date**: 2026-12-17
* **Linear Project**: `P-LAB-9` (`Leap Micro & Upstream Kubernetes`)

## Context

Our bare-metal Kubernetes pilot was initially constructed on Talos Linux (`MPL-2.0`) managed by Sidero Omni (`BSL-1.1`). Following Yardi Systems' September 2026 acquisition of Sidero Labs, Sidero's commercial product pivot and Omni's BSL-1.1 licensing (commercial terms required for production self-hosting; hosted Hobby tier capped at 10 nodes, with the cluster already enrolling 8 physical Dell PowerEdge servers) make Omni an unsustainable long-term control-plane dependency for a production homelab. Nascent community forks of Talos and its management tooling remain unproven.

Because the cluster is still in its pilot bootstrap phase, we can perform a **clean-slate node and storage reset** rather than an incremental in-place migration. At the same time, operating six dual-socket 1U Dell PowerEdge R640s and two 2U PowerEdge R740xds in a single-feed residential rack imposes real electrical power and thermal constraints: dedicating three R640s exclusively to idle control-plane processes would waste ~400–500W continuously while stranding compute and flash capacity.

## Decision Drivers

1. **Zero Vendor or Subscription Lock-In**: Eliminate proprietary SaaS/BSL control planes and avoid commercial Linux subscriptions with expiring evaluation repositories across an 8-node x86_64 bare-metal fleet.
2. **Kernel Module Stability + Transactional Rollback**: Support out-of-tree **OpenZFS** and **DRBD 9** kernel modules reliably without custom compiler pipelines on nodes, backed by atomic root filesystem snapshots and automatic boot health rollbacks.
3. **Idiomatic Linux & Upstream Kubernetes Operations**: Manage hosts cleanly with `systemd`, `SELinux Enforcing`, and idempotent `Ansible` roles—explicitly **rejecting** carryover of Talos-shaped workarounds that do not belong on a traditional transactional OS.
4. **Power, Thermal, and Spindle Efficiency**: Consolidate baseline operations onto 5 always-on servers with physical vertical thermal spacing in the rack (`U9–U18`), dedicate physically separate SSD spindles to `OS + etcd` versus `LINSTOR` block storage, and automatically power excess R640 compute servers off and on according to scheduling demand.
5. **Continuous OCI GitOps Without Circular Self-Management**: Minimize imperative `kubectl apply` runs immediately after `kubeadm` bootstrap on our SHA-256 Git repository (`object-format=sha256`, `LAB-88`) while preserving `LAB-58`'s guardrail that Argo CD must never circularly self-manage its own storage, secrets, TLS, or control-plane foundations.

## Decision

### 1. Host Operating System: `openSUSE Leap Micro 6.2`

We adopt **`openSUSE Leap Micro 6.2`** (`Default-SelfInstall` / `kernel-default`, SELinux Enforcing, read-only Btrfs root snapshots via `transactional-update`, and `health-checker` automated boot rollbacks) across all 8 servers.

* **Why not `SUSE Linux Micro 6.2` (SL Micro)**: Unlike RHEL's individual developer tier, SUSE provides no perpetual free x86_64 bare-metal developer subscription for standalone SL Micro; SUSE Customer Center (SCC) evaluation keys lose update repository access after 60 days.
* **Why not rolling `openSUSE MicroOS` (Tumbleweed)**: Frequent mainline kernel jumps routinely outpace CDDL-licensed `zfs-kmp-default` rebuilds in the OBS `filesystems` repository, risking unimportable ZFS pools on the two R740xd storage hosts. Leap Micro 6.2 provides a 24-month enterprise kernel ABI (`SLE 16` / `Leap 16` base) with zero registration or node caps.
* **Provisioning & Day-2 Ownership**: Reuse the existing Dell iDRAC9 Redfish UEFI HTTP -> FreeBSD router `ipxe.efi` chain (`ansible/IDRAC.md`) pointing to the router `dnsmasq` jail's local IPv4 HTTP boot vhost (`172.16.0.67:80`) serving SHA-256-verified Leap Micro 6.2 `Default-SelfInstall` artifacts and per-UUID Ignition/Combustion profiles. Because Ignition and Combustion run only on first boot, an idempotent `ansible/roles/leap_micro_node` role (`serial: 1`, `--check`) is the sole writer of Day-2 `/etc` configuration, paired with `REBOOT_METHOD=kured` (`rebootmgr.service` disabled).

### 2. Kubernetes Distribution: Full Upstream Kubernetes (`kubeadm` `v1beta4`)

We adopt **full upstream Kubernetes** packaged via official SIG Release RPMs (`pkgs.k8s.io/core:/stable:/v1.36/rpm/`) with Leap Micro's native `containerd` (`SystemdCgroup = true`, `enable_selinux = true`) and `container-selinux` RPMs.

* **Why `kubeadm` over `k3s` and `k0s`**:
  * **Zero intermediate vendor risk & Day-0 releases**: Pure CNCF Graduated upstream reference implementation with zero downstream rebase lag.
  * **True atomic OS + Kubernetes rollbacks**: `kubeadm`, `kubelet`, `containerd`, SELinux policies, and kernel modules reside inside read-only `/usr` and roll back atomically together in a single Btrfs snapshot (whereas `k3s` and `k0s` place runtime binaries under mutable `/usr/local` and `/var` subvolumes outside root snapshot rollbacks).
  * **Standard FHS paths**: Preserves `/var/lib/kubelet`, `/run/containerd/containerd.sock`, `/opt/cni/bin`, and `/etc/cni/net.d` without overrides across Cilium, Piraeus CSI, NFS CSI, and KubeVirt (setting `volumePluginDir: /var/lib/kubelet/volumeplugins` in `KubeletConfiguration` for read-only `/usr`).
  * **Fail-closed control-plane log ingestion**: Static-pod `kube-apiserver`, `etcd`, `kube-controller-manager`, and `kube-scheduler` write CRI logs directly to `/var/log/pods/kube-system_*`, preserving the strict `/var/log/pods`-only `ValidatingAdmissionPolicy` (`vector-admission.yaml`), whereas `k3s` and `k0s` log control-plane daemons only to host `journald`.
* **Canonical API Endpoint**: Replace Talos KubePrism (`localhost:7445`) with **`kube-vip`** static pods across the 3 control-plane nodes advertising `k8s.int.jseba.dev` (`172.16.80.16:6443`, `--skip-phases=addon/kube-proxy`, Cilium `kubeProxyReplacement: true`). Direct `kube-apiserver` `--oidc-issuer-url` integration with Authentik replaces `omnictl kubeconfig`, and a control-plane systemd timer uploads SOPS/age-encrypted `etcd` snapshots to GCS.

### 3. Rack Elevation (`U9–U18`), Thermal Interleaving, & Converged Fleet Split

To avoid burning ~400–500W on idle dedicated control-plane servers while maintaining 3-voter `etcd` HA, we partition the 8 servers into a **5-server always-on core** and a **3-server elastic standby pool**, interleaved vertically across `U11–U16` so no two always-on 1U R640s touch and `U11` remains a cold 1U thermal buffer directly above the temperature-sensitive `6×20 TB` spinning HDDs in `U9–10`:

| Rack U | iDRAC Host | Model | Hostname (`.int.jseba.dev`) | Baseline Role & Autoscaler Wake Order | Settled Disk Layout |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **U17–18** | `idrac-8ZP4N83` | R740xd (2U) | `kssd01` | **Always-On Core** (SSD ZFS + LINSTOR) | Bays 0–1 (`2×240 GB`) Btrfs RAID1 + dual independent FAT32 ESPs (`OS`); Bays 2–3 (`2×800 GB`) 2-way LVM stripe (`1.6 TB` LINSTOR); `k8s-ssd-01` (`9×1.6 TB` SAS ZFS) |
| **U16** | `idrac-1VNN543` | R640 (1U) | `kcp03` | **Always-On Core** (Converged CP + LINSTOR) | `VD0` Bay 0 (`1×800 GB` `OS + etcd`); `VD1` Bays 1–2 (`2×800 GB` RAID0 `1.6 TB` LINSTOR) |
| **U15** | `idrac-8WFD9T2` | R640 (1U) | `kew03` | **Elastic Standby** (`min=0, max=1`, **Wake 2nd**) | `VD0` Bay 0 (`1×800 GB` `OS + OCI cache + scratch`; Bay 1 moved to `U16` Bay 2) |
| **U14** | `idrac-C0VTH63` | R640 (1U) | `kcp02` | **Always-On Core** (Converged CP + LINSTOR) | `VD0` Bay 0 (`1×800 GB` `OS + etcd`); `VD1` Bays 1–2 (`2×800 GB` RAID0 `1.6 TB` LINSTOR) |
| **U13** | `idrac-B6JKZC3` | R640 (1U) | `kew02` | **Elastic Standby** (`min=0, max=1`, **Wake 1st**) | `VD0` Bay 0 (`1×800 GB` `OS + OCI cache + scratch`; Bay 1 moved to `U14` Bay 2) |
| **U12** | `idrac-7BM0G73` | R640 (1U) | `kcp01` | **Always-On Core** (Converged CP + LINSTOR) | `VD0` Bay 0 (`1×800 GB` `OS + etcd`); `VD1` Bays 1–2 (`2×800 GB` RAID0 `1.6 TB` LINSTOR) |
| **U11** | `idrac-2F4CVD3` | R640 (1U) | `kew01` | **Elastic Standby** (`min=0, max=1`, **Wake 3rd/Last**) | `VD0` Bay 0 (`1×800 GB` `OS + OCI cache + scratch`; Bay 1 moved to `U12` Bay 2) |
| **U9–10** | `idrac-4G0ZJ93` | R740xd (2U) | `khdd01` | **Always-On Core** (HDD ZFS) | Bays 10–11 (`2×120 GB`) Btrfs RAID1 + dual independent FAT32 ESPs (`OS`); Bays 0–5 (`6×20 TB` `k8s-hdd-01` RAIDZ2 at `/srv/k8s-hdd-01/{seaweedfs,nfs}`) |

One uninstalled `800 GB` SATA SSD is retained offline with zero power-on wear as a universal cold spare.

* **Converged Control-Plane Hardening**: Removing the `control-plane:NoSchedule` taint on `kcp01..03` is paired with SELinux Enforcing (`container_t` MCS isolation), Pod Security Admission (`restricted` on workload namespaces), a cluster-wide `ValidatingAdmissionPolicy` blocking unauthorized `hostPath` volumes, at-rest Secret `EncryptionConfiguration`, `chattr +C /var/lib/etcd`, `systemReserved` (`1000m` CPU / `4Gi` RAM), elevated `etcd` cgroup v2 `io.weight`, and `etcdctl endpoint health --cluster` quorum gates on rolling maintenance.

### 4. Stock Kernel Modules & Unified Piraeus Storage (Retiring `local-path-ssd`)

* **Stock Packages Only**: Accept **DRBD 9.1 over isolated VLAN 240 TCP** (trading experimental DRBD 9.2 RoCEv2 RDMA for zero custom kernel-module build infrastructure) using Leap Micro 6.2's official `drbd-kmp-default` (`9.1.23`, `usermode_helper=disabled`) and openSUSE `filesystems/16.0`'s official `zfs-kmp-default` (`2.4.4`) on the two R740xds. A custom `/usr/local/libexec/health-checker/90-k8s-storage.sh` plugin verifies `drbd` and `zfs` health on boot, rolling back broken Btrfs snapshots automatically.
* **Host-Native ZFS Management**: Retire privileged `/host`-mounting musl-linker Kubernetes ZFS Jobs (`omni/{ssd,hdd}-storage/`) in favor of host Ansible roles, `/etc/zfs/zpool.cache` (`zfs-import-cache.service`), ZFS `rootcontext=system_u:object_r:container_file_t:s0` dataset properties, and native `zfs-scrub-monthly@.timer` units.
* **Two Unified Piraeus StorageClasses**: Retire `rancher/local-path-provisioner` (`local-path-ssd`), which locked PVCs to single node hostnames without enforcing size quotas, and replace it with two StorageClasses backed by the 4 always-on `1.6 TB` `lvmThin` pools (plus `k8s-ssd-01`):
  1. **`piraeus-replicated` (`autoPlace: 2`, `disklessOnRemaining: true`)**: HA replicated flash for OpenBao, observability TSDBs, general single-replica stateful apps, and any workload bursting onto elastic R640s (which attach statelessly over VLAN 240 via `drbd_transport_tcp` and detach in <1s with zero data copy on scale-down).
  2. **`piraeus-local-flash` (`autoPlace: 1`, `WaitForFirstConsumer`)**: Quota-enforced local thin flash on the 4 always-on flash hosts for workloads with application-layer replication and continuous off-cluster backups (3-instance HA CloudNativePG clusters archiving WALs to GCS).

### 5. Layered Flux -> Argo CD OCI GitOps Architecture

Because `jseba/homelab` uses Git `object-format=sha256` (`LAB-88`), both **Flux** and **Argo CD** consume the single-layer `application/vnd.oci.image.layer.v1.tar+gzip` manifest artifact published to `oci://us-central1-docker.pkg.dev/project-1ddac4e9-eb29-4bf1-b5b/kosmos-gitops/homelab-manifests`.

* **Layer-0 Bootstrap (`k8s/bootstrap/`, permanently owned by Flux)**: Immediately after `kubeadm`, Cilium, and `tofu/gcp` WIF JWKS activation, Ansible applies a minimal `flux-system` bundle (`source-controller` + `kustomize-controller`, authenticating keylessly via projected GCP WIF token and `OCIRepository` `provider: gcp` before ESO exists). Flux permanently reconciles `dependsOn`-ordered bootstrap waves:
  * **Wave 1**: `external-secrets`, `cert-manager`, `trust-manager`, `google-cas-issuer`
  * **Wave 2**: `piraeus-datastore` (operator, internal TLS, `LinstorCluster`, VLAN 240 paths, `piraeus-replicated`, `piraeus-local-flash`)
  * **Wave 3**: `openbao`, shared private LAN Gateway (`172.16.80.17`), `kured`
  * **Wave 4**: CloudNativePG + Barman Cloud operators and **`argocd`** itself
* **Layer-1 Workloads (`k8s/apps/`, permanently owned by Argo CD)**: Once Flux brings Wave 4 healthy, Argo CD reconciles all higher-level platform and user workloads (`monitoring`, `logging`, CNPG clusters, `authentik`, `nautobot`, `seaweedfs`, `cluster-autoscaler`, and future apps), with `AppProject`s explicitly denying Argo CD write access to Layer-0 namespaces (`LAB-58`).

### 6. Elastic Bare-Metal Power Autoscaling

Upstream **`cluster-autoscaler`** (`--cloud-provider=externalgrpc`, `--expander=priority`, `--max-node-provision-time=10m`, `--scale-down-unneeded-time=30m`, `--scale-down-delay-after-add=30m`) pairs with a compact iDRAC9 Redfish `externalgrpc` service modeling `kew01..03` as `min=0, max=1` node groups:

* **Least-Privilege BMC Scope**: Only power-only credentials for the 3 elastic R640s (`U11`, `U13`, `U15`) exist in OpenBao; iDRAC credentials for `kcp01..03` and the two R740xds never enter the cluster.
* **Safety & Alert Hygiene**: Every power operation enforces `ansible/IDRAC.md` prechecks (aborting if active `JID_*` jobs exist or `BootSourceOverrideEnabled != "Disabled"`). On scale-down, `externalgrpc` issues `GracefulShutdown` (never `ForceOff` or `idrac_reset`), waits for `PowerState == "Off"`, and deletes the Kubernetes `Node` object (with `LinstorSatelliteOffline` joined against `kube_node_info`) so sleeping hosts produce zero `NotReady` alert noise.
* **Thermal Wake Ordering & Patch Hygiene**: Priority expander wakes `U13` (`kew02`) first, `U15` (`kew03`) second, and `U11` (`kew01`, above `U9–10` spinning HDDs) last. A weekly 20-minute scheduled wake window applies `transactional-update` patches and rotates `kubelet` client certificates.

### 7. Explicit Non-Goals (Retired Talos / Omni Shapes)

The following Talos-specific constructs are retired rather than emulated on Leap Micro 6.2:
* Talos KubePrism (`localhost:7445` node-local proxy) and checked-in 1.5 MiB etcd-split bootstrap manifest blobs (`omni/patches/cilium/rendered.yaml`, `gateway-api-crds-{core,extra}.yaml`).
* `/var/mnt/*` mount prefixes, `DaemonSet/local-path-ssd-init`, and privileged `/host` musl-linker ZFS ConfigMap Jobs (`omni/{ssd,hdd}-storage/`).
* Piraeus `talos-lvm-config` (`/var/etc/lvm`) and `$patch: delete` removals of `drbd-shutdown-guard` and systemd D-Bus mounts.
* Generated `talos-*` hostnames and static `/etc/passwd` / `/etc/group` overwrites (`hypervisor-users.yaml`).

## Consequences

* **Positive**: Eliminates BSL/vendor control-plane risk and SCC subscription traps; cuts ~400–500W of idle R640 power draw and rack heat; physically isolates `etcd` WAL `fsync` from `6.4 TB` of striped LINSTOR flash; removes single-host flash SPOF via `piraeus-replicated`; and eliminates manual post-bootstrap `kubectl apply` runs while keeping Argo CD free of circular self-management.
* **Trade-Offs Accepted**: Giving up experimental DRBD 9.2 RoCEv2 RDMA in favor of stock openSUSE DRBD 9.1 TCP packages; managing Day-2 `/etc` state explicitly through idempotent Ansible roles rather than a single gRPC machine-config daemon; and waiting ~3.5–4.5 minutes of Dell 14G UEFI POST + SSD boot latency when waking sleeping elastic capacity.
