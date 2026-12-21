# Kubernetes Bare-Metal Nodes — Leap Micro 6.2 & `kubeadm` Operations

Ansible manages the bare-metal openSUSE Leap Micro 6.2 operating system, host-native storage pools (OpenZFS and LVM-thin), and upstream `kubeadm` Kubernetes cluster (`k8s.int.jseba.dev` / `172.16.80.16:6443`). Kubernetes manifests and Layer-0/Layer-1 GitOps operations live in [`k8s/README.md`](../k8s/README.md); Dell iDRAC operations live in [`IDRAC.md`](IDRAC.md); Arista switch and router operations live in [`README.md`](README.md).

## Node Topology and Rack Elevation (`Rack-01`, `U9`–`U18`)

Control-plane and elastic R640 servers are interleaved vertically for thermal balance; `kew01` (`U11`, directly above the 6×20 TB spinning HDDs in `khdd01`) is lowest priority in `cluster-autoscaler` (`kew02` `U13` -> `kew03` `U15` -> `kew01` `U11`).

| Hostname | Role | Rack Unit | Model / Tag | LAN IP | VLAN 240 IP | Local / Pool Storage |
|---|---|---|---|---|---|---|
| `kssd01` | Always-on SSD storage | `U17`–`U18` | R740xd (`8ZP4N83`) | `172.16.80.8` | `192.168.240.10` | 2×240 GB Btrfs RAID1 OS; 2×800 GB striped `vg_linstor`; 8×1.6 TB SAS SSD ZFS RAID10 (`k8s-ssd-01`) + 1 hot spare |
| `kcp03` | Converged control plane | `U16` | R640 (`1VNN543`) | `172.16.80.3` | `192.168.240.7` | 1×800 GB OS (`VD0`); 2×800 GB RAID0 `vg_linstor` (`VD1`) |
| `kew03` | Elastic worker (priority 2) | `U15` | R640 (`8WFD9T2`) | `172.16.80.6` | `192.168.240.14` | 1×800 GB OS (`VD0`); Piraeus diskless over VLAN 240 |
| `kcp02` | Converged control plane | `U14` | R640 (`C0VTH63`) | `172.16.80.2` | `192.168.240.12` | 1×800 GB OS (`VD0`); 2×800 GB RAID0 `vg_linstor` (`VD1`) |
| `kew02` | Elastic worker (priority 1) | `U13` | R640 (`B6JKZC3`) | `172.16.80.5` | `192.168.240.11` | 1×800 GB OS (`VD0`); Piraeus diskless over VLAN 240 |
| `kcp01` | Converged control plane | `U12` | R640 (`7BM0G73`) | `172.16.80.1` | `192.168.240.9` | 1×800 GB OS (`VD0`); 2×800 GB RAID0 `vg_linstor` (`VD1`) |
| `kew01` | Elastic worker (priority 3) | `U11` | R640 (`2F4CVD3`) | `172.16.80.4` | `192.168.240.13` | 1×800 GB OS (`VD0`); Piraeus diskless over VLAN 240 |
| `khdd01` | Always-on HDD storage | `U9`–`U10` | R740xd (`4G0ZJ93`) | `172.16.80.9` | `192.168.240.8` | 2×240 GB Btrfs RAID1 OS; 6×20 TB SAS HDD ZFS RAIDZ2 (`k8s-hdd-01` -> `/srv/k8s-hdd-01/{seaweedfs,nfs}`) |

## Entrypoints and Inventory

Always pass `-i k8s-inventory.yml` explicitly; the default inventory in `ansible/` is the router inventory. Never make ad-hoc imperative configuration fixes on live hosts — encode durable changes in the owning playbook and converge declaratively.

