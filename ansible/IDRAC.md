# Dell iDRAC — Ansible/OpenManage operations

Ansible is the sole configuration and host-power owner. It uses pinned
`dellemc.openmanage` **11.0.0** where the module contract fits, and protected
Redfish requests for the guarded R640 settings and create-only storage
workflows. Enrollment, settings and boot operations preserve every disk. RAID
creation is a separate explicit operation that can overwrite disk metadata.
No entrypoint installs Talos, assigns a cluster, or issues join tokens.
Coordinate one operator/writer per host.

## Entrypoints and controller

Run commands from the repository root in the existing development environment.
The `just ansible-*` recipes change into `ansible/`, so always specify the
dedicated inventory explicitly; the default inventory is the router inventory.

| Playbook | Ownership | Selection |
|---|---|---|
| `idrac.yml` | Accounts through `idrac_user`; separate initial read-only baseline capture | `idrac_users` (normal run), `idrac_baseline` (explicit only) |
| `idrac-settings.yml` | Reviewed Manager settings on all iDRACs; BIOS and persistent order on R640s only | `idrac_manager`, `idrac_bios`, `idrac_boot_order` |
| `idrac-boot.yml` | R640 inspection and explicit one-time overrides/power | `idrac_boot_action` |
| `idrac-storage.yml` | Explicit R640 RAID0 inspection/create-only policy, initially three hosts | `idrac_storage_action=inspect` (default) or `apply` |

Entrypoints are isolated: settings, boot and storage do **not** reconcile
accounts; settings and boot never create arrays. All plays are local, without
become, serial one, and stop on an error. The canonical `idrac-inventory.yml`
defines the flat `idracs.hosts` records and references R640s in `idrac_r640`;
never duplicate credentials or omit incomplete hosts.
R740XDs are excluded from BIOS, boot-order, host-power and storage operations.

Install the pinned dependencies when preparing a controller:

```sh
just ansible-galaxy collection install -r requirements.yml
```

