# Omni cluster lifecycle

[`cluster.sops.yaml`](cluster.sops.yaml) is the desired Omni cluster template.
The `ControlPlane` and `Workers` documents list explicit Omni machine UUIDs.
Each member has a `Machine` document for install targets, labels and
machine-specific patches. Keep shared properties in the machine set and
cluster defaults in `Cluster`. Labels do not allocate machines.

Use the enrolled Omni machine UUID, not an IP address, MAC, or iDRAC service
tag. Compare it with the [iDRAC inventory](../ansible/idrac-inventory.yml) and
live `MachineStatus` before adding or replacing a member. Treat UUIDs as
private hardware identifiers; keep them in the encrypted template.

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

The `ssd-storage` Workers set is deliberately empty. It preserves the
cluster extensions and adds `siderolabs/zfs` because extensions at machine-set
scope replace the cluster list. The shared patch loads the ZFS kernel
module; it does not provision data pools.

[`r740xd-machine.sops.yaml`](r740xd-machine.sops.yaml) is the deferred Machine
document, not an input to normal template sync. It carries the layout label,
the WWID-scoped boot RAID1 patch and an `install.diskSelector` matching only
`/dev/disk/by-id/md-name-talos:boot`. The [boot RAID1 runbook](../ansible/IDRAC.md#talos-boot-raid1-layout-draft)
uses a machine-scoped bootstrap patch on the generic RAM image and sets the
same selector in `MachineInstallDiskConfig` before allocating the machine.
Never use Auto or select an array member.

For an approved installation, first verify that `MDArrayStatus` is `ready`
and `MachineInstallDiskStatus` selects the mirror. Then move the decrypted
`Machine` document into `cluster.sops.yaml` via its SOPS editor and add its
UUID to `ssd-storage.machines` in the same edit. After verifying that the
installed node's active config contains the template-managed RAID and
kernel module documents, remove `500-r740xd-8zp4n83-boot-raid-bootstrap` so
the temporary machine-scoped patch doesn't override the cluster template.

## Validate, preview, apply, verify

Use the pinned development environment and current Omni login for previews.
Edit the encrypted template with `just sops edit omni/cluster.sops.yaml`.
Keep nonsecret reusable patches in `omni/patches/` and private values and
machine UUIDs in SOPS.

```sh
just omni-cluster
just omni-cluster your-omni-context validate
just omni-cluster your-omni-context apply
just omni-cluster your-omni-context verify
```

`validate` decrypts and checks the template offline. `preview` shows the
native Omni diff and any migration blockers. `verify` checks the persisted
template and reports cluster status without waiting.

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
