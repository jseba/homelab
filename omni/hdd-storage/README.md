# HDD ZFS pool on `talos-ng8-g89`

[`pool.yaml`](pool.yaml) declaratively defines the `kosmos-hdd` RAIDZ2 pool and
its child datasets on `talos-ng8-g89` (OpenZFS 2.4 via the Talos
`siderolabs/zfs` system extension) along with an idempotent reconciler script.
[`reconcile.sh`](reconcile.sh) applies `pool.yaml` with server-side apply and
runs a one-shot privileged Kubernetes Job targeting
`k8s.jseba.dev/zfs-pool-kosmos-hdd=true` (`talos-ng8-g89`) using the
node's own read-only OpenZFS binaries (`/usr/local/sbin`, `/usr/local/lib`,
`/lib`) inside the pinned `busybox:1.37.0` image.

[`scrub.yaml`](scrub.yaml) defines the monthly `kosmos-hdd-scrub` CronJob
(`0 3 1 * *` UTC) targeting `k8s.jseba.dev/zfs-pool-kosmos-hdd=true`.

## Defaults

- **Pool**: `kosmos-hdd`, `raidz2`, `ashift=12`, `autotrim=off`, `cachefile=none`
- **Root dataset properties**: `compression=zstd`, `atime=off`, `xattr=sa`,
  `recordsize=1M`, `mountpoint=none`
- **Boot protection**: Refuses non-rotational disks, partitions, any `md*`
  member (`talos:boot`), and any disk with existing partitions, `blkid`
  signatures, or ZFS labels.

## Child datasets & fail-closed markers

Child datasets are declared in `DATASETS` inside `hdd-pool-spec` ([`pool.yaml`](pool.yaml))
and mounted under `/var/mnt/kosmos-hdd/` via `Bidirectional` mount propagation
in `apply` mode (and auto-mounted on boot by Talos's `ext-zfs-service`; note
that OpenZFS's in-memory `cachefile` property resets to `-` across reboots and
is restored to `none` on `apply`):

| Dataset | Mountpoint | `recordsize` | Marker file (`0:0:444`) | Marker content | Consumer |
| --- | --- | --- | --- | --- | --- |
| `kosmos-hdd/seaweedfs` | `/var/mnt/kosmos-hdd/seaweedfs` | `128K` (local) | `.kosmos-zfs-dataset` | `kosmos-hdd-seaweedfs-v1` | SeaweedFS Volume Server |
| `kosmos-hdd/nfs` | `/var/mnt/kosmos-hdd/nfs` | `1M` (inherited) | `.kosmos-zfs-dataset` | `kosmos-hdd-nfs-v1` | NFS-Ganesha (`csi-driver-nfs`) |

Every storage workload mounting `/var/mnt/kosmos-hdd/<name>` via `hostPath`
must run a fail-closed `initContainer` (mirroring [`omni/local-path/storage.yaml`](../local-path/storage.yaml))
that verifies:

1. `/proc/self/mountinfo` reports exact mountpoint with root `/`, `fstype=zfs`,
   and source `kosmos-hdd/<name>`.
2. `stat -c '%d'` of the mountpoint differs from `/var/mnt`.
3. The root-owned `0444`, non-symlink marker file exists and matches the
   expected version string.

## Usage

From the repository root in `devenv shell`:

```sh
# Preview pool, dataset, and marker changes (read-only)
sh omni/hdd-storage/reconcile.sh sebalabs-kosmos-a plan

# Apply (create pool, reconcile properties/datasets/markers, or attach next expansion disk)
sh omni/hdd-storage/reconcile.sh sebalabs-kosmos-a apply

# Deploy the monthly ZFS scrub CronJob
kubectl --context sebalabs-kosmos-a apply --server-side -f omni/hdd-storage/scrub.yaml

# Trigger a manual scrub job on demand
kubectl --context sebalabs-kosmos-a -n hdd-storage-ops create job --from=cronjob/kosmos-hdd-scrub kosmos-hdd-scrub-manual
```

## Expanding from 6 to 9 drives

1. Install the 3 additional 20 TB HDDs and confirm their `/dev/disk/by-id/wwn-0x...`
   paths via `talosctl --context sebalabs-kosmos-a --nodes 172.16.1.236 get disks`.
2. Append the 3 new WWID paths to `DISKS` in [`pool.yaml`](pool.yaml).
3. Run `plan`, then `apply`. OpenZFS RAIDZ expansion attaches **one drive at a
   time** and reflows asynchronously; the reconciler attaches the first new
   drive and refuses to attach the next until `zpool status` shows the previous
   expansion has finished. Repeat `plan` / `apply` after each reflow completes.
