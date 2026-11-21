# Dell iDRAC9 settings

This standalone root owns only the fixed attribute maps captured in
`baselines/<inventory_hostname>.json`. Ansible exclusively owns accounts. No BIOS,
boot, power, firmware, storage, or network reconfiguration is managed here.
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

Always invoke `just idrac-tofu`, which supplies the key without shell tracing,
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

## Read-only adoption

After all five real snapshots and credentials exist:

```sh
just idrac-tofu init
just idrac-tofu validate
```

Commit this root's generated `.terraform.lock.hcl`. Provider versions are exact:
`dell/redfish` 1.6.1 and `carlpett/sops` 1.4.1. **Do not upgrade to Redfish
1.6.2**: its Read implementation retains prior state when live values differ,
masking external drift. Version 1.6.1 reads live non-null values correctly.
Absent/null attributes still have provider limitations: absence/null may retain
prior values rather than report drift. Baseline capture rejects them initially,
but this is not a guarantee of drift detection if firmware later removes an
attribute or returns null. Never suppress differences with `ignore_changes`.

Import each device with its exact baseline key list, never ordinary creation
(which PATCHes) and never an unfiltered import (which imports all attributes):

```sh
for host in idrac-4G0ZJ93 idrac-1VNN543 idrac-B6JKZC3 idrac-7BM0G73 idrac-C0VTH63; do
  import_id=$(jq -cn --arg host "$host" \
    --slurpfile baseline "tofu/idrac/baselines/$host.json" \
    '{redfish_alias: $host, attributes: ($baseline[0] | keys)}')
  just idrac-tofu import "redfish_dell_idrac_attributes.this[\"$host\"]" "$import_id"
done
mkdir -p tofu/idrac/.plans
just idrac-tofu plan -out=.plans/adopt.tfplan
just idrac-tofu show .plans/adopt.tfplan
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
just idrac-tofu apply .plans/adopt.tfplan
just idrac-tofu plan -detailed-exitcode
just idrac-tofu state list
```

Expect exit 0 and five `redfish_dell_idrac_attributes.this[...]` instances. The
local `terraform_data.catalog` guard validates even an empty catalog; it has no
device-side behavior.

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
