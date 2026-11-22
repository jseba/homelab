# Dell iDRAC9 settings

This standalone root owns the fixed Manager attribute maps captured in
`baselines/<inventory_hostname>.json`, RAID0 virtual disks on the initially
provisioned R640s and the R640 HTTP BIOS/boot-order policy. Ansible exclusively
owns accounts and explicit one-time boot/power operations.

Endpoints and the administrator name come directly from
`../../ansible/idrac-inventory.yml`; do not maintain another device catalog.
Credentials are ephemeral SOPS values used only in provider configuration, never
resource arguments or outputs. The five inventory hosts explicitly allow their
self-signed certificates; this is not certificate identity verification.

Account and encrypted-credential setup: [Ansible iDRAC runbook](../../ansible/IDRAC.md).

## Prerequisites and capture

Use OpenTofu >= 1.13.0, < 1.14.0, SOPS, jq, the repository age identities, and the
root `just` commands. Persist real encrypted account credentials before device
mutation. The default credentials file is
`ansible/group_vars/idracs.sops.yaml`; `-var secrets_file=/absolute/path` can select
another encrypted file. Never put credentials in tfvars or shell arguments.

Provision and verify automation Administrator access and recovery root through
`ansible/idrac.yml` first. Firmware must be supported iDRAC9 6.x or 7.x. Capture
actual writable settings only, using the explicit read-only baseline path:

```sh
just ansible-playbook idrac.yml -i idrac-inventory.yml --tags idrac_baseline
```

Capture requires already-working automation Administrator access, never falls
back to root, and refuses to overwrite existing baseline files. The initial
ownership group is `Time.1.Timezone`, `NTPConfigGroup.1.NTPEnable`, and
`NTPConfigGroup.1.NTP1` through `NTPConfigGroup.1.NTP3`. Each value must exist,
be non-null, and be writable in the device's advertised registry. Empty strings
are valid and preserved. Files contain only sorted string-valued attribute maps.
Missing or malformed baselines, empty maps, null/non-string values, and `Users.*`
keys are errors. Unreachable or unsupported devices remain explicit incomplete
adoptions; never fabricate baselines or remove inventory hosts to pass validation.
Subsequent desired setting changes are deliberate baseline edits, not recaptures.

## Encrypted state and key

`state-key.sops.yaml` is an independent, persistent, SOPS-encrypted random
32-byte (64 hexadecimal character) passphrase, encrypted to the repository's
recipients including offline recovery. Keep it with the encrypted state; never
replace it to bypass a decryption failure or reuse Kanidm's key.

Always invoke `just tofu-idrac`, which supplies the key without shell tracing,
uses restrictive permissions, and refuses to override nonempty `TF_ENCRYPTION`.
`IDRAC_TOFU_STATE_KEY_FILE` may select an existing **absolute** key-file path.
State and saved plans enforce native AES-GCM encryption from their first write;
there is no plaintext fallback. Do not run bare `tofu` commands against this root.

If creating this root in a fresh checkout where the key has never existed, use
this once from repository root (never regenerate an established key):

```sh
set +x
set -euo pipefail
umask 077
set -o noclobber
python3 -c 'import json,secrets; print(json.dumps({"passphrase": secrets.token_hex(32)}))' |
  sops --encrypt --input-type json --output-type yaml \
    --filename-override tofu/idrac/state-key.sops.yaml /dev/stdin \
    > tofu/idrac/state-key.sops.yaml
```

## Read-only Manager adoption

After all five real snapshots and credentials exist:

```sh
just tofu-idrac init
just tofu-idrac validate
```

Commit this root's generated `.terraform.lock.hcl`. Provider versions are exact:
`dell/redfish` 1.6.1 and `carlpett/sops` 1.4.1. **Do not upgrade to Redfish
1.6.2**: its Read implementation retains prior state when live values differ,
masking external drift. Version 1.6.1 reads live non-null values correctly.
Absent/null attributes still have provider limitations: absence/null may retain
prior values rather than report drift. Baseline capture rejects them initially,
but this is not a guarantee of drift detection if firmware later removes an
attribute or returns null. Never suppress differences with `ignore_changes`.

