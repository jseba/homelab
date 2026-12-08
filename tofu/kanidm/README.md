# Kanidm OpenTofu root

This root manages Kanidm identity objects at `https://kanidm.jseba-auth.dev`.
Ansible manages the server, network, certificates, database, and backups.
The initial catalog is empty. It does not create or import identities.

OpenTofu manages declared and imported objects and each managed group's complete membership.
It does not discover or purge undeclared server objects.
Removing a tracked object from the catalog plans its deletion.
Local state and its backups remain necessary. Do not commit them, even though they are encrypted.

## Prerequisites

Use the project development shell and the existing SOPS age recipients in the repository `.sops.yaml`.
The root `justfile` exports `SOPS_AGE_KEY_CMD` for the YubiKey identity.
The operator must have SOPS decryption access and network access to the private endpoint.
TLS certificate verification is always enabled.

Before using this root, an administrator must provision a separate service account with a read-write API token.
Grant it the relevant `idm_people_admins`, `idm_group_admins`, `idm_service_account_admins`, and `idm_oauth2_admins` privileges.
High-privilege objects can require additional Kanidm ACL permissions.
Keep `admin`, `idm_admin`, system entries, and protected built-in memberships outside automatic takeover.
This root does not bootstrap its own privileges.

A service account's `entry_managed_by` must identify a pre-existing account or group by UUID or SPN.
Token generation requires the caller to be the entry manager. It is disabled by default.

## Initial secrets

Run these commands from the repository root in Bash. They refuse to overwrite existing files.
Do not enable shell tracing. These commands send ciphertext, not plaintext, to disk.

1. Enter the existing write-capable API token at the prompt:

   ```bash
   set -o pipefail
   umask 077
   read -rs -p 'Kanidm API token: ' KANIDM_TOKEN; printf '\n'
   export KANIDM_TOKEN
   ( set -o noclobber
     jq -cn '{kanidm_token: env.KANIDM_TOKEN}' |
       sops --encrypt --input-type json --output-type yaml \
         --filename-override tofu/kanidm/secrets.sops.yaml /dev/stdin > tofu/kanidm/secrets.sops.yaml
   )
   unset KANIDM_TOKEN
   ```

2. Create the separate state key once:

   ```bash
   set -o pipefail
   umask 077
   ( set -o noclobber
     openssl rand -hex 32 | jq -R '{passphrase: .}' |
       sops --encrypt --input-type json --output-type yaml \
         --filename-override tofu/kanidm/state-key.sops.yaml /dev/stdin > tofu/kanidm/state-key.sops.yaml
   )
   ```

If encryption fails, remove the incomplete ciphertext file before trying again.
Back up the encrypted state key with the encrypted state, and retain the offline recovery identity separately.
Never replace the state key during routine commands. A different key cannot decrypt existing state or plans.
`KANIDM_TOFU_STATE_KEY_FILE` can select another key file, but the path must be absolute.
The wrapper rejects an existing nonempty `TF_ENCRYPTION` and fails before OpenTofu starts when the key is unavailable or too short.
The provider reads the separate secrets file through an ephemeral SOPS resource. The provider token is not stored in state.

## Catalog

Edit `resources.auto.tfvars` to define desired objects. Map keys are stable OpenTofu addresses; `name` is the Kanidm name.
The following example shows the input types and all supported fields. It is not the initial catalog.
Replace the example identifiers and values before use.

```hcl
persons = {
  alice = {
    name                                    = "alice"
    displayname                             = "Alice Example"
    legalname                               = "Alice Example"
    mail                                    = ["alice@example.test"]
    valid_from                              = "2026-01-01T00:00:00Z"
    expire_at                               = "2030-01-01T00:00:00Z"
    generate_initial_credential_reset_token = true
    initial_credential_reset_token_ttl      = 3600
  }
}
service_accounts = {
  robot = {
    name               = "robot"
    displayname        = "Robot"
    entry_managed_by   = "automation@kanidm.jseba-auth.dev"
    mail               = ["robot@example.test"]
    valid_from         = "2026-01-01T00:00:00Z"
    expire_at          = "2030-01-01T00:00:00Z"
    generate_api_token = false
  }
}
groups = {
  app-users = {
    name                 = "app-users"
    description          = "Application users"
    mail                 = ["app-users@example.test"]
    entry_managed_by     = "automation@kanidm.jseba-auth.dev"
    person_keys          = ["alice"]
    service_account_keys = ["robot"]
    existing_member_ids  = []
  }
}
oidc_clients = {
  web = {
    name                               = "web"
    displayname                        = "Web application"
    origin                             = "https://web.example.test"
    type                               = "confidential"
    redirect_uris                      = ["https://web.example.test/callback"]
    prefer_short_username              = false
    allow_insecure_client_disable_pkce = false
    jwt_legacy_crypto_enable           = false
    scope_maps                         = { app-users = ["openid", "profile"] }
    supplemental_scope_maps            = { app-users = ["email"] }
    claim_maps = [{
      group_key = "app-users"
      name      = "role"
      join      = "array"
      values    = ["user"]
    }]
  }
  cli = {
    name         = "cli"
    displayname  = "Command line"
    origin       = "https://cli.example.test"
    type         = "public"
    redirect_uris = ["https://cli.example.test/callback"]
    scope_maps   = { app-users = ["openid", "profile"] }
  }
}
```

