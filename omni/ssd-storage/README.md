# SSD ZFS pool (`r04-hgst`) on `talos-yl7-iyo`

[`pool.yaml`](pool.yaml) declaratively defines the `r04-hgst` striped-mirror
(RAID 10) pool and hot spares on `talos-yl7-iyo` (OpenZFS 2.4 via the Talos
`siderolabs/zfs` system extension) along with an idempotent reconciler script.
[`reconcile.sh`](reconcile.sh) server-side applies `pool.yaml` and runs a
one-shot privileged Kubernetes Job pinned to `talos-yl7-iyo` using the node's
own read-only OpenZFS binaries mounted under `/host/...`.

## Layout & guards

- **Pool**: `r04-hgst`, 4 × 2-way mirrors (`mirror-0`..`mirror-3`) + 1 hot spare
  (`HUSMM` 1.6 TB SAS SSDs).
- **Properties**: `ashift=12`, `autotrim=off`, `compression=lz4`, `atime=on`,
  `xattr=sa`, `recordsize=128K`, `mountpoint=none`.
- **Safety guards**: Refuses rotational disks, partitions, any `md*` boot
  mirror member (`talos:boot`), any disk belonging to another ZFS pool
  (`r04-intel`), partially present mirror pairs, or new disks with existing
  partitions, `blkid` signatures, or ZFS labels.

## Usage

From the repository root in `devenv shell`:

```sh
# Preview (read-only)
sh omni/ssd-storage/reconcile.sh sebalabs-kosmos-a plan

# Apply (reconcile properties, add new mirror pairs and hot spares)
sh omni/ssd-storage/reconcile.sh sebalabs-kosmos-a apply
```