| Playbook | Target Group | Ownership |
|---|---|---|
| `leap-micro-node.yml` | `k8s_nodes` | Day-2 Leap Micro 6.2 OS baseline: SELinux Enforcing, VLAN 240 NM profiles, `drbd-kmp-default`, `containerd`, zypper K8s RPM locks, `health-checker` drop-ins, `transactional-update.timer` |
| `host-storage.yml` | `k8s_zfs`, `k8s_lvm_flash` | Host-native OpenZFS pools (`k8s-ssd-01`, `k8s-hdd-01`), datasets, SELinux `container_file_t` mounts, ZFS scrub timers, and `vg_linstor/thinpool0` LVM-thin pools |
| `kubeadm-cluster.yml` | `k8s_cp`, `k8s_storage_*`, `k8s_worker_elastic` | `kubeadm` init/join, `kube-vip` (`172.16.80.16:6443`), `etcd` tuning & encrypted GCS backup timer, Authentik OIDC `/etc/kubernetes/pki/oidc-ca-bundle.pem`, `--provider-id=idrac://<host>`, converged CP hostPath guardrail, node labels |
| `k8s-upgrade.yml` | `k8s_nodes` | Serial Kubernetes upgrade gated before and after each node on 3/3 `etcd` Raft voters reporting healthy |
| `elastic-maintenance.yml` | `k8s_worker_elastic` | Sunday maintenance-window verification (`health-checker status`, kubelet client cert expiry >= 30d) and transactional OS patching for awake elastic workers |

Run commands from the repository root:

```sh
# Dry-run OS baseline across always-on hosts
just ansible-playbook -i k8s-inventory.yml leap-micro-node.yml --limit 'k8s_nodes:!k8s_worker_elastic' --check --diff

# Converge host storage pools and datasets
just ansible-playbook -i k8s-inventory.yml host-storage.yml

# Re-converge kubeadm / OIDC / kubelet configuration on control planes
just ansible-playbook -i k8s-inventory.yml kubeadm-cluster.yml --limit k8s_cp --check --diff
```

## Day-2 Operational Runbooks

### 1. Transactional OS Updates and `health-checker` Btrfs Rollback

All eight nodes run an immutable read-only Btrfs root filesystem with SELinux `Enforcing`. `transactional-update.timer` stages OS updates into a new Btrfs snapshot overnight (while zypper locks hold `kubeadm`, `kubelet`, `kubectl`, and `cri-tools` pinned) and touches `/var/run/reboot-required`. `kured` then drains and reboots one node at a time during `03:00`–`05:00 UTC`.

- **Automatic rollback**: On first boot into a new snapshot, `health-checker.service` executes every plugin in `/usr/libexec/health-checker/` (including storage mount checks via `10-k8s-storage.conf`). If any check fails, `health-checker` automatically sets the Btrfs default subvolume back to `LAST_WORKING_BTRFS_ID` from `/var/lib/misc/health-check.state` and reboots into the prior healthy snapshot.
- **Inspect snapshot and rollback status**:
  ```sh
  ssh -i ~/.ssh/ansible@ops.jseba.dev ansible@172.16.80.1 'sudo snapper list && findmnt -no OPTIONS / && sudo health-checker status'
  ```
- **Manual rollback** (if an operator decides to revert a healthy snapshot after booting):
  ```sh
  # Drain node first from workstation:
  kubectl --context k8s-oidc drain <node> --ignore-daemonsets --delete-emptydir-data --timeout=300s
  # On the host:
  sudo transactional-update rollback <snapshot-id>
  sudo systemctl reboot
  # After node returns Ready:
  kubectl --context k8s-oidc uncordon <node>
  ```

### 2. Converged Control-Plane HA, `kube-vip`, and `etcd` Health

`kcp01` (`172.16.80.1`), `kcp02` (`172.16.80.2`), and `kcp03` (`172.16.80.3`) share the `:6443` API VIP `172.16.80.16` (`k8s.int.jseba.dev`) via static-pod `kube-vip` ARP leadership and run stacked 3-voter `etcd` with `io.weight=1000` (`--heartbeat-interval=250`, `--election-timeout=2500`).

Before any control-plane maintenance, verify all 3 `etcd` voters are healthy:

```sh
kubectl --context k8s-oidc -n kube-system exec etcd-kcp01 -- \
  etcdctl --endpoints=https://172.16.80.1:2379,https://172.16.80.2:2379,https://172.16.80.3:2379 \
  --cacert=/etc/kubernetes/pki/etcd/ca.crt --cert=/etc/kubernetes/pki/etcd/server.crt --key=/etc/kubernetes/pki/etcd/server.key \
  endpoint health --cluster -w table
```

### 3. Encrypted `etcd` Backups and Disaster Restore

`kcp01` runs a daily `systemd` timer (`02:30:00 UTC`) that captures an `etcdctl snapshot save`, encrypts it with `sops`/`age` using `/etc/k8s-storage/etcd-backup-sops.yaml` (encrypted to the operator YubiKey, Secure Enclave, and offline recovery recipients), and uploads it to `gs://kosmos-a-etcd-backups-194267936710`.

