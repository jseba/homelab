# Omni cluster lifecycle

[`cluster.yaml`](cluster.yaml) is the desired Omni cluster template.
The `ControlPlane` and `Workers` documents list explicit Omni machine UUIDs.
Each member has a `Machine` document for install targets, labels and
machine-specific patches. Keep shared properties in the machine set and
cluster defaults in `Cluster`. Labels do not allocate machines.

Use the enrolled Omni machine UUID, not an IP address, MAC, or iDRAC service
tag. Compare it with the [iDRAC inventory](../ansible/idrac-inventory.yml) and
live `MachineStatus` before adding or replacing a member.

## Deterministic hostnames and capability labels

Every node in `kosmos-a` pins its hostname in its machine-scoped Omni patch via
`HostnameConfig` (`auto: off`), adopting its existing generated name as
permanent so reprovisioning or wiping `STATE` does not change Kubernetes Node,
LINSTOR, or bound `local` PV identities:

- Control plane: `talos-rkz-x08` ([`talos-rkz-x08-config.yaml`](patches/talos-rkz-x08-config.yaml))
- R640 workers: `talos-87f-5l9`, `talos-ckb-axc`, `talos-h5q-d7w`,
  `talos-nr3-a2u`, `talos-x9q-80x` (pinned in their respective
  `<hostname>-config.yaml` patches)
- SSD storage worker: `talos-yl7-iyo` ([`talos-yl7-iyo-config.yaml`](patches/talos-yl7-iyo-config.yaml))
- HDD storage worker: `talos-ng8-g89` ([`talos-ng8-g89-config.yaml`](patches/talos-ng8-g89-config.yaml))

Capability labels use the `k8s.jseba.dev/` prefix and are declared in both the
Omni template (`Workers` and `Machine` `labels:`) and Talos `KubeNodeConfig`
patches (since Omni does not automatically sync `MachineSet`/`MachineSetNode`
labels to Kubernetes `Node` objects):

| Scope | Label | Meaning |
| --- | --- | --- |
| `Workers` (R640) | `k8s.jseba.dev/worker-pool=r640` | General R640 compute worker pool (VictoriaLogs affinity) |
| `Workers` (R640, `ssd-storage`) | `k8s.jseba.dev/local-path-ssd=true` | Dedicated XFS `/var/mnt/local-path` partition (`local-path-ssd` topology) |
| `Workers` (`ssd-storage`, `hdd-storage`) | `k8s.jseba.dev/zfs=true` | Node runs the `siderolabs/zfs` extension and ZFS kernel module |
| `Workers` (`ssd-storage`) | `k8s.jseba.dev/worker-pool=ssd-storage` | R740xd SSD storage worker pool |
| `Workers` (`hdd-storage`) | `k8s.jseba.dev/worker-pool=hdd-storage` | R740xd HDD storage worker pool |
| `Machine` (6 VLAN 240 workers) | `k8s.jseba.dev/storage-vlan-240=true` | VLAN 240 (`DRBD_STORAGE`) interface present (Cilium bypass & Piraeus path) |
| `Machine` (6 Piraeus workers) | `k8s.jseba.dev/piraeus=diskful\|diskless` | Piraeus/LINSTOR satellite membership |
| `Machine` (2 L2 announcers) | `k8s.jseba.dev/l2-announcer=true` | Cilium L2 Announcement policy target (`private-workloads`) |
| `Machine` (`talos-87f-5l9`) | `k8s.jseba.dev/prometheus=true` | Prometheus workload placement |
| `Machine` (`talos-yl7-iyo`) | `k8s.jseba.dev/zfs-pool-r04-hgst=true` | Owner of the `r04-hgst` ZFS pool (`LinstorSatelliteConfiguration`, SSD reconcile) |
| `Machine` (`talos-ng8-g89`) | `k8s.jseba.dev/zfs-pool-kosmos-hdd=true` | Owner of the `kosmos-hdd` ZFS pool (HDD reconcile & monthly scrub) |

Sync the Omni template and confirm the `k8s.jseba.dev/*` labels are present on
live Kubernetes `Node` objects before applying label-targeted manifests.

## Migration from class allocation

The template records the existing one R640 control-plane member and five R640
workers in their current sets. It keeps the live R640 volume and uplink
patches at worker-set scope. The repository no longer reconciles standalone
`MachineLabels` or `MachineClass` resources.