Optional fields not shown default to null, except the following fields:

- Person token generation defaults to `false` and its TTL defaults to `3600` seconds.
- Service-account token generation defaults to `false`.
- Group member sets default to empty sets.
- OIDC redirect URIs, scope maps, supplemental scope maps, and claim maps default to empty collections.
- OIDC compatibility flags default to `false`.

Empty mail lists are treated as null. Person names, display names, and legal names are managed for drift.
Group membership is authoritative, including an empty set. `existing_member_ids` accepts UUIDs of existing members, including nested groups.
New nested-group graphs are not inferred. Person, service-account, and OIDC group keys must exist in their respective maps.
Claim joins accept `csv`, `ssv`, or `array`. The provider generates confidential-client secrets. Public clients have no secret.
A client type change changes the resource type and requires replacement review.

## Pinned provider limitations observed against Kanidm 1.11.0

The isolated acceptance run with `SeanLatimer/kanidm` v0.1.10 found provider/API consistency errors:

- OIDC create returns an origin with a trailing slash and `allow_insecure_client_disable_pkce = null`; the provider rejects the result when the requested origin lacks that slash and the configured flag is `false`.
- Clearing a group's complete membership set returns `members = null`; the provider rejects this when the requested set is empty.

These are provider bugs, not reasons to weaken the catalog's authoritative ownership or silently normalize requested attributes. Until the pinned provider supports those API responses, do not apply OIDC creation or a change that empties a group. Existing nonempty groups and other resource operations may still reconcile. Track upstream fixes before changing the pin or semantics.

## Reconcile

1. Run `just kanidm-tofu init`.
2. Edit `tofu/kanidm/resources.auto.tfvars` for the desired identity change.
3. Run `just kanidm-tofu plan -out=change.tfplan`.
4. Review the human-readable plan. Run `just kanidm-tofu show change.tfplan` if needed.
5. Run `just kanidm-tofu apply change.tfplan` only after review.
6. Run `just kanidm-tofu plan -detailed-exitcode` and expect exit code `0`.

Exit code `2` means changes exist. Exit code `1` means an error occurred.
Plans use normal refresh. Saved plans and local state use enforced encryption.
The wrapper resolves the state key before it starts OpenTofu. Missing provider secrets and authorization errors remain errors.

## Generated credentials

The sensitive outputs `person_credential_reset_tokens`, `service_account_api_tokens`, and `oidc_client_secrets` contain non-null generated credentials.
Generation is a create-time result, not continuous credential reconciliation. Transfer needed values promptly.
For example, send a selected service-account token directly into a new SOPS file without a plaintext file:

```bash
set -o pipefail
umask 077
( set -o noclobber
  just kanidm-tofu output -json service_account_api_tokens |
    jq -c '{api_token: .robot}' |
    sops --encrypt --input-type json --output-type yaml \
      --filename-override robot.sops.yaml /dev/stdin > robot.sops.yaml
)
```

Replace `robot` and the destination for the intended credential. Protect the terminal and do not print secrets in logs.
The command fails rather than overwrites an existing destination. OpenTofu does not automatically rewrite credential files during apply.

## Adopt existing objects

Declare the exact desired object first. Import it by its existing identifier, then review the refreshed plan before applying.
Use the logical map key in the quoted resource address:

```bash
just kanidm-tofu import 'kanidm_person.this["alice"]' alice
just kanidm-tofu import 'kanidm_group.this["app-users"]' app-users
just kanidm-tofu import 'kanidm_service_account.this["robot"]' EXISTING_ACCOUNT_IDENTIFIER
just kanidm-tofu import 'kanidm_oauth2_basic.confidential["web"]' EXISTING_CLIENT_IDENTIFIER
just kanidm-tofu import 'kanidm_oauth2_public.public["cli"]' EXISTING_CLIENT_IDENTIFIER
just kanidm-tofu plan
```

Persons and groups use their existing names. Service accounts use an existing identifier. Clients use an existing name or identifier.
Imported service accounts cannot recover old API tokens. Confidential-client secret recovery after import is not guaranteed.
Neither adoption nor state loss authorizes automatic credential rotation or object recreation.

## Backup and recovery

Back up the encrypted local state and its encrypted state key together. Keep the offline age recovery identity separately and accessible.
To recover, restore the encrypted state and key into this root, then use the existing offline age identity with SOPS.
Do not generate a replacement key for existing state. Keep state backups as well as the current state.

A future remote backend requires an explicit migration, such as `init -migrate-state`, after a destination is selected and configured.
This root does not select or configure a remote destination.