- **Verify recent backups**:
  ```sh
  ssh -i ~/.ssh/ansible@ops.jseba.dev ansible@172.16.80.1 'sudo systemctl status etcd-backup.timer etcd-backup.service --no-pager'
  gcloud storage ls -l gs://kosmos-a-etcd-backups-194267936710/ | tail -n 10
  ```
- **Disaster restore (quorum loss)**:
  1. Download the latest encrypted snapshot and decrypt locally using `sops -d` with the YubiKey or offline recovery identity.
  2. Stop `kube-apiserver` and `etcd` static pods across `kcp01`–`kcp03` (move manifests out of `/etc/kubernetes/manifests/`).
  3. On `kcp01`, back up `/var/lib/etcd` and restore with `etcdutl snapshot restore <snapshot.db> --data-dir=/var/lib/etcd --name=kcp01 --initial-cluster=kcp01=https://172.16.80.1:2380 --initial-advertise-peer-urls=https://172.16.80.1:2380`.
  4. Re-enable static manifests on `kcp01`, confirm API health, then reset and re-join `kcp02` and `kcp03` serially via `just ansible-playbook -i k8s-inventory.yml kubeadm-cluster.yml --limit kcp02` (then `kcp03`).

### 4. Host-Native OpenZFS & LVM-Thin Storage (`host-storage.yml`)

- **Pool health and scrub timers**:
  ```sh
  ssh -i ~/.ssh/ansible@ops.jseba.dev ansible@172.16.80.8 'sudo /sbin/zpool status k8s-ssd-01 && sudo lvs vg_linstor'
  ssh -i ~/.ssh/ansible@ops.jseba.dev ansible@172.16.80.9 'sudo /sbin/zpool status k8s-hdd-01 && sudo /sbin/zfs list'
  ```
- **Expanding `khdd01` `k8s-hdd-01` RAIDZ2 (6 -> 9 drives)**: append the pinned `/dev/disk/by-id/wwn-*` paths to `khdd01.zfs_storage_pools[0].disks` in `ansible/k8s-inventory.yml` and run `just ansible-playbook -i k8s-inventory.yml host-storage.yml --limit khdd01`. `reconcile-zfs-pool.py` attaches one pending expansion drive per invocation and refuses to start a second expansion while a reflow is active.
- **SELinux & ownership on ZFS hostPath mounts**: datasets such as `k8s-hdd-01/seaweedfs` mount with `rootcontext=system_u:object_r:container_file_t:s0` and explicit `owner_uid`/`owner_gid` (`1000:1000`), enforced declaratively by `host-storage.yml` so workloads never require privileged `chmod` init containers or SELinux relaxation.

### 5. Rolling Kubernetes Upgrades (`k8s-upgrade.yml`)

1. Bump `kubeadm_kubernetes_version` in `ansible/roles/kubeadm_cluster/defaults/main.yml` (one minor version at a time).
2. Wake any powered-off elastic workers (`kew01`–`kew03`) or upgrade them separately during their maintenance window.
3. Run serially starting with control planes, then storage/workers:
   ```sh
   just ansible-playbook -i k8s-inventory.yml k8s-upgrade.yml --limit k8s_cp
   just ansible-playbook -i k8s-inventory.yml k8s-upgrade.yml --limit 'k8s_storage_ssd:k8s_storage_hdd'
   ```
   The playbook refuses to touch any node unless all 3 `etcd` voters are healthy before and after each node, temporarily unlocks `kubeadm`/`kubelet`/`kubectl`/`cri-tools` inside a `transactional-update` transaction, re-locks them, drains, reboots, runs `kubeadm upgrade apply|node`, restarts `kubelet`, and uncordons.

### 6. Weekly Elastic Worker Patching (`elastic-maintenance.yml`)

During the staggered Sunday wake windows (`kew02` `04:00 UTC`, `kew03` `04:30 UTC`, `kew01` `05:00 UTC`), run:

```sh
just ansible-playbook -i k8s-inventory.yml elastic-maintenance.yml --limit kew02
```

This verifies `health-checker status`, confirms `/var/lib/kubelet/pki/kubelet-client-current.pem` has >= 30 days remaining, stages any pending Leap Micro OS patches via `transactional-update --non-interactive up` (preserving zypper K8s locks), and drains/reboots/uncordons only when a new Btrfs snapshot was created.
