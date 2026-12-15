# SSD ZFS pool (`r04-hgst`) on `talos-yl7-iyo`

[`pool.yaml`](pool.yaml) declaratively defines the `r04-hgst` striped-mirror
(RAID 10) pool, hot spares, and child datasets on `talos-yl7-iyo` (OpenZFS 2.4
via the Talos `siderolabs/zfs` system extension) along with an idempotent
reconciler script. [`reconcile.sh`](reconcile.sh) server-side applies
`pool.yaml` and runs a one-shot privileged Kubernetes Job targeting
`k8s.jseba.dev/zfs-pool-r04-hgst=true` (`talos-yl7-iyo`) using the node's
own read-only OpenZFS binaries mounted under `/host/...`.

## Layout & guards

- **Pool**: `r04-hgst`, 4 × 2-way mirrors (`mirror-0`..`mirror-3`) + 1 hot spare
  (`HUSMM` 1.6 TB SAS SSDs).
- **Properties**: `ashift=12`, `autotrim=off`, `cachefile=none`,
  `compression=lz4`, `atime=on`, `xattr=sa`, `recordsize=128K`, `sync=standard`,
  `mountpoint=none`.
- **Child datasets**: Declared in `DATASETS` inside `ssd-pool-spec`
  ([`pool.yaml`](pool.yaml)):

  | Dataset | Mountpoint | `canmount` | `recordsize` | Consumer |
  | --- | --- | --- | --- | --- |
  | `r04-hgst/linstor` | `none` (unmounted) | `off` | inherited (`128K`) | Piraeus / LINSTOR `hgst-zfs` thin zvol pool |

- **Safety guards**: Refuses rotational disks, partitions, any `md*` boot
  mirror member (`talos:boot`), any disk belonging to another ZFS pool
  (`r04-intel`), partially present mirror pairs, new disks with existing
  partitions, `blkid` signatures, or ZFS labels, and any unmounted dataset
  found unexpectedly mounted.

## Usage

From the repository root in `devenv shell`:

```sh
# Preview (read-only)
sh omni/ssd-storage/reconcile.sh sebalabs-kosmos-a plan

# Apply (create/reconcile pool, properties, mirrors, hot spares, and child datasets)
sh omni/ssd-storage/reconcile.sh sebalabs-kosmos-a apply
```
