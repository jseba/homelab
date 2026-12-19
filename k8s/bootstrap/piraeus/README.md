# Piraeus / LINSTOR Storage (`k8s/bootstrap/piraeus/`)

Manages cluster-wide block storage on openSUSE Leap Micro 6.2 using stock `drbd-kmp-default` (DRBD 9.1 over isolated VLAN 240 TCP) and LVM-thin / ZFS pools.

## Manifests

- [`cluster.yaml`](cluster.yaml):
  - `LinstorSatelliteConfiguration/leap-micro-storage`: enables internal mTLS (`linstor-satellite-internal-tls`), keeps upstream `drbd-shutdown-guard` and systemd D-Bus mounts intact, and deletes only `drbd-module-loader` (since `drbd-kmp-default` is preloaded from `/lib/modules`).
  - `LinstorSatelliteConfiguration/flash-lvm-thin`: exposes `lvm-thin-flash` (`vg_linstor/thinpool0`) on all hosts labeled `k8s.jseba.dev/linstor-flash=true` (`kcp01`–`kcp03`, `kssd01`).
  - `LinstorSatelliteConfiguration/k8s-ssd-01`: exposes `ssd-zfs` (`k8s-ssd-01/linstor`) on `kssd01` (`k8s.jseba.dev/zfs-pool-k8s-ssd-01=true`).
  - `LinstorCluster/linstorcluster`: schedules satellites onto nodes with `k8s.jseba.dev/piraeus in [diskful, diskless]`.
- [`storage-interfaces.yaml`](storage-interfaces.yaml): idempotent `Job/linstor-storage-interfaces` registering VLAN 240 `storage` interfaces (`192.168.240.0/28`) for all 8 hosts (`kcp01`–`kcp03`, `kew01`–`kew03`, `kssd01`, `khdd01`) while skipping powered-off elastic nodes (`kew01`–`kew03`).
- [`storage-path.yaml`](storage-path.yaml): `LinstorNodeConnection/storage-vlan-240` directing DRBD replication traffic across the `storage` interface.
- [`storage-class.yaml`](storage-class.yaml):
  - `piraeus-replicated`: `autoPlace: "2"`, `disklessOnRemaining: "true"`, `allowRemoteVolumeAccess: "true"` on `lvm-thin-flash` for OpenBao, Prometheus, VictoriaLogs, and workloads bursting onto elastic nodes.
  - `piraeus-local-flash`: `autoPlace: "1"`, `allowRemoteVolumeAccess: "false"`, `WaitForFirstConsumer` on `lvm-thin-flash` for HA CloudNativePG clusters (`authentik-db`, `nautobot-db`, `seaweedfs-db`).