Import each Manager-attribute resource with its exact baseline key list, never
ordinary creation (which PATCHes) or unfiltered import (which imports all attributes):

```sh
for host in idrac-4G0ZJ93 idrac-1VNN543 idrac-B6JKZC3 idrac-7BM0G73 idrac-C0VTH63; do
  import_id=$(jq -cn --arg host "$host" \
    --slurpfile baseline "tofu/idrac/baselines/$host.json" \
    '{redfish_alias: $host, attributes: ($baseline[0] | keys)}')
  just tofu-idrac import "redfish_dell_idrac_attributes.this[\"$host\"]" "$import_id"
done
mkdir -p tofu/idrac/.plans
just tofu-idrac plan -target=redfish_dell_idrac_attributes.this -out=.plans/adopt.tfplan
just tofu-idrac show .plans/adopt.tfplan
```

Review for **no attribute-value changes**, no account management, and no
power/reset/boot operations. Import may normalize optional connection fields to
empty strings/false. Only a reviewed connection-only normalization with unchanged
settings may be applied; it may PATCH the same selected values. Do not insert
fake endpoint credentials or ignore drift to hide that diff.

The computed resource `id` may also become unknown in that same normalization
plan. The [pinned implementation](https://raw.githubusercontent.com/dell/terraform-provider-redfish/v1.6.1/redfish/provider/resource_redfish_dell_idrac_attributes.go)
imports it as `importId` and sets the canonical Redfish attribute path during
Update. This is provider bookkeeping, not an attribute-value change; it does not
authorize resource creation/deletion or any additional setting changes.

```sh
# Only after review, if connection normalization is necessary:
just tofu-idrac apply .plans/adopt.tfplan
just tofu-idrac plan -target=redfish_dell_idrac_attributes.this -detailed-exitcode
just tofu-idrac state list
```

Expect exit 0 and five `redfish_dell_idrac_attributes.this[...]` instances. The
local `terraform_data.catalog` guard validates even an empty catalog; it has no
device-side behavior.

## R640 HTTP boot policy and staged adoption

The flat `idracs.hosts` catalog remains the five-host Manager scope. R640 BIOS
resources select `idrac_model: R640`; the catalog guard requires exactly matching
`idrac_r640` child membership, unique host boot MACs/system UUIDs, and that group's
selected NIC FQDD. Missing identities are errors, not reasons to skip a host.
The R740XD is not part of this boot policy.

`redfish_bios.r640` owns only the nine explicit HTTP/placeholder/PXE keys in
`bios.tf`. Use normal reviewed creation, **not** unfiltered BIOS import. The pinned
native provider compares current values, PATCHes changed keys, resets, waits for
the BIOS job, and refreshes live values. Persistent BIOS and order configuration
must never be duplicated by Ansible, shell hooks, or Manager attribute maps.

Do not apply the full root during initial adoption: all four BIOS instances are
declared, while boot-order instances appear only when reviewed files exist.
Absence of an order file is a temporary adoption stage, not completed enrollment.
Never remove a reviewed file to suppress drift. Final acceptance requires all
four files and all eight BIOS/order resource instances.

**Hardware exception, 2026-11-21:** `idrac-1VNN543` rejected power-up at the
hardware level: Lifecycle `CPUA0023` and SEL report **CPU 1 is absent**, six seconds
after the accepted power-up request. It remains off with its one-time BIOS Setup
override armed; no persistent BIOS/order apply was attempted. Physical CPU
detection repair is required before resuming that host. The operator selected
`idrac-7BM0G73` as the replacement canary, followed by `idrac-B6JKZC3` and
`idrac-C0VTH63`; this exception does not constitute four-host convergence.

**Canary checkpoint, 2026-11-22:** `idrac-7BM0G73` has all nine live BIOS
policy values and both native BIOS/boot-order resources adopted. The approved temporary
`SetBootOrderFqdd1`/`SetBootOrderFqdd2` seed used the inventoried RAID controller
and actual HTTP FQDD. Job `JID_953309532040` completed at 100%, but both command
attributes self-cleared to `""`, producing provider 1.6.1 inconsistent-result
errors. The command keys were removed and a fresh reviewed native cleanup applied
without another reset or configuration job. Do not retry the seed plan.

The firmware UEFI sequence and Redfish BootOptions contain only `Boot0002`
(HTTP Device 1), recorded in the reviewed canary order file. The PERC has two
physical drives and zero virtual volumes; no storage was initialized.
[Dell's 14G boot-options paper, section 3.2.3](https://dl.dell.com/manuals/all-products/esuprt_software/esuprt_it_ops_datcentr_mgmt/dell-management-solution-resources_white-papers12_en-us.pdf)
conditions HDD placeholder creation on finding a partition. The operator
therefore approved diskless enrollment, not creation of storage or boot IDs.

The guarded one-time boot loaded the pinned loader, HTTPS kernel/initramfs and
Talos v1.14.6 maintenance mode. Omni verified the matching UUID/MAC, connected,
maintenance and unassigned, with a connected Link. The override was consumed;
the targeted plan for both native resources returned **no changes**.

The earlier TLS `0216eb8f` failure was an unusable IPv6 cross-certificate path,
not a bad clock. After operator-approved RA disablement, three valid router
solicitations produced zero advertisements, and a fresh boot fetched the CA
cross-certificate over IPv4. DNS/DHCP remained available; the loader pin and
trust roots did not change. Existing clients may retain old RA-derived state.
The excluded R740XD remained off with its original `Boot0000`, `Boot0004`,
`Boot0005` order and disabled override.

After router live proof and working Omni read access, proceed one host at a time,
honoring the hardware exception above: current canary `idrac-7BM0G73`, then
`idrac-B6JKZC3` and `idrac-C0VTH63`. Inspect through `idrac-boot.yml`, use
`firmware_setup`, and observe BIOS Setup in the console before first adoption.
The operator-approved apply sequence now uses `arm_http`, not `arm_setup`,
immediately before each reviewed native provider apply. This requests HTTP boot
rather than holding System Setup open. Initial Talos boot can precede
the separate persistent-order apply; enrollment is not complete until both
resources, the reviewed current order, consumed override and Omni maintenance
status pass.

Disk entries always precede HTTP when present. The operator explicitly enabled
`idrac_boot_allow_diskless: true` for this R640 group: hosts with no disk boot
entry may use their complete actual HTTP-only order without creating a volume,
partition or synthetic boot option. The helper remains strict by default.
Discover and explicitly order newly provisioned disks before later disk boot;
an HTTP-only file is not a promise that future disks will be prioritized.

`just ansible-playbook -i idrac-inventory.yml idrac-boot.yml --limit "$host"`
defaults to GET-only `inspect`. Select an operation with `-e idrac_boot_action=...`:

| Action | One-time effect |
|---|---|
| `inspect` | Verify identity, firmware, pending work and jobs; report actual order and a read-only proposal, allowing diskless order only with explicit opt-in. |
| `firmware_setup` | Arm UEFI BIOS Setup once; power on or restart. Observe the console before continuing. |
| `arm_setup` | Arm UEFI BIOS Setup once without resetting; an inspection utility, not the normal provider-apply target. |
| `arm_http` | Arm HTTP once without resetting; may precede HTTP enablement or disk-order adoption. Requires correct existing NIC/network settings, reachable loader and no pending work/active jobs. |
| `boot_once` | Require the applied complete HTTP policy (disk-first when entries exist), no pending work/active jobs and a reachable loader; arm UEFI HTTP once and power on or restart. |

Check mode sends no PATCH/reset. Both the live BIOS boot mode and system override
mode must already be UEFI. Ansible writes only the one-time target and `Once`,
never the already-correct mode. It never writes persistent BIOS or order,
explicitly submits configuration jobs, clears pending work, or writes desired JSON.

Dell can generate BIOSConfiguration jobs in response to boot-override PATCHes.
Inspect those jobs and pending settings; never bypass the active-job guard.
Omitting an unchanged mode follows [Dell's own client](https://github.com/dell/dellemc-openmanage-ansible-modules/blob/679b094ee139f8900ba844721a8df116d33af962/plugins/modules/idrac_boot.py#L432-L434),
but does not establish that automatic jobs are prevented.
The loader probe defaults to `http://172.16.0.67/ipxe.efi`; override only its address
with `-e idrac_boot_loader_url=...` when using another deployment topology.

```sh
host=idrac-7BM0G73
mkdir -p tofu/idrac/.plans
just tofu-idrac plan -parallelism=1 "-target=redfish_bios.r640[\"$host\"]" "-out=.plans/$host-bios.tfplan"
just tofu-idrac show ".plans/$host-bios.tfplan"
# After reviewing the saved plan, arm HTTP without resetting:
just ansible-playbook -i idrac-inventory.yml idrac-boot.yml --limit "$host" -e idrac_boot_action=arm_http
just tofu-idrac apply -parallelism=1 ".plans/$host-bios.tfplan"
```

Each targeted plan must affect only the selected resource/host and catalog
bookkeeping, never other BIOS instances, Manager settings, or accounts. Initial
BIOS changes should be limited to HTTP enablement, HDD placeholder enablement,
and PXE disablement. Do not use a collection-wide BIOS dependency to sequence
orders: adoption deliberately consists of two separate per-host applies.

After BIOS apply, inspect the actual BootOptions and OEM indices. Review the
read-only proposed complete reference list and deliberately save it as
`boot-orders/<inventory_hostname>.json`. No example IDs are supplied: never guess
`BootXXXX` references or regenerate desired files on refresh. Keep every actual
disk (including USB) in its original relative order, then selected HTTP Device 1,
then remaining entries. Absence of disks requires explicit diskless opt-in;
otherwise require an actual disk/controller placeholder. Never initialize
storage or invent entries to satisfy ordering.

```sh
just tofu-idrac plan -parallelism=1 "-target=redfish_boot_order.r640[\"$host\"]" "-out=.plans/$host-boot-order.tfplan"
just tofu-idrac show ".plans/$host-boot-order.tfplan"
# Review and arm HTTP again without resetting:
just ansible-playbook -i idrac-inventory.yml idrac-boot.yml --limit "$host" -e idrac_boot_action=arm_http
just tofu-idrac apply -parallelism=1 ".plans/$host-boot-order.tfplan"
```

Order files must be nonempty JSON arrays of unique string `BootXXXX` IDs; nulls,
objects, malformed JSON/references, and duplicates fail preconditions. The native
provider additionally requires the complete ID set to match current options.
New/removed IDs require read-only rediscovery and explicit desired-file edits,
never live-order passthrough, `ignore_changes`, or state surgery.

On any job/reset failure or timeout, stop that host, inspect live settings/jobs
read-only, and create a fresh reviewed plan before retrying. Never clear pending
work or bypass persistent configuration ownership with API writes. A setup-held
BIOS job on `7BM0G73` remained at 34% until the native apply timed out; do not
repeat that reset target as a convergence test. The separately approved recovery
was exact-job scoped, not a reusable active-job bypass.

The [pinned BIOS helper](https://github.com/dell/terraform-provider-redfish/blob/v1.6.1/redfish/provider/resource_redfish_bios.go)
uses the same reconciliation path for creation and update. It PATCHes changed
values, then resets without first waiting for Dell's job to become Scheduled.
Its monitor checks TaskState, not Dell JobState; a timeout can also hide monitor
GET errors. Inspect the exact task, Dell job, current/pending values and LC state
instead of assuming the job failed or retrying the configuration.
On B6, job `JID_953925011689` remained Scheduled/0% after timeout, with a healthy
Starting task and enabled LC. The operator authorized one exact-job HTTP reboot
after scope verification; normal active-job guards remain unchanged.
That reboot completed the job at 100% with TaskState Completed/OK, cleared the
pending BIOS values, and reached unassigned Talos v1.14.6 maintenance with the
matching UUID/MAC in Omni. The one-shot recovery playbook was removed; native
adoption uses a fresh reviewed plan, not a replay of the timed-out plan.

C0 job `JID_954009661533` likewise remained Scheduled/0%, task Starting/OK,
while the console reached the old PXE failure/no-boot screen. The operator
separately authorized one exact-job HTTP reboot while the native apply was still
monitoring. Fresh identity, the exact pending map, task and sole active job were
checked before the single reset. It completed at 100% with TaskState Completed/OK;
the original native BIOS apply then succeeded without replaying configuration.
The temporary recovery playbook was deleted. Normal pending/job guards were not
relaxed.

After verified complete current order, `boot_once` can consume an HTTP override still
armed by a native adoption that needed no reset. Verify the matching UUID/MAC in
Omni as connected Talos v1.14.6, unassigned maintenance mode before the next host.
Preserve all disks and leave enrolled machines powered on.

The installed `omnictl` 1.12.4 JSON output uses lowercase field names, not
protobuf camelCase/snake_case. Project only safe fields; never print raw
MachineStatus because its schematic can contain join credentials:

```sh
just omnictl get machinestatus -o json | jq -c '
  (if type == "array" then .[] else . end) |
  {id:.metadata.id, connected:.spec.connected, maintenance:.spec.maintenance,
   cluster:(.spec.cluster // ""), talos_version:.spec.talosversion,
   nic_macs:[.spec.network.networklinks[] | .hardwareaddress]}'
```


After all four hosts converge, run a full untargeted encrypted plan with
`-parallelism=1 -detailed-exitcode`; require exit 0, all eight new resources, and
the five unchanged Manager resources. Prove live BIOS/order refresh only in an
isolated state copy: change recorded canary HTTP enablement to `__drift_probe__`
and change its recorded order (reverse multiple references, or duplicate its
sole real reference when diskless) while incrementing serial, without printing or
saving plaintext state. The copy's plan must show live values in `resource_drift`
and no desired device changes. Never apply that probe plan or alter real hardware
to test drift detection.

### Verified checkpoint: CPU repair deferred

`7BM0G73`, `B6JKZC3`, and `C0VTH63` are powered on in network-booted Talos
v1.14.6. Omni verified each matching system UUID and selected NIC MAC, connected,
unassigned maintenance mode, and a connected Link. Each host's two-resource
native plan has no changes; pending BIOS/OEM settings are empty and its one-time
override is consumed.

All three reviewed complete orders are HTTP-only under the explicit diskless
approval. No storage was initialized. New disk entries require rediscovery and
deliberate disk-first reordering before disk boot.

| Host | Actual reviewed order | Final capture (seconds) | Loader GETs | UDP 69 | RA | Kernel drops |
|---|---|---:|---:|---:|---:|---:|
| `idrac-7BM0G73` | `["Boot0002"]` | — | — | — | — | — |
| `idrac-B6JKZC3` | `["Boot0000"]` | 420 | 1 | 0 | 0 | 0 |
| `idrac-C0VTH63` | `["Boot0005"]` | 600 | 1 | 0 | 0 | 0 |

Canary boot evidence is recorded above; dashes are capture counts not recorded
here, not a missing canary boot proof. C0's fresh kernel/initramfs were followed
by a new maintenance console frame with 33-second uptime. A stale pre-reset
canvas is not fresh boot acceptance.

The full untargeted `.plans/pxe-checkpoint.tfplan` returned **exit 2**, solely
the creation of `redfish_bios.r640["idrac-1VNN543"]`. **Do not apply this
checkpoint plan while that host is deferred.** All five Manager resources are
unchanged; state contains three BIOS and three boot-order instances, plus the
catalog guard. The primary state encryption envelope passed validation.
This is not four-host/eight-resource convergence: the fourth host remains off
with its existing BIOS Setup-once override pending physical CPU 1 detection repair.
Its boot-order file is deliberately absent; no IDs were invented.

The isolated encrypted-copy refresh proof passed against native provider 1.6.1:
live BIOS replaced `__drift_probe__` with `Enabled`, and live order replaced
`["Boot0002", "Boot0002"]` with `["Boot0002"]`. Its sole planned action matched
the original checkpoint's deferred CPU host. No probe plan was applied and the
original encrypted state hash was unchanged. No plaintext state was saved.

The excluded R740XD was rechecked off with its original order and disabled
override. No installation, cluster assignment, storage mutation, or new join
token was issued. Own GUI logout requests were not acknowledged; owned local
browsers/listeners and temporary helpers were closed/removed, without evicting
other remote sessions.

## R640 RAID0 storage

`storage.tf` discovers the H740P and selects exactly bays 0 and 1 by stable
drive ID, then uses the discovered drive names required by Redfish volume
creation. Missing drives, controller mismatch, RAID mode mismatch, or empty or
duplicate names block planning. Optional firmware identity fields are not
selectors. Initial provisioning targets the three ready R640s and excludes
`idrac-1VNN543` until its pending hardware is installed; `idrac-4G0ZJ93`
(R740XD) is excluded. After hardware installation, remove the explicit
`idrac-1VNN543` exclusion in `storage.tf` and complete discovery before planning
that node.

The provider's 1.6.1 Update operation does not change RAID level or member
drives, and Read does not refresh `raid_type`; an in-place update is not topology
reconciliation. Intentional RAID/member/controller changes require fresh
inspection and a reviewed
`-replace='redfish_storage_volume.r640_raid0["HOST"]'`.

### One-time operator cutover

This procedure is separate from recurring HCL. Do not automate deletion,
foreign-configuration clearing, power-on, or reboots.

1. Power on each R640 and complete POST/inventory collection outside Tofu.
   Require both expected bays. In the controller Volumes collection,
   `@Redfish.OperationApplyTimeSupport.SupportedValues` must include
   `Immediate`. If it does not, stop; do not fall back to `OnReset`.
2. Inspect the H740P only. Record existing volume/member IDs and foreign/Ready
   state. Confirm the selected disks are 800GB-class SATA SSDs (observed about
   799.5GB). Missing capacity/media/protocol requires physical identification;
   conflicting type or capacity stops the cutover.
3. Classify ownership before deletion by comparing actual volume URIs with
   wrapped Tofu state. A managed desired volume bypasses manual deletion; an
   intentional topology change uses reviewed Tofu replacement. Preserve and
   import an identical unmanaged `r640-raid0` only after verifying actual
   RAID0, both expected members, and full capacity; name alone is insufficient:

   ```sh
   just tofu-idrac import 'redfish_storage_volume.r640_raid0["HOST"]' \
     '{"id":"ACTUAL_VOLUME_ODATA_ID","redfish_alias":"HOST","system_id":"System.Embedded.1"}'
   ```

   Preserve tracked/imported volumes; never clear a controller around a volume
   selected for preservation. Only conflicting unmanaged layouts proceed below.
4. For conflicting unmanaged layouts, in iDRAC **Storage → Overview → Virtual
   Disks**, select H740P and use **Delete** on each conflicting untracked volume.
   Use **Apply Now** only when supported. Wait for each job; never stack
   deletion/reset jobs. Skip cleanup if the controller is empty and both disks
   are Ready.
5. Only for that destructive-cutover branch, clear foreign configuration if
   present: **Storage → Overview → Controllers**, select H740P, **Clear
   Configuration**, then **Apply** in immediate mode when supported. Never
   import foreign configuration. Wait for completion; require zero old volumes,
   no foreign state, and both disks Ready before creation. This is Dell's
   foreign-clear action, not BOSS **Reset Configuration**. The cited 7.x guide
   does not establish installed 6.x UI behavior; if labels differ, use its
   Online Help to identify the same operation. If reboot is required, stop for
   separate operator preparation.
6. Generate and review a fresh encrypted plan after cleanup. Never apply a
   stale pre-cleanup plan or repeat deletion/foreign clearing on routine applies.

Dell references: [virtual-disk actions](https://www.dell.com/support/manuals/en-us/idrac9-lifecycle-controller-v7.x-series/idrac9_7.xx_ug/managing-virtual-disks-using-web-interface?guid=guid-b8602b62-52c3-413d-866d-133c6877822e&lang=en-us),
[foreign-clear controls](https://www.dell.com/support/manuals/en-us/poweredge-r640/idrac9_7.xx_ug_14g/clearing-foreign-configuration-using-web-interface?guid=guid-cb5b4354-03de-4922-9238-aad077986661&lang=en-us).

### Plan and rollout proof

Use the encrypted wrapper, not bare Tofu. The repository recipe is
`just tofu-idrac`:

```sh
just tofu-idrac validate
mkdir -p tofu/idrac/.plans
just tofu-idrac plan -out=.plans/r640-storage.tfplan
just tofu-idrac show -json .plans/r640-storage.tfplan |
  jq '[.resource_changes[] | select(.type == "redfish_storage_volume") |
    {address, actions: .change.actions,
     controller: .change.after.storage_controller_id,
     name: .change.after.volume_name, raid: .change.after.raid_type,
     drives: .change.after.drives, apply_time: .change.after.settings_apply_time}]'
```

The initial set intentionally excludes `idrac-1VNN543` because pending hardware
is not ready for power-on. After its installation, remove the explicit exclusion
and require successful discovery before including it. Require exactly three
initial volume instances, verified H740P, two discovered names, RAID0 and
Immediate, no R740XD storage, and no attribute value changes. A create-only
plan does not prove old/foreign layouts are gone.

Only after operator preparation, cutover, and review of a fresh plan:

```sh
just tofu-idrac apply -parallelism=1 .plans/r640-storage.tfplan
just tofu-idrac plan -detailed-exitcode
```

Require completed jobs and second-plan exit 0. Independently verify each
controller has exactly one `r640-raid0`, actual `RAIDType = RAID0` (legacy
`VolumeType = NonRedundant` only if RAIDType is absent), both exact bay member
links, and 1,500,000,000,000 through 1,599,070,011,392 bytes capacity. The
provider does not refresh RAID topology. On failure/timeout, inspect job and
actual volume state before retrying; if creation succeeded without state,
verify the matching volume and import it using the alias-only format above.

Code validation is not rollout proof: do not claim configured arrays until
disks are present, operator preparation is complete, and actual topology is
independently verified.

## Single-writer Git workflow and proof

Start from the newest checked-in primary state. Coordinate a single writer;
never merge encrypted state versions, apply a stale saved plan, or recreate state
to bypass decryption errors. Native encryption protects at rest, not replay or
competing writers. Retain state and its encrypted key/recovery access together.
Only this root's encrypted primary `terraform.tfstate` is eligible for Git;
backups, lock files, plans, crashes, `.plans/`, and `.terraform/` remain ignored.
Kanidm's existing no-state-in-Git policy is unchanged.

Before committing state, verify its envelope without printing decrypted content:

```sh
jq -e '.encryption_version == "v0" and
  (.encrypted_data | type == "string" and length > 0) and
  (.meta | type == "object" and length > 0) and
  (has("resources") | not)' tofu/idrac/terraform.tfstate
```

Decrypt only through the wrapper for inspection; pipe sensitive JSON directly
into filters rather than writing or displaying full state. Test correct and
wrong/missing keys only in isolated copies, for both state and saved plans.

After live adoption, prove actual provider refresh without touching a device:
copy the root, encrypted state/key, inventory, and encrypted credentials to a
temporary tree preserving relative paths. Initialize the copy. Pipe its wrapper's
`state pull` through a transformation changing one recorded `Time.1.Timezone`
to `__drift_probe__` and incrementing serial, then into its `state push -`.
Never save or print plaintext state. Run the copy's `plan -out=.plans/refresh.tfplan`
and filter `show -json` in a pipe: require `resource_drift` before timezone
`__drift_probe__`, after equal to the real captured timezone, and no desired
setting change. Never apply the copy's plan. This tests the installed provider's
Read path rather than a mock or an edit to desired configuration.

When real snapshots are unavailable, validate only an isolated temporary copy
with clearly synthetic baselines and test SOPS inputs. Never copy fixtures or
fixture state into this production root. Local validation is not live adoption
or evidence that device drift is monitored.
