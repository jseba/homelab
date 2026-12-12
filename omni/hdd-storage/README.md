# HDD ZFS pool on `talos-ng8-g89`

[`pool.yaml`](pool.yaml) declaratively defines the `kosmos-hdd` RAIDZ2 pool on
`talos-ng8-g89` (OpenZFS 2.4 via the Talos `siderolabs/zfs` system extension)
and an idempotent reconciler script. [`reconcile.sh`](reconcile.sh) applies
`pool.yaml` with server-side apply and runs a one-shot privileged Kubernetes
Job pinned to `talos-ng8-g89` using the node's own read-only OpenZFS binaries
(`/usr/local/sbin`, `/usr/local/lib`, `/lib`) inside the pinned `busybox:1.37.0`
image.

## Defaults

- **Pool**: `kosmos-hdd`, `raidz2`, `ashift=12`, `autotrim=off`, `cachefile=none`
- **Root dataset properties**: `compression=zstd`, `atime=off`, `xattr=sa`,
  `recordsize=1M`, `mountpoint=none`
- **Boot protection**: Refuses non-rotational disks, partitions, any `md*`
  member (`talos:boot`), and any disk with existing partitions, `blkid`
  signatures, or ZFS labels.

## Usage

From the repository root in `devenv shell`:

```sh
# Preview (read-only)
sh omni/hdd-storage/reconcile.sh sebalabs-kosmos-a plan

# Apply (create pool, reconcile properties, or attach next expansion disk)
sh omni/hdd-storage/reconcile.sh sebalabs-kosmos-a apply
```

## Expanding from 6 to 9 drives

1. Install the 3 additional 20 TB HDDs and confirm their `/dev/disk/by-id/wwn-0x...`
   paths via `talosctl --context sebalabs-kosmos-a --nodes 172.16.1.236 get disks`.
2. Append the 3 new WWID paths to `DISKS` in [`pool.yaml`](pool.yaml).
3. Run `plan`, then `apply`. OpenZFS RAIDZ expansion attaches **one drive at a
   time** and reflows asynchronously; the reconciler attaches the first new
   drive and refuses to attach the next until `zpool status` shows the previous
   expansion has finished. Repeat `plan` / `apply` after each reflow completes.
