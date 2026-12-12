# Authentik configuration with OpenTofu

This root manages Authentik configuration on Kosmos. Helm manages the Authentik deployment. The initial imports target the existing `OIDC Operator Pilot` role definition and the instance settings, including `https://sso.jseba-auth.dev`. The `akadmin` account, passwords, MFA devices, and break-glass procedure belong to the identity operator and remain outside OpenTofu management and outside the automation service account's permissions. [LAB-48](../../.scratch/authentik/issues/12-manage-authentik-with-opentofu.md)

The provider is pinned to `goauthentik/authentik` `2026.11.0`, matching the deployed Authentik release. `rbac.tf` manages the `authentik_rbac.access_admin_interface` grant on the pilot role and its direct assignment to `josh_admin`. The user resource tracks the role list and ignores profile and password changes. The provider's native permission import fails to resolve grants because its read implementation needs the role and permission name in addition to the assignment ID. Its assign operation returns the original grant record when given an existing permission. [Provider release](https://github.com/goauthentik/terraform-provider-authentik/releases/tag/v2026.11.0) · [Permission importer source](https://github.com/goauthentik/terraform-provider-authentik/blob/v2026.11.0/pkg/provider/resource_rbac_permission_role.go)

## Service account and OpenBao credential delivery

`service-account.tf` declares the dedicated non-superuser Authentik service account `authentik-tofu` (`type = "service_account"`, `groups = []`) and its scoped RBAC role `OpenTofu Automation`:

- Read-only lookup access to flows, OAuth2 scope mappings, and certificate key-pair metadata (`fetch_certificate = false`, `fetch_key = false`; no private-key readback).
- Read/edit access to adopted system settings, CRUD access to OAuth2 providers (including `change_oauth2provider` for `client_secret` readback) and applications, and `view_role` / `add_role` / `change_role` on roles.
- Object-scoped permissions restricted strictly to the OpenTofu-managed objects: `assign_role_permissions` / `unassign_role_permissions` on `OIDC Operator Pilot` only (not on `OpenTofu Automation` itself), group CRUD on `Grafana Pilot` only, and user permissions only on `josh_admin` (view/change), `grafana_pilot` (view/change/delete), and `authentik-tofu` (view/change).
- No global user or group permissions, no `enable_group_superuser`, no token/password/MFA/impersonation permissions, and no access to `akadmin` or `authentik Admins`.