**Do not sync this conversion to a populated class-based set.** [Omni
v1.13.3 rejects changing its allocation mode][omni-mode-guard], even with
exactly the same UUIDs. A native diff is not proof that the backend will
allow the transition. The wrapper reports the blocking sets in preview and
refuses apply while any such set has members.

Keep live classes and members in place until there is a supported cutover
or a separately reviewed replacement plan. Do not empty class-based sets
just to bypass this check: [removing a member can wipe its disks][omni-scale].
This is especially risky for the single control-plane member. Do not delete
the old live classes while any machine set references them.

[omni-mode-guard]: https://github.com/siderolabs/omni/blob/v1.13.3/internal/backend/runtime/omni/validations/machine_set.go#L126-L150
[omni-scale]: https://docs.siderolabs.com/omni/cluster-management/scale-your-cluster/scale-a-cluster-up-or-down

## R740xd onboarding

The `ssd-storage` Workers set contains the R740xd, currently `talos-yl7-iyo`.
It preserves the cluster extensions and adds `siderolabs/zfs` because
extensions at machine-set scope replace the cluster list. The shared patch
loads the ZFS kernel module; it does not provision data pools.

[`r740xd-machine.sops.yaml`](r740xd-machine.sops.yaml) is the deferred Machine
document, not an input to normal template sync. It carries the layout label,
the WWID-scoped boot RAID1 patch and an `install.diskSelector` matching only
`/dev/disk/by-id/md-name-talos:boot`. The [boot RAID1 runbook](../ansible/IDRAC.md#talos-boot-raid1-layout-draft)
uses a machine-scoped bootstrap patch on the generic RAM image and sets the
same selector in `MachineInstallDiskConfig` before allocating the machine.
Never use Auto or select an array member.

For an approved installation, first verify that `MDArrayStatus` is `ready`
and `MachineInstallDiskStatus` selects the mirror. Then add the decrypted
`Machine` document and its UUID to `ssd-storage.machines` in the template using
the protected version update procedure below. After verifying that the
installed node's active config contains the template-managed RAID and
kernel module documents, remove `500-r740xd-8zp4n83-boot-raid-bootstrap` so
the temporary machine-scoped patch doesn't override the cluster template.

The [SSD worker patch](patches/ssd-storage-config.yaml) caps
`EPHEMERAL` at 200 GB and allocates the remaining space to Local Path on
the same boot mirror. Talos does not shrink an existing XFS partition.
Before a reset, drain the worker, confirm no claims or attachments depend
on it, export the LINSTOR metadata off-node, and record both ZFS pool
GUIDs. On Omni-managed Talos, a direct `EPHEMERAL` reset may be denied.
Use the [managed worker removal and re-enrollment][omni-wipe] only after
confirming the reset targets reside on the boot mirror and the install
selector still resolves to it. It resets `STATE` as well as `EPHEMERAL`.
Do not wipe user disks. The machine-scoped network patch pins the
R740xd hostname so wiping `STATE` does not change its LINSTOR identity.
Verify the mirror, both volume mounts, pool GUIDs and Piraeus I/O before
enabling Local Path or scheduling storage workloads.

[omni-wipe]: https://docs.siderolabs.com/omni/cluster-management/wipe-a-machine

## Storage VLAN on workers

The [switch configuration](../ansible/README.md#storage-vlan-on-workers)
isolates VLAN 240 to the six Piraeus workers. `talos-rkz-x08`, the sole
control plane, stays off the storage VLAN. The VLAN uses MTU 1500 and has
no DHCP, gateway, or resolver. Kubernetes node IPs remain in `172.16.0.0/16`.
The R740xd patch explicitly keeps DHCPv4 on `ens6f1np1` with its existing
MAC client identifier and route metric. The R640s already have explicit
DHCP on `r640-uplink`.

| Host | VLAN interface | Storage address | 7050S port |
| --- | --- | --- | --- |
| `talos-yl7-iyo` (R740xd storage) | `ens6f1np1.240` | `192.168.240.10/28` | Ethernet21 |
| `talos-x9q-80x` | `eno1np0.240` on `r640-uplink` | `192.168.240.11/28` | Ethernet25 |
| `talos-h5q-d7w` | `eno1np0.240` on `r640-uplink` | `192.168.240.12/28` | Ethernet23 |
| `talos-87f-5l9` | `eno1np0.240` on `r640-uplink` | `192.168.240.13/28` | Ethernet22 |
| `talos-ckb-axc` | `eno1np0.240` on `r640-uplink` | `192.168.240.14/28` | Ethernet24 |
| `talos-nr3-a2u` | `eno1np0.240` on `r640-uplink` | `192.168.240.9/28` | Ethernet27 |

1. Apply the separately approved switch expansion, then verify the original
   trunks and native VLAN 1 are unchanged.
2. Preview and apply the [Cilium node override](cilium/storage-vlan-240.yaml):

   ```sh
   kubectl --context sebalabs-kosmos-a apply --server-side --dry-run=server \
     -f omni/cilium/storage-vlan-240.yaml
   kubectl --context sebalabs-kosmos-a apply --server-side \
     -f omni/cilium/storage-vlan-240.yaml
   ```

   The override allows VLAN 240 through the Cilium BPF filter and excludes
   tagged interfaces from its native device list without disabling
   uplink detection. Restart only the newly admitted agents, one at a time.
   Wait for the replacement Pod and node to be Ready and check the three
   override keys in `/tmp/cilium/config-map` before proceeding.
3. Run `just omni-cluster sebalabs preview`. For the worker expansion, expect
   only three new machine-scoped `ConfigPatch` resources. Apply through the
   same wrapper, then verify each new storage address and connected route
   and that management IPs and default routes are unchanged. The patches
   also load DRBD TCP from the installed Talos extensions.
4. Restart each new agent serially again once the tagged interface exists.
   Cilium's [startup filter](https://docs.cilium.io/en/v1.20/configuration/vlan-802.1q/)
   can compile the bypass for the parent only after the interface exists.
   Check the original uplink and absence of the storage VLAN interface
   in `cilium-dbg status --verbose`. Do not restart the full DaemonSet
   or the established storage agents. Test source-bound TCP and 1472-byte
   IPv4 DF ping before [admitting the new clients to Piraeus](piraeus/README.md#add-diskless-clients).

Rollback new members in reverse order, only after detaching their workloads:
remove them from Piraeus, then remove their Omni patch references and verify
the corresponding patch deletions, remove their Cilium selector entries and
restart their agents serially, then revert only their switch trunk membership.
Do not delete the shared VLAN or Cilium override during an expansion rollback.

## HDD storage worker

`hdd-storage` is the worker set for `idrac-4G0ZJ93`. The set preserves the
cluster extensions and adds `siderolabs/zfs` and its kernel-module config.
It does not create a data pool or deploy a CSI driver.

The `RAIDArrayConfig` in [`talos-ng8-g89-config.yaml`](patches/talos-ng8-g89-config.yaml) matches only the two
120 GB Micron SSDs in bays 10–11 by the **Talos** WWIDs. The PERC H330 Mini
reports NonRAID raw devices and advertises different Redfish identifiers.
Reconcile the SSD serials against Talos before applying the patch. The six
20 TB HDDs in bays 0–5 are not part of this array.

Use the machine-scoped maintenance bootstrap procedure above and verify
that the mirror—not either SSD or an HDD—is the only install target before
assigning the worker. Check the actual firmware order again after install.
Do not use a broad template sync if the preview includes unrelated changes.
See [HDD storage research](../docs/hdd-storage-research.md) for the pool
expansion and S3/RWX options.

Initial acceptance: `talos-ng8-g89` boots Talos v1.14.5 from the SSD mirror
and is Kubernetes Ready. Talos reports both mirror members present and sync
idle (`md127`, `[2/2] [UU]`, `degraded=0`). Individual-member cold boots have
not been tested. The node runs on a single active PSU in the residential rack
(no secondary power feed is available, so the iDRAC PSU 2 no-input warning is
expected). See [HDD ZFS pool management](hdd-storage/README.md) for dataset
reconciliation, mount markers, and monthly scrubs.

## Storage VLAN host pilot

The template stages two machine-scoped Talos patches after the
[switch pilot](../ansible/README.md#storage-vlan-pilot). Both use VLAN 240 at
MTU 1500. Neither configures DHCP, a gateway, or a resolver on the VLAN.
Kubernetes continues to select node IPs from `172.16.0.0/16`.
Adding a VLAN disables Talos's implicit DHCP. The R740xd patch explicitly
keeps DHCPv4 on `ens6f1np1` with its existing MAC client identifier and
route metric. The R640 already has explicit DHCP on `r640-uplink`.

| Host | VLAN interface | Storage address |
| --- | --- | --- |
| `talos-yl7-iyo` (R740xd storage) | `ens6f1np1.240` | `192.168.240.10/28` |
| `talos-x9q-80x` (R640 client) | `eno1np0.240` on `r640-uplink` | `192.168.240.11/28` |

Preview the [Cilium node override](cilium/storage-vlan-240.yaml) first:

```sh
kubectl --context sebalabs-kosmos-a apply --server-side --dry-run=server \
  -f omni/cilium/storage-vlan-240.yaml
```

It allows VLAN 240 through the uplinks' Cilium BPF filter on the two pilot
nodes only. It excludes the VLAN interfaces from Cilium's native device list
without turning off automatic detection for the existing uplinks.
The switch trunk group remains the L2 isolation boundary.

After approval, apply the same file without `--dry-run=server`. Restart only
the Cilium agent Pod on `talos-x9q-80x`, then on `talos-yl7-iyo`. For each,
wait for the replacement Pod to be Ready before proceeding. Verify the
three override keys in `/tmp/cilium/config-map` and check
`cilium-dbg status --verbose` for the existing uplink and the absence of the
storage interface. Do not restart the full DaemonSet. The
[per-node override](https://docs.cilium.io/en/v1.20/configuration/per-node-config/)
is independent of the already-applied Omni one-time manifest.

Once both agents are ready with the override, run
`just omni-cluster sebalabs preview` before syncing Talos. Expect exactly two
new machine-scoped `ConfigPatch` resources.

After apply, confirm both nodes retain their management IPs and default routes
and stay Ready. Verify the VLAN interfaces, addresses and connected route
using Talos. Once both VLAN interfaces exist, restart the same two agents
serially again. Cilium's [startup filter](https://docs.cilium.io/en/v1.20/configuration/vlan-802.1q/)
can compile the bypass for the parent uplink only after the tagged interface
exists. Verify both agents are Ready and still exclude the storage interfaces,
then test source-bound TCP and 1472-byte IPv4 DF ping in both directions.
To roll back the Talos stage, remove only these two patch references and
review the two corresponding patch deletions before sync.
To roll back Cilium after the host VLANs are gone, delete the node override
and restart the same two agent Pods serially.

## Local Path Provisioner

[`local-path-ssd`](local-path/storage.yaml) is a non-default, `Retain`
StorageClass for workloads with their own replication. It provisions
node-affine `local` PVs after a consumer is scheduled. It is not shared
storage, does not enforce the PVC's requested size, and does not move
data when a node fails. Monitor free bytes and inodes on each worker.

The five R640 workers have about 1.4 TB each on the XFS `u-local-path`
partition (`/dev/sda5`). The R740xd allocates about 598 GB on its boot
mirror. Both layouts mount the volume at `/var/mnt/local-path`. The
control plane and HDD-storage worker are excluded. Do not put local claims
on `/var` or shrink live partitions to admit a node. None of this changes
`piraeus-hgst`.

From the repo root in `devenv shell`, verify Talos `VolumeStatus` and
`MountStatus` before initializing the marker and applying the manifest:

```sh
k() { kubectl --context sebalabs-kosmos-a "$@"; }
yq -N 'select(.kind == "Namespace")' omni/local-path/storage.yaml | k apply --server-side -f -
sh omni/local-path/mark-ssd.sh sebalabs-kosmos-a \
  talos-87f-5l9 talos-ckb-axc talos-h5q-d7w talos-nr3-a2u talos-x9q-80x
# Set this from the R740xd's ready u-local-path VolumeStatus location after
# checking that its parent is the boot mirror and MountStatus shows XFS.
sh omni/local-path/mark-ssd.sh sebalabs-kosmos-a "talos-yl7-iyo=$r740xd_local_path_device"
k apply --server-side --dry-run=server -f omni/local-path/storage.yaml
k apply --server-side -f omni/local-path/storage.yaml
k -n local-path-storage rollout status deploy/local-path-provisioner
```

Only `local-path-storage` permits the helper's host bind mount. Do not
grant workload users rights to create Pods or edit the ConfigMap there.
Setup and teardown require the dedicated XFS mount and its root-owned
marker. Keep the default flat PVC path; the helper mounts only the
immediate parent directory. The local volume plugin does not recreate
missing volume directories. After maintenance or a reboot, confirm the
Talos mount and marker before returning a worker to workloads.

To add a worker, verify its dedicated device and marker (`mark-ssd.sh`), then
ensure it carries `k8s.jseba.dev/local-path-ssd=true` (inherited automatically
from the R640 and `ssd-storage` `Workers` sets). `local-path-config` uses
`DEFAULT_PATH_FOR_NON_LISTED_NODES` and relies on `allowedTopologies` plus the
setup script's XFS and marker verification to guard provisioning. Note that
`StorageClass.allowedTopologies` is immutable in Kubernetes; switching an
existing `local-path-ssd` StorageClass to label-based topology requires deleting
and recreating the `StorageClass` object (existing bound PVs and PVCs are
unaffected).
For validation, schedule a disposable RWO filesystem PVC on each added
node and check that the PV is `local`, its node affinity is correct, and
data survives a pod remount. Reclaim only the test PVs explicitly; workload
PVC deletion leaves retained data on disk.

## Operator CLI versions

Devenv pins the official Sidero `omnictl` and `talosctl` release binaries by
tag and platform SHA-256 in [`devenv.nix`](../devenv.nix). When an Omni or Talos
upgrade converges, update the corresponding tag and hashes from its upstream
release. The devenv smoke check verifies the installed clients without contacting
Omni or Talos.

From the devenv shell, check the pins against live versions on demand:

```sh
just cli-versions-check your-omni-context your-talos-context 192.0.2.10 192.0.2.11
```

Use contexts from your Omni and Talos client configurations, and pass every
Talos node you want to check as a separate IP or hostname argument. The check
uses your existing authentication, reads versions only, and exits nonzero if
any target differs from its pin or cannot be checked. Expect mismatches during
a Talos rolling upgrade; the check does not install updates or change the
cluster.

## Private workload Gateway

The [workload endpoint pilot](workload-endpoints/README.md) uses the reserved
LAN VIP `172.16.80.17` and Cilium Layer 2 Announcements. The runbook covers
the Cilium rollout, disposable HTTP backend and LAN reachability checks.

## Validate, preview, apply, verify

For `kosmos-a` workload Gateway deployment and recovery, see the
[Cilium rollout and withdrawal runbook](workload-endpoints/README.md).

Use the pinned development environment, a Google CLI login authorized to read
the pinned Cilium render, and a current Omni login for previews. Keep the
cluster template in [`cluster.yaml`](cluster.yaml) and nonsecret reusable
patches in `omni/patches/`. The exact Cilium Helm render contains generated
Hubble/CA TLS `Secret` keys and is stored as gzip-compressed bytes in
`kosmos-a-cilium-render`, pinned in [`bootstrap-secrets.json`](bootstrap-secrets.json).
The wrapper stages `cluster.yaml`, `omni/patches/`, and the pinned Cilium render
into a private temporary directory; do not rerender Cilium for routine preview
or verification.

To update `kosmos-a-cilium-render`, use an encrypted workstation and a private directory
(`umask 077`, directory mode 0700, xtrace disabled, cleanup on exit). Download
the currently pinned numeric version with `gcloud secrets versions access`
using the explicit project and `--out-file`, then decompress it there. Edit
the plaintext privately, compress with `gzip -n`, and upload with `gcloud
secrets versions add` using `--project` and `--data-file`. Read back the new
numeric version to a separate private file and compare decompressed bytes
with `cmp -s`. Change the local decimal version pin in `bootstrap-secrets.json`,
then review the resulting preview before committing the pin; never use `latest`.
Do not expose plaintext Cilium render or preview output.
Retain previous Google versions and protected copies for rollback. If Google
is unreachable, recover using the pre-cutover commit and offline age identities,
not an automatic fallback.

```sh
just omni-cluster
just omni-cluster your-omni-context validate
just omni-cluster your-omni-context apply
just omni-cluster your-omni-context verify
```

`validate` stages `cluster.yaml` with the pinned Cilium render and validates the
template without contacting the Omni server. `preview` shows the native Omni diff
and any migration blockers. `verify` checks the persisted template and reports
cluster status without waiting.

`apply` requires a review of the diff and typing `apply`. It revalidates the
staged template and live diff before sync, ignoring only timestamps generated
for newly created resources. Template sync can remove resources shown as
deleted. Do not edit Omni concurrently or use raw template sync to bypass
the migration guard.

Decrypted files, staged patches, and diffs stay in a private temporary
directory and are removed on exit. Do not publish preview or verification
output: it can contain machine UUIDs and decrypted patch values.

If the plan changed or a write partly succeeded, inspect live state and
review a new preview before proceeding.