SOPS automatically loads `ansible/group_vars/idracs.sops.yaml` through the
configured vars plugin; do not pass the encrypted file with `-e @...`.
Edit it with `just sops edit ansible/group_vars/idracs.sops.yaml`. Retain existing
recipients and offline recovery; do not regenerate identities. The root recipes
provide `SOPS_AGE_KEY_CMD='age-plugin-yubikey --identity'`. Ansible also accepts
the controller-only `ANSIBLE_SOPS_AGE_KEYFILE` and `ANSIBLE_SOPS_AGE_KEY_CMD`
environment options; do not put identity paths in inventory.
SOPS [adds its standard age keys file to explicitly supplied identities](https://github.com/getsops/sops/blob/main/age/keysource.go);
`SOPS_AGE_KEY_FILE=/dev/null` alone does not disable that discovery. To isolate
an invocation from an interactive Secure Enclave identity, use a private empty
temporary directory as that process's `XDG_CONFIG_HOME`, alongside the existing
YubiKey command. Scope this to the Ansible/SOPS process, then remove the empty
directory; do not change global configuration or run `omnictl` in that scope.

Each `idrac_credentials.<inventory_hostname>` record supplies `admin_password`,
`root_recovery_password`, and a `user_passwords` map. Explicit bootstrap also
requires `bootstrap_password`, the currently valid root password. Keep desired
automation and root recovery passwords distinct. Never put passwords in CLI
arguments, plaintext vars, inventory output, logs, or committed temporary files.
Unset `IDRAC_X_AUTH_TOKEN`; token fallback is forbidden.

Firmware must be supported iDRAC9 6.x or 7.x. Service tag/model and, for R640
boot policy, UUID and permanent NIC MAC must match inventory. Use Redfish
`ComputerSystem.UUID`; the raw SMBIOS GUID can display the first fields in a
different byte order. Existing hosts explicitly accept self-signed certificates
(`idrac_validate_certs: false`);
that is not TLS certificate identity verification. Protected GETs reject
redirects and foreign-authority links.

## Accounts: normal convergence and explicit bootstrap

`automation` is the enabled Administrator used for normal operation. The account
role verifies it before reconciling enabled Administrator recovery `root`, then
only explicitly named ordinary users. Undeclared accounts are not purged.

```sh
host=idrac-1VNN543
just ansible-playbook -i idrac-inventory.yml idrac.yml --limit "$host" --check
# After reviewing account intent and persisting the encrypted credentials:
just ansible-playbook -i idrac-inventory.yml idrac.yml --limit "$host"
```

The role first tries the desired automation credential once. Only an authentic
HTTP 401 permits root fallback, and only with explicit bootstrap:

```sh
just ansible-playbook -i idrac-inventory.yml idrac.yml --limit "$host" \
  -e '{"idrac_bootstrap":true}' --check
# Apply the same reviewed request without --check.
```

Transport/TLS errors, HTTP 403, identity failures, unsupported firmware, and
malformed responses never trigger alternate-password attempts. Bootstrap uses
only the supplied current root credential to create/repair automation, then
independently authenticates automation before touching root. Settings, boot
operations, and baseline capture never fall back to root.

Normal account convergence omits the automation password write. Root's desired
recovery credential is probed once; only its classified 401 selects a password
rotation through verified automation. Applied credentials/account properties
are independently checked; check-mode predictions do not claim those checks.

`idrac_users` is a nonsecret map keyed by ordinary username, with optional
`state` (`present`/`absent`), `privilege`, and boolean `enabled`; defaults are
`present`, `ReadOnly`, and `true`. Keep `automation` and `root` out of that map.
Supply an encrypted `user_passwords` entry when creating an ordinary user or
explicitly rotating it. Existing ordinary passwords are omitted unless the
username is listed in `idrac_rotate_user_passwords`; deletion targets only the
named account. Pass lists/booleans as JSON extra vars, not string-valued
`key=value` booleans.

## Manager baselines: capture once, then review desired changes

The per-host nonsecret `ansible/idrac-baselines/<inventory_hostname>.json` maps own
exactly `Time.1.Timezone`, `NTPConfigGroup.1.NTPEnable`, and
`NTPConfigGroup.1.NTP1` through `NTPConfigGroup.1.NTP3`.
Every key must exist, be non-null, string-valued, and explicitly writable in the
advertised registry; empty strings are preserved. Account attributes and all
other Manager keys are outside this ownership subset.

For a genuinely new host with **no existing baseline**, review and save the
desired values from the same-model baseline when adopting its policy. To
preserve the new host's live time and NTP values instead, capture through
already working automation Administrator access:

```sh
just ansible-playbook -i idrac-inventory.yml idrac.yml --limit "$host" \
  --tags idrac_baseline --check
just ansible-playbook -i idrac-inventory.yml idrac.yml --limit "$host" \
  --tags idrac_baseline
```

Capture changes no device/account settings and refuses to overwrite a file.
It is not a refresh/convergence operation. Change established desired values by
deliberately editing the selected JSON; never recapture live drift as desired.
`idrac_manager_baseline_dir` selects an alternate reviewed directory; the default
resolves relative to the role, not a temporary caller's playbook directory.

Capture and reconciliation share the read-only
`kosmos.idrac.idrac_manager_info` module. It validates the live owned values
and advertised registry; reconciliation additionally loads a regular,
non-symlink reviewed JSON file and validates its exact five string values.
Only changed owned values are sent to the pinned OpenManage writer. After a
write, a fresh live read is compared with the original reviewed map, without
reloading the baseline. Inspection and check mode do not write; check mode
reports predicted changes without claiming convergence.

## Inspect, check, and apply settings

`idrac_settings_action` defaults to `inspect`. Inspection/check mode performs
reads and reports sanitized desired/current differences and actual convergence;
it never stages changes, deletes jobs, arms overrides, or resets a host.
Even `idrac_settings_action=apply` remains read-only with `--check`.

The repository-local `kosmos.idrac.idrac_settings` module owns each R640 BIOS
or persistent-order lifecycle. The existing tags, inventory variables and
reviewed order files still select the work; Manager reconciliation remains a
separate, immediate stage. The module reports the observed diff, exact job
ID when known, reset-attempt flag and independently verified convergence.

```sh
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host"
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host" \
  -e '{"idrac_settings_action":"apply"}' --check
# Apply only the reviewed immediate Manager subset; no reboot permission needed:
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host" \
  --tags idrac_manager -e '{"idrac_settings_action":"apply"}'
```

BIOS/order changes require boolean `idrac_allow_reboot: true` **before staging**.
The default is false; there is no implicit reboot or staged-only success.
`idrac_host_reset_type` defaults to `GracefulRestart`. `ForceRestart` is an
explicit maintenance-only choice for a host confirmed in firmware/no OS, never
an automatic fallback after a graceful request fails. A differing BIOS/order
apply requires the host already powered on with the selected reset advertised.
Matching steady state skips mutation modules and resets.

`idrac_settings_http_boot` defaults to boolean `false`. Ordinary settings
maintenance never writes a network-boot override: it requires the current
override to be `Disabled` before reboot-required staging/power and preserves
normal persistent disk-first boot. Only explicit RAM enrollment opts in with
`"idrac_settings_http_boot":true`, for both BIOS and order stages. HTTP is armed
once before staging; the BIOS NoReboot SCP import must come after arming because
a paused import blocks further configuration. A matching stage skips all
writes, including HTTP arming and reset.

For reviewed ordinary BIOS maintenance with an authorized normal disk boot:

```sh
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host" \
  --tags idrac_bios -e '{"idrac_settings_action":"apply","idrac_allow_reboot":true}'
```

### Per-host adoption: BIOS first, then a reviewed real order

Do not reset already enrolled R640s or excluded R740XDs merely to prove
takeover. Inspect unchanged settings without applying a reboot. For a host
that needs changes, establish a maintenance window, working router boot service
and Omni read access, inspect pending work, and observe its actual console.
If powered off, the explicit `firmware_setup` operation can enter setup; do not
proceed from an unknown disk OS. Holding BIOS Setup open through configuration
application has previously stalled jobs, so do not use it as an apply target.

The BIOS policy owns only HTTP Device 1 enablement, HDD placeholder enablement,
PXE Device 1 disablement, the inventory NIC, IPv4, DHCP/DNS DHCP, disabled VLAN,
and an empty HTTP URI. It does not change boot mode or Secure Boot; UEFI and
disabled Secure Boot must already hold.

For explicit RAM enrollment (not ordinary production maintenance):

```sh
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host" \
  --tags idrac_bios \
  -e '{"idrac_settings_action":"apply","idrac_settings_http_boot":true}' --check
# Only with reviewed enrollment/reboot authorization and clean pending work:
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host" \
  --tags idrac_bios \
  -e '{"idrac_settings_action":"apply","idrac_allow_reboot":true,"idrac_settings_http_boot":true}'
just ansible-playbook -i idrac-inventory.yml idrac-boot.yml --limit "$host"
```

If maintenance explicitly requires a force restart, add
`"idrac_host_reset_type":"ForceRestart"` to that invocation's JSON; never persist
it as the production default. The enrollment flag supplies the pre-stage HTTP
arming; do not separately arm HTTP after staging or treat `arm_http` as a bypass
for an already queued job. Use the advertised `GracefulRestart` API directly
when selected; there is no automatic two-phase or force-restart fallback.

If the BIOS job completes but the host returns to idle Lifecycle Controller
with `UefiHttp` still armed `Once`, verify the job, clean pending state, and
reviewed boot order. Exit Lifecycle Controller normally from the console;
another iDRAC restart can return to the same firmware screen without consuming
the override. Do not rearm HTTP or resubmit the BIOS job for this case.

After BIOS completion, inspect actual BootOptions and OEM sequence indices.
Review the complete proposed `BootOptionReference` list, then deliberately save
only that JSON array in
`ansible/idrac-boot-orders/<inventory_hostname>.json`. No fabricated example IDs,
automatic discovery-to-desired writes, or live-order passthrough are allowed.
The array must contain every actual unique `BootXXXX` reference exactly once.
Keep all disks' relative order, then selected HTTP Device 1, then remaining
entries. The helper rejects missing/duplicate IDs, inconsistent indices, and
ambiguous or foreign-NIC HTTP associations.

`idrac_boot_order_dir` selects the reviewed directory; the default is
role-relative. A missing file reports incomplete adoption during inspection and
fails order apply; select `--tags idrac_bios` for the initial BIOS-only phase.

```sh
# After explicitly reviewing/saving the actual host order:
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host" \
  --tags idrac_boot_order \
  -e '{"idrac_settings_action":"apply","idrac_settings_http_boot":true}' --check
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host" \
  --tags idrac_boot_order \
  -e '{"idrac_settings_action":"apply","idrac_allow_reboot":true,"idrac_settings_http_boot":true}'
just ansible-playbook -i idrac-inventory.yml idrac-settings.yml --limit "$host"
```

A changed order may persist immediately without creating a job or requiring a
reset. If enrollment prearmed HTTP once in that case, the explicit final
`boot_once` action consumes it; that action always selects HTTP. Do not reset
just to test a matching stage or to manufacture a configuration job.

Dell's HDD placeholder does not guarantee a disk entry when no partition/boot
target exists. The R640 group explicitly opts into `idrac_boot_allow_diskless:
true`; otherwise absent disks/placeholder fail closed. HTTP-only order is
allowed only under that opt-in, never by creating RAID volumes, partitions, or
boot IDs. When disks appear or IDs change, rediscover and explicitly review a
new complete disk-first file **before later disk boot**. Existing HTTP-only
files do not guarantee priority for future disks.

### Job identity, staging, and failure policy

Before any stage/reset, freshly verify identity, every pending namespace, and
the active queue. Unknown/unrelated pending settings or active jobs stop the
host. Do not clear work, submit a second writer, or replay a failed operation.

BIOS changes submit an in-memory, **BIOS-only partial XML document containing
only changed owned attributes**. The module sends `ShutdownType: NoReboot`
and `EndHostPowerState: On` on the same Dell SCP import request used by
OpenManage's local-file route, without creating a temporary file or delegating
the wait. The public collection module's `import_buffer` route in 11.0.0
omits `ShutdownType`. There is no full SCP export/import, Storage/ALL
component, or preview-based storage mutation.

The returned **new** import JID is bound to that run's changed payload and
preexisting queue identities. Before explicit power, the healthy import must
report 20% and either Dell `SYS296` (NoReboot import waiting for system reboot)
or the documented `Paused, Waiting for Reboot` message. Generic Running/20%
is not readiness. Scheduled BIOS/order jobs retain their exact Scheduled
contract. This avoids the retired native
provider's reset-before-readiness hazard. The collection's `idrac_bios` module
is deliberately not called: its error cleanup can delete scheduled BIOS work
or clear the queue. Import readiness is not configuration convergence.

A bound BIOS-only import may expose unchanged OEM boot entries with shifted
absolute indices while firmware rebuilds its network entries. Every non-index
field and the relative order must be identical. In that case a pending Redfish
`BootOrder` may echo the exact live list; different orders, entry changes, and
unbound imports still stop the BIOS stage.

Failures report the lifecycle phase, exact job ID when known, and whether
reset was attempted. Raw controller responses and credentials are not shown.
Ownership bindings are intentionally run-local. An interrupted import is not
automatically adopted from a matching job type or pending delta: stop and
reconcile the exact known submission before any reset, deletion, or restaging.

Persistent order stages only the reviewed complete `BootOrder` list, with no
implicit reset. The module validates any returned identity against independent
queue and pending-state observations. Verified completed Dell `RID_…` reboot
records count only as history; only exact `JID_…` configuration jobs can be
owned. If the order persists immediately, require freshly read actual order
and clean pending state; do not reboot just to manufacture a job. After a
reset, require the Dell Job and matching Task to finish successfully at 100%,
then reread actual values and require pending state clear.

Exact recovery controls are exceptional operator requests, not generic bypasses:

- `idrac_bios_existing_job_id` adopts only the sole matching scheduled owned BIOS
  job and exact pending desired values, without staging another job.
- `idrac_bios_requeue_job_id` explicitly authorizes replacing **one** exact
  scheduled BIOS job. It is mutually exclusive with adoption. Preconditions
  require Scheduled/0%, only owned pending values, and the matching
  Starting/OK/0% Task. Only that supplied JID is deleted; deletion is observed,
  all namespaces are freshly inspected, and only the unchanged owned pending
  delta may be restaged through the BIOS-only path.
- `idrac_boot_order_existing_job_id` similarly scopes adoption to exact owned
  order work; it is not permission to reuse a stale/completed job.

Use only the freshly inspected real JID in typed JSON; no example IDs are
provided to copy. Requeue has no queue-clear path. On timeout or failure, stop
that host and inspect its exact Job/Task, current and pending values, and
console before deciding on a new reviewed invocation. Do not broaden guards,
automatically retry forcefully, or reset other hosts.

## One-time boot and host power

The boot entrypoint defaults to GET-only `inspect`. Explicit actions are:

| `idrac_boot_action` | Effect |
|---|---|
| `inspect` | Read identity, BIOS/current/pending, actual options/order, NIC and jobs; report a proposal without saving it. |
| `firmware_setup` | Arm BIOS Setup once, then power on if off or request the selected restart if on; observe the console. |
| `arm_setup` | Arm BIOS Setup once without power; not the normal configuration-apply target. |
| `arm_http` | Arm HTTP once without power, with correct existing network settings, reachable loader and no pending work; can precede HTTP policy adoption. |
| `boot_once` | Require applied HTTP policy and complete actual disk-first/opted-in diskless order, then arm HTTP once and power on/restart. |

These explicit operational actions, not `idrac_settings_action`, select writes.
The settings `idrac_allow_reboot` gate is not an additional gate on
`firmware_setup`/`boot_once`: selecting either action explicitly requests power.
Check mode suppresses all override and power writes. An on-host restart still
defaults to graceful; explicit force has the same maintenance-only restriction.

```sh
just ansible-playbook -i idrac-inventory.yml idrac-boot.yml --limit "$host"
just ansible-playbook -i idrac-inventory.yml idrac-boot.yml --limit "$host" \
  -e '{"idrac_boot_action":"boot_once"}' --check
# Only when this host's one-time boot/power operation is authorized:
just ansible-playbook -i idrac-inventory.yml idrac-boot.yml --limit "$host" \
  -e '{"idrac_boot_action":"boot_once"}'
```

The collection arms only target and `Once`, omitting already-correct UEFI mode
and using `reset_type: none`. Host power uses `redfish_powerstate`, never the
BMC/factory-reset `idrac_reset` module, with no force fallback. Inspect any
Dell-generated override job rather than bypassing active-job guards. An accepted
power request is not proof of reboot completion or successful enrollment.

## Explicit R640 RAID0 storage

Storage is **not** part of enrollment or ordinary settings apply. The separate
`idrac-storage.yml` entrypoint preserves the RAID0 policy introduced on `main`;
no arrays were created or changed while porting that policy.

Targets come from the canonical R640 group, minus
`idrac_storage_excluded_hosts` (currently empty). R740XDs are never selected.
Removing an exclusion does not bypass disk, controller, pending-settings or
job validation. Inspect each newly included host before explicitly applying.

The exact policy is:

- Controller `RAID.Integrated.1-1`, PERC H740P Mini in RAID mode.
- Exactly bays 0 and 1:
  `Disk.Bay.0:Enclosure.Internal.0-1:RAID.Integrated.1-1` and
  `Disk.Bay.1:Enclosure.Internal.0-1:RAID.Integrated.1-1`.
  Stable IDs select the drives; discovered names must be nonempty and unique.
  Optional serial/model labels are not selectors.
- Both disks must be identified as 800GB-class SATA SSDs before creation.
- Exactly one full-capacity `r640-raid0`, RAID0, both exact members,
  1,500,000,000,000 through 1,599,070,011,392 bytes.
- Encryption off, read cache Off, write cache WriteThrough, disk cache Disabled.
- Advertised `Immediate` creation only. No `OnReset` fallback, host power,
  automatic reboot, disk initialization, deletion, foreign import/clear,
  controller reset or unrelated-job cancellation.

### Operator preparation and preservation

1. Back up data and identify ownership before any destructive preparation.
   Power-on and POST/inventory completion, if necessary, are separate operator
   actions; the storage play never powers on a host.
2. Inspect the H740P, both exact drives, all existing virtual volumes and
   foreign state. Missing capacity/media/protocol requires physical
   identification; conflicting type/capacity stops the cutover. Require
   `Immediate` in the Volumes collection's advertised apply-time support.
3. Preserve an existing exact matching volume, whether previously tracked or
   unmanaged. Name alone is insufficient: verify actual RAID0, both exact
   members, full capacity, encryption and all cache policies. Ansible needs no
   Tofu import and performs no write when that complete policy already matches.
   Legacy `VolumeType=NonRedundant` is accepted only when `RAIDType` is absent,
   never when `RAIDType` conflicts.
4. Any other layout or topology drift stops the play. Classify legacy ownership
   using the newest private encrypted records before considering deletion;
   never clear a controller around a volume selected for preservation.
   A topology change requires fresh inspection, backups and explicit destructive
   cutover approval, not an in-place update or a recurring cleanup task.
5. Only for a separately approved conflicting unmanaged layout, use iDRAC
   **Storage → Overview → Virtual Disks**, select H740P and delete the specific
   conflicting untracked volume. Use **Apply Now** only when supported; wait for
   each exact job rather than stacking deletion/reset jobs.
6. Only in that destructive-cutover branch, clear foreign configuration if
   present through the H740P controller's **Clear Configuration** operation.
   Never import foreign configuration or use BOSS **Reset Configuration**.
   Installed 6.x UI labels may differ from the cited 7.x guide; use Online Help
   to identify the same action. If a reboot is required, stop for separate
   operator preparation. Require zero old volumes, no foreign state and both
   disks Ready before fresh creation.

Dell references: [virtual-disk actions](https://www.dell.com/support/manuals/en-us/idrac9-lifecycle-controller-v7.x-series/idrac9_7.xx_ug/managing-virtual-disks-using-web-interface?guid=guid-b8602b62-52c3-413d-866d-133c6877822e&lang=en-us),
[foreign-clear controls](https://www.dell.com/support/manuals/en-us/poweredge-r640/idrac9_7.xx_ug_14g/clearing-foreign-configuration-using-web-interface?guid=guid-cb5b4354-03de-4922-9238-aad077986661&lang=en-us).

### Inspect, explicitly create, then verify

```sh
# GET-only inspection; --check also prevents creation.
just ansible-playbook -i idrac-inventory.yml idrac-storage.yml \
  --limit idrac-7BM0G73 --check

# Only after operator preparation and review of fresh inspection:
just ansible-playbook -i idrac-inventory.yml idrac-storage.yml \
  --limit idrac-7BM0G73 -e '{"idrac_storage_action":"apply"}'
```

Dell Settings resources include control metadata even when the UI has no pending
changes: `@Redfish.SettingsApplyTime` can advertise `OnReset`, and Dell OEM
wrappers carry type/context annotations and a Jobs link. These are not queued
setting changes. The guard excludes only validated metadata/default fillers and
exact live-value echoes; real changes and unknown fields still stop the play.
Pending diagnostics show the Settings URI, JSON Pointer and value types—not
attribute values. Raw discovery responses remain protected.

Storage failures report the failed task and, when available, a specific policy
reason, HTTP status, Redfish message IDs, or job state. Credentials, raw bodies
and message arguments stay censored; leave `no_log` enabled. If the cause is
transient, inspect again before an apply: an unsuccessful client response
does not establish that the server did nothing.

Dell also retains reboot history in its job queue. A matching OEM `RID_…`
record is accepted only when it is `RebootNoForce`, `RebootCompleted` and
100% complete. Active and unrecognized job records still block; the play never
clears jobs.

Drive member URIs come from the selected controller's advertised links. Stable
bay IDs and fresh drive documents establish identity; do not synthesize a
`Storage/Drives/...` URL when firmware advertises controller-scoped paths.

Creation rechecks current identity, controller, drives, volumes, apply-time
capability and pending work immediately before POSTing to the advertised
Volumes collection. Only an empty controller with both selected disks
Ready/nonforeign is eligible. The [Dell pre-17G request][dell-volume-create]
uses top-level `Drives` only. The OpenManage volume module added an empty
`Links.Drives` alongside that list, so the play now sends the exact R640 JSON
body directly. It requires HTTP 202 with a new Dell job ID and verifies that job
as realtime/no-reboot.

There is no automatic retry, deletion or replacement branch. A failed or
timed-out request requires inspection of the actual topology and jobs before
retrying. A matching array is preserved if fresh inspection proves the complete
policy, even when the client never received a successful response.

[dell-volume-create]: https://github.com/dell/terraform-provider-redfish/blob/v1.6.1/redfish/provider/resource_redfish_storage_volume.go#L532-L563

After an exact job completes, independently rediscover the actual volume and
verify every member, capacity, RAID/cache/encryption property. The HTTP response
and job result alone are not proof. Repeat inspection/apply must report converged without
another create. New disk boot entries require separate read-only rediscovery
and reviewed persistent ordering before another boot operation; storage creation
does not install Talos or fabricate boot references.

On `idrac-7BM0G73`, the previous writer returned `IDRAC.2.8.STOR006`. A GET-only
follow-up found zero volumes, zero jobs and both expected SATA SSDs Ready. The
error doesn't identify a rejected field. The corrected playbook passed online
check mode with `changed=0` and `would_create: true`. A local HTTPS replay
verified the exact POST, job tracking and topology checks. Firmware acceptance
still requires a separately authorized apply.

## HTTP boot constraints and enrollment evidence

The router allowlist derives from R640 **host NIC** MACs, not iDRAC MACs. Router
deployments must load both inventories explicitly; do not alter global defaults:

```sh
just ansible-playbook -i inventory.yml -i idrac-inventory.yml router.yml \
  --limit router --tags router_dnsmasq
```

Firmware fetches `http://172.16.0.67/ipxe.efi`; only that pinned loader is served
locally, with no TFTP. The upstream artifact is
`https://boot.ipxe.org/x86_64-efi/ipxe.efi`, SHA-256
`36181cff986a155f96b9153a3f08f1254e9ef1d78395ef3ba5d1e56b498ef033`.
Checksum mismatch stops deployment; never accept changed bytes automatically.
`idrac_boot_loader_url` overrides only the operational probe address.
iPXE then uses the exact approved HTTPS Factory image selected in
`host_vars/router.yml` (schematic
`043f551f3cfc66b6751965f1639c940ddee5c63ea1b067f242e441d1d7d0508b`,
Talos `1.14.6`). Embedded join documents are already present; do not duplicate
join arguments, regenerate images, weaken HTTPS, or print the raw schematic.

Production intentionally has `router_services_ipv6_ra_enabled: false`: an
unusable IPv6 cross-certificate path caused iPXE TLS `0216eb8f`; IPv4
cross-certificate retrieval worked after approved RA withdrawal. Keep this
learned constraint; do not change loader trust roots or call it a clock fix.
Existing clients can retain old RA-derived state.

Invoke `omnictl` **directly**, using the operator's current user configuration
(or explicitly selected `OMNICONFIG`). There is no repository wrapper or
organization-wide omniconfig to restore. Project only safe MachineStatus fields;
the installed 1.12.4 JSON uses lowercase names:

```sh
omnictl get machinestatus -o json | jq -c '
  (if type == "array" then .[] else . end) |
  {id:.metadata.id, connected:.spec.connected, maintenance:.spec.maintenance,
   cluster:(.spec.cluster // ""), talos_version:.spec.talosversion,
   nic_macs:[.spec.network.networklinks[] | .hardwareaddress]}'
omnictl get link
```

Acceptance is a fresh observed HTTP loader/HTTPS kernel/initramfs boot plus
the inventory UUID and permanent MAC matching connected, unassigned Talos
v1.14.6 maintenance mode and a connected Link. Reinspect applied BIOS/order;
require empty pending state and a consumed override (`Disabled`). HTTP HEAD/DHCP
success, stale console frames, module success, or local checks alone are not boot proof.
Leave successful machines powered on; do not test disk priority by booting an
unknown existing disk OS.

For already enrolled R640s, see the [Omni machine-class runbook](../omni/README.md)
for identity labels, placement policy, and reviewed `omnictl` apply.

## Verified takeover and recovery archive

Original five-host takeover verified on **2026-11-23**:

- All five iDRACs match their reviewed Manager baselines. All four R640s match
  the nine BIOS attributes and their complete reviewed real boot-reference lists.
  Normal apply with reboot permission disabled and HTTP enrollment disabled
  returned `changed=0`, `failed=0` for every host.
- Existing automation and recovery-root account checks passed on all five
  hosts with no predicted changes. No passwords or ordinary accounts changed.
- `1VNN543` completed the BIOS-only import and a subsequent default
  `GracefulRestart` HTTP boot. Fresh kernel and initramfs downloads preceded
  the UUID-matching Talos v1.14.6 maintenance console. Router capture observed
  one loader GET, no TFTP or router advertisements, and no dropped packets.
- Direct `omnictl` confirmed UUID
  `4c4c4544-0056-4e10-804e-b1c04f353433`, connected maintenance mode, empty
  cluster assignment, v1.14.6, and the linked 10-Gbit boot NIC
  **`ec:0d:9a:9f:de:70`**. The observed address was `172.16.4.178`.
  The replaced MAC must not return to the router allowlist.
- Its current reviewed HTTP entry is `Boot0004`; this was discovered after
  applying BIOS policy, not inferred from the old PXE entry with the same
  reference. No disk entry enumerates. CPUs and memory are healthy:
  two processors, 40 cores/80 threads, 128 GiB.
- **PSU2 still has no input power** and reports Critical/UnavailableOffline
  with 0 W input. Physical power/cabling attention remains necessary.

The other three R640s and the R740XD were not rebooted. Enrollment remains
RAM-only and unassigned: no disks, RAID, Talos installation, or cluster assignment
were changed. Disk-first behavior cannot be exercised until real disk boot
entries exist; rediscover and review them before a later boot operation.

The previous OpenTofu owner is retired, not a second supported writer. **Do not
run destroy, state manipulation, old saved plans, or the retired wrapper.**
Desired Manager/order JSON lives only in the Ansible directories above.
A private recovery archive remains outside the repository at
`~/.local/state/kosmos/idrac-tofu-retired.VXN7I7/`: encrypted state and its
encrypted key, source/configuration archive, and the preserved legacy runbook
(`README.before-openmanage.md`, mode 0600). Retain recovery access with those
artifacts; do not decrypt them into the repository or restore the legacy writer
as a troubleshooting shortcut. Historical manual recovery detail belongs in
that archive, not in routine operations.

`idrac-tofu-recovery.tar.gz` preserves the original cutover snapshot;
`idrac-tofu-supplemental-recovery.tar.gz` additionally preserves encrypted
primary/backup state, the encrypted state key, and all 17 encrypted saved plans.
Both bundles are mode 0600 in the mode-0700 private recovery directory.