The API token for `authentik-tofu` is stored in OpenBao at `kv/services/authentik/tofu` (`token` field) using the [managed-service credential pattern](../../omni/secrets/README.md#managed-service-credentials-kvservicesservice).

`tofu/authentik/tofu.sh` handles credential delivery automatically for commands that talk to Authentik (`plan`, `apply`, `refresh`, `import`, `destroy`):

1. Loads the local state/plan AES-GCM encryption key from `tofu/authentik/state-key.sops.yaml` (or `AUTHENTIK_TOFU_STATE_KEY_FILE`).
2. Requests a 10-minute Kubernetes ServiceAccount JWT for `openbao-admin/authentik-tofu` (`--audience=openbao`) and exchanges it at OpenBao `auth/kubernetes/login` (`role=authentik-tofu`), verifying TLS with `omni/secrets/openbao-ca.pem`.
3. Reads the `token` field from `kv/services/authentik/tofu` into ephemeral `TF_VAR_authentik_token` with `set +x` and `umask 077` (without exposing `BAO_TOKEN` to `tofu`).
4. Revokes the OpenBao client token (`bao token revoke -self`) and unsets `TF_VAR_authentik_token` in an `EXIT` trap regardless of OpenTofu's exit status.

Offline subcommands (`init`, `validate`, `fmt`, `show`, `output`, `state`, `providers`, `version`) skip OpenBao login.

## Routine OpenTofu session

Start the OpenBao active-service loopback forward in a separate terminal (restart it after an OpenBao leader change):

```bash
kubectl --context sebalabs-kosmos-a -n openbao port-forward \
  --address 127.0.0.1 svc/openbao-active 18200:8200
```

When targeting the private Authentik Service instead of `https://sso.jseba-auth.dev`, also open a local Authentik forward and set `TF_VAR_authentik_url=http://127.0.0.1:9000`:

```bash
kubectl --context sebalabs-kosmos-a -n authentik port-forward \
  --address 127.0.0.1 svc/authentik-server 9000:80
```

From the repository root in `devenv shell`, keep `TF_VAR_authentik_token` unset and run `just tofu-authentik`:

```bash
set +x
umask 077
unset TF_LOG TF_LOG_PATH TF_LOG_CORE TF_LOG_PROVIDER TF_VAR_authentik_token
work=$(mktemp -d)
just tofu-authentik init -lockfile=readonly
just tofu-authentik validate
just tofu-authentik plan -input=false -out="$work/change.tfplan"
just tofu-authentik show "$work/change.tfplan"
# After reviewing the plan:
just tofu-authentik apply "$work/change.tfplan"
rm -rf "$work"
```

`just tofu-authentik` enforces AES-GCM encryption for local state and saved plans. Use one authoritative `tofu/authentik/terraform.tfstate` across worktrees and retain its encrypted backup alongside the recoverable state-key material. [OpenTofu state and plan encryption](https://opentofu.org/docs/v1.13/language/state/encryption/)

## Activation and verification

Use this sequence once to activate the OpenBao service-credential pattern and bootstrap `authentik-tofu` (follow-up ticket `LAB-78`):

### 1. Activate OpenBao identities, policies, and roles

1. Apply the updated ServiceAccounts manifest to create `openbao-admin/authentik-tofu`:
   ```bash
   kubectl --context sebalabs-kosmos-a apply --server-side -f omni/secrets/openbao-identities.yaml
   ```
2. With `svc/openbao-active` forwarded on `127.0.0.1:18200`, generate and review a saved encrypted `tofu/openbao` plan showing the `kv/services/*` rules added to `openbao-publisher`, the new `authentik-tofu` Kubernetes auth role and read-only policy, and updated `openbao-tofu` read permissions.
3. Apply the reviewed `tofu/openbao` plan inside a short-lived [break-glass root recovery](../../omni/secrets/README.md#break-glass-root-recovery) shell, exit immediately to revoke the root token, and confirm `tofu -chdir=tofu/openbao plan` reports 0 changes.

### 2. Bootstrap the Authentik service account and publish its token

`tofu/authentik/tofu.sh` provides an explicit one-time bootstrap escape hatch (`AUTHENTIK_TOFU_BOOTSTRAP=1` with a pre-set `TF_VAR_authentik_token`). It never reads API tokens from SOPS files and refuses a pre-set `TF_VAR_authentik_token` unless `AUTHENTIK_TOFU_BOOTSTRAP=1` is set explicitly.

1. In a private terminal (`set +x`, `umask 077`), supply a temporary bootstrap Authentik admin token in `TF_VAR_authentik_token` and apply the reviewed `tofu/authentik` plan to create `authentik_rbac_role.opentofu`, `authentik_user.opentofu`, and its permission grants:
   ```bash
   set +x
   umask 077
   unset TF_LOG TF_LOG_PATH TF_LOG_CORE TF_LOG_PROVIDER
   work=$(mktemp -d)
   export AUTHENTIK_TOFU_BOOTSTRAP=1
   # Export TF_VAR_authentik_token from a temporary bootstrap credential in this private shell.
   just tofu-authentik plan -input=false -out="$work/bootstrap.tfplan"
   just tofu-authentik show "$work/bootstrap.tfplan"
   just tofu-authentik apply "$work/bootstrap.tfplan"
   role_id=$(just tofu-authentik output -raw opentofu_role_id)
   ```
2. Grant the single read-only `guardian.view_roleobjectpermission` permission to `OpenTofu Automation` using the same temporary bootstrap token. Authentik `2026.11.0`'s `GET /api/v3/rbac/permissions/roles/?uuid=<role>` endpoint (called by `goauthentik/authentik` `v2026.11.0` to refresh object-scoped `authentik_rbac_permission_role` grants) checks `guardian.view_roleobjectpermission`, while `GET /api/v3/rbac/permissions/` hides non-`authentik*` app labels so it cannot be declared as an `authentik_rbac_permission_role` resource:
   ```bash
   printf 'header = "Authorization: Bearer %s"\n' "$TF_VAR_authentik_token" |
     curl --fail --silent --show-error -X POST \
       --config - \
       -H 'Content-Type: application/json' \
       -d '{"permissions":["guardian.view_roleobjectpermission"]}' \
       "https://sso.jseba-auth.dev/api/v3/rbac/permissions/assigned_by_roles/$role_id/assign/"
   ```
3. Mint an API token for the `authentik-tofu` service account in Authentik (`intent=api`), place `{"token":"<value>"}` in `"$work/authentik-tofu.json"`, and publish it to `kv/services/authentik/tofu` with `-cas=0` using `openbao-publisher` per the [managed-service publish procedure](../../omni/secrets/README.md#managed-service-credentials-kvservicesservice).
4. Delete the temporary bootstrap Authentik token/account, unset `AUTHENTIK_TOFU_BOOTSTRAP` and `TF_VAR_authentik_token`, remove `"$work"`, and delete any leftover local legacy API token files.

### 3. Verify end-to-end access, privilege boundaries, and rotation

1. **End-to-end OpenTofu plan:** With `TF_VAR_authentik_token` and `AUTHENTIK_TOFU_BOOTSTRAP` unset and `svc/openbao-active` forwarded on `127.0.0.1:18200`, run `just tofu-authentik plan` and confirm **0 changes** and clean exit (no OpenBao revocation error).
2. **OpenBao privilege boundaries:**
   - Using an `authentik-tofu` login token: verify `bao kv get -mount=kv -field=token services/authentik/tofu >/dev/null` succeeds, `bao kv put -mount=kv ... services/authentik/tofu ...` is denied (403), and `bao kv get -mount=kv kubernetes/cluster-secrets/...` is denied (403); revoke the test token.
   - Using an `openbao-publisher` login token: verify `bao kv metadata get -mount=kv services/authentik/tofu` succeeds and `bao kv get -mount=kv services/authentik/tofu` is denied (403); revoke the test token.
3. **Authentik privilege boundaries:** Using the `authentik-tofu` API token in a private subshell:
   - Confirm `/api/v3/core/users/me/` reports `username == "authentik-tofu"`, `type == "service_account"`, `is_superuser == false`, and `groups == []`.
   - Confirm `GET /api/v3/core/users/?username=akadmin` returns 0 results and `GET /api/v3/core/groups/?name=authentik%20Admins` returns 0 results.
   - Confirm assigning a new permission to `OpenTofu Automation` (`POST /api/v3/rbac/permissions/assigned_by_roles/$role_id/assign/`) returns HTTP 403.
   - Confirm reading tokens (`/api/v3/core/tokens/`) returns HTTP 403.
4. **Rotation drill and backup:** Exercise the [token rotation](#token-rotation) procedure once, then run `bash omni/secrets/openbao-backup.sh` to capture an encrypted Raft snapshot containing the active configuration and secret.

## Token rotation

Routine rotation uses `openbao-publisher` and never requires an OpenBao root token:

1. Mint a replacement API token for `authentik-tofu` in Authentik while keeping the current token active.
2. With `svc/openbao-active` forwarded on `127.0.0.1:18200`, write `{"token":"<new-token>"}` to a private file in a `umask 077` temp directory.
3. Log in to OpenBao as `openbao-publisher`, read the current version with `bao kv metadata get -mount=kv services/authentik/tofu`, publish the replacement payload with `bao kv put -mount=kv -cas="$current_version" services/authentik/tofu @"$work/payload.json"`, and revoke the `openbao-publisher` token (see [managed-service credentials](../../omni/secrets/README.md#managed-service-credentials-kvservicesservice)).
4. Run `just tofu-authentik plan` (with `TF_VAR_authentik_token` unset) and confirm a clean plan (0 changes).
5. Revoke the prior `authentik-tofu` API token in Authentik, remove the temporary directory, and take a fresh [encrypted OpenBao backup](../../omni/secrets/README.md#encrypted-openbao-backups).

## Grafana OIDC pilot

LAB-14 first staged and tested a group-restricted Grafana application. The pilot now uses Authentik's default application access for signed-in users, as configured by `core_default_app_access` in [the adopted system settings](adopt.tf). Grafana assigns all OIDC sign-ins the Viewer role.

The provider generates the client secret. Its sensitive output is stored in the existing encrypted state. Authentik reveals that value only to a credential with `change_oauth2provider` permission on this provider (`OpenTofu Automation` includes this permission). Confirm the output is nonempty before publishing it. Keep the pilot user's interactive password in operator custody and outside the OpenTofu configuration and plan.

After changing the provider, verify the expected application access with an Authentik user who has no groups. Request `https://sso.jseba-auth.dev/application/o/grafana-pilot/.well-known/openid-configuration` over trusted HTTPS and verify the advertised issuer, authorization endpoint, token endpoint, userinfo endpoint, and JWKS URI against the Grafana overlay. [Grafana rollout and rollback](../../omni/monitoring/README.md#grafana-authentik-pilot)
