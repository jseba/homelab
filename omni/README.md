# Omni cluster lifecycle

The classes select **already enrolled** Dell PowerEdge R640s. Omni allocates
and installs them when a cluster references those classes. The R740xd and
any control-plane migration are separate operations.

| User label | Source | Purpose |
|---|---|---|
| `kosmos/manufacturer` | Redfish `ComputerSystem.Manufacturer`, normalized to `dell` | Both selectors |
| `kosmos/model` | iDRAC inventory, checked against Redfish `ComputerSystem.Model`, normalized to `poweredge-r640` | Both selectors |
| `kosmos/placement` | `omni_placement` in the [iDRAC inventory](../ansible/idrac-inventory.yml) | Control plane requires `control-plane`; workers must not have that value |

Omni's machine UUID is required as the resource ID, not a new label. UUID
matching and service-tag checks stay in the [iDRAC inventory and Redfish
preflight](../ansible/idrac-inventory.yml). The three labels above are the
entire allowlist: no service tags, serials, addresses, MACs, or free-form labels.
[`machine-classes.yaml`](machine-classes.yaml) has one AND selector per class.
An enrolled, verified R640 without a placement label matches the worker class.
Both classes still require Dell and PowerEdge R640 labels. An unenrolled server gets no labels.

These R640s use firmware SMBIOS UUIDs. All four inventory UUIDs encode their
Dell service tags; they are hardware identifiers, not credentials. Keep the
inventory access-restricted. Do not duplicate UUIDs in placement policy or
commit generated manifests. A reboot or Talos reinstall does not change the
firmware UUID. Verify it after a board replacement or an
[explicit Talos UUID override](https://github.com/siderolabs/talos/issues/7694).

## Review placement policy

Use the pinned development environment (`omnictl`, `ansible-playbook`, Mike
Farah `yq`, and Python 3), existing SOPS access, and your current Omni login.
A read such as `omnictl get machinestatus` will prompt for browser login if the
cached key has expired. Use the same Omni context and account throughout.

After checking the current Omni inventory, set `omni_placement: control-plane`
on exactly one R640 inventory host. Omit `omni_placement` on workers. The
designated control plane must be connected in maintenance mode and available
to Omni before initial allocation, with a selectable disk reported by
`MachineInstallDiskStatus`. Once assigned, verify it by its machine UUID,
target cluster, and control-plane role; it is no longer `available`. Review the
install target before creating the cluster. PSU telemetry is advisory.

PXE-booted nodes can remain in maintenance mode. [Omni installs Talos on
allocation to the cluster](https://docs.siderolabs.com/omni/omni-cluster-setup/select-the-install-disk);
an existing UEFI disk boot entry and a standalone Talos install are not
prerequisites. Verify persistent boot as part of cluster provisioning, not
class creation. The initial mapping reserves one interim R640 for the control
plane; the other verified R640s are worker candidates.

The repo owns the full `MachineLabels` resource, and the UI is a view.
Preview omits the retired `kosmos/service-tag` key and stops on other unapproved
existing keys. Review their removal explicitly rather than adopting their values.
If preflight flags stale placement on an unverifiable machine, halt provisioning
and review explicit removal from its actual label source before retrying. A
failed preview does not quarantine the machine or change anything in Omni.

## Validate, preview, apply, verify

[`cluster.sops.yaml`](cluster.sops.yaml) is the desired Omni cluster template,
including any per-machine documents that reference hardware UUIDs. Edit it
with `just sops omni/cluster.sops.yaml`. Keep sensitive patch values inline
in this encrypted template; the ordinary YAML in `patches/` is for
non-sensitive patches. The generic class definitions do not contain hardware
IDs and stay in plaintext. The existing iDRAC inventory remains a separate,
access-restricted Ansible input.

```sh
just omni-cluster
just omni-cluster your-omni-context validate
just omni-cluster your-omni-context apply
just omni-cluster your-omni-context verify
```

`validate` decrypts and checks the template offline. The default `preview`
checks identity, placement, disk readiness where needed, and drift in both
machine resources and cluster configuration. `verify` checks persisted
classes, labels, selector membership, and cluster template drift, then
reports current cluster status without waiting. It does not require a
provisioned control plane to become unassigned again.

`apply` requires an interactive review of both diffs and typing `apply`. It
stages the input again, checks for drift, applies only changed classes and
labels, then runs native template sync if the cluster template changed.
The recheck ignores only timestamps generated for resources not yet created.
If it stops, it lists the changed input or review files and shows any changes
to the reviewed diffs. It does not print the decrypted input files.
Template sync can remove resources shown as deleted. Do not edit Omni
concurrently; apply and sync are not one transaction.

Decrypted files, staged patches, and diffs stay in a private temporary
directory and are removed on exit. Do not publish preview or verification
output: it can contain machine UUIDs and decrypted patch values.

If the plan changed, review the new plan rather than applying it. If a write
partly succeeds or Omni has not reconciled labels yet, inspect live state
before proceeding.
