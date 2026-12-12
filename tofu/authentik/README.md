# Authentik configuration with OpenTofu

This root manages Authentik configuration on Kosmos. Helm manages the Authentik deployment and its checked-in automation Blueprint. The initial imports target the existing `OIDC Operator Pilot` role definition and the instance settings, including `https://sso.jseba-auth.dev`. The `akadmin` account, passwords, MFA devices, and break-glass procedure belong to the identity operator and remain outside OpenTofu management and outside the automation service account's permissions. [LAB-48](../../.scratch/authentik/issues/12-manage-authentik-with-opentofu.md)

The provider is pinned to `goauthentik/authentik` `2026.11.0`, matching the deployed Authentik release. `rbac.tf` manages the `authentik_rbac.access_admin_interface` grant on the pilot role and its direct assignment to `josh_admin`. The user resource tracks the role list and ignores profile and password changes. The provider's native permission import fails to resolve grants because its read implementation needs the role and permission name in addition to the assignment ID. Its assign operation returns the original grant record when given an existing permission. [Provider release](https://github.com/goauthentik/terraform-provider-authentik/releases/tag/v2026.11.0) · [Permission importer source](https://github.com/goauthentik/terraform-provider-authentik/blob/v2026.11.0/pkg/provider/resource_rbac_permission_role.go)

## Service account, Blueprint, and OpenBao credential delivery

The dedicated non-superuser Authentik service account `authentik-tofu` (`type = "service_account"`, `groups = []`), its scoped RBAC role `OpenTofu Automation`, and its API token are reconciled **declaratively** by the checked-in Authentik Blueprint [omni/authentik/opentofu-blueprint.yaml](../../omni/authentik/opentofu-blueprint.yaml) (mounted into `authentik-worker` via [omni/authentik/values.yaml](../../omni/authentik/values.yaml)):

- **Least-privilege RBAC:**
  - Global read-only lookups for flows, OAuth2 scope mappings, and certificate key-pair metadata (`fetch_certificate = false`, `fetch_key = false`; no private-key readback).
  - Read/edit access to adopted system settings, CRUD access to OAuth2 providers (including `change_oauth2provider` for `client_secret` readback) and applications, and `view_role` / `add_role` / `change_role` on roles.
  - Object-scoped permissions restricted strictly to OpenTofu-managed objects: `assign_role_permissions` / `unassign_role_permissions` on `OIDC Operator Pilot` only (not on `OpenTofu Automation` itself), group CRUD on `Grafana Pilot` only, and user permissions only on `josh_admin` (view/change) and `grafana_pilot` (view/change/delete).
  - No global user or group permissions, no `enable_group_superuser`, no token/password/MFA/impersonation permissions, and no access to `akadmin` or `authentik Admins`.
- **Single source of truth in OpenBao:**
  - The API token lives in OpenBao at `kv/services/authentik/tofu` (`token` field) using the [managed-service credential pattern](../../omni/secrets/README.md#managed-service-credentials-kvservicesservice).
  - External Secrets Operator ([omni/secrets/authentik-openbao-store.yaml](../../omni/secrets/authentik-openbao-store.yaml)) syncs `kv/services/authentik/tofu` into the `authentik/authentik-tofu-token` Secret via the read-only `eso-openbao-authentik` OpenBao role.
  - Only `authentik-worker` mounts `authentik-tofu-token` read-only at `/etc/authentik/tofu-token/token`; the Blueprint loads it via `!File /etc/authentik/tofu-token/token` into `authentik_core.token` (`authentik-tofu-api`). No temporary Authentik admin bootstrap credential is required.

`tofu/authentik/tofu.sh` handles credential delivery automatically for commands that talk to Authentik (`plan`, `apply`, `refresh`, `import`, `destroy`):

1. Loads the local state/plan AES-GCM encryption key from `tofu/authentik/state-key.sops.yaml` (or `AUTHENTIK_TOFU_STATE_KEY_FILE`).
2. Requests a 10-minute Kubernetes ServiceAccount JWT for `openbao-admin/authentik-tofu` (`--audience=openbao`) and exchanges it at OpenBao `auth/kubernetes/login` (`role=authentik-tofu`), verifying TLS with `omni/secrets/openbao-ca.pem`.
3. Reads the `token` field from `kv/services/authentik/tofu` into ephemeral `TF_VAR_authentik_token` with `set +x` and `umask 077` (without exposing `BAO_TOKEN` to `tofu`).
4. Revokes the OpenBao client token (`bao token revoke -self`) and unsets `TF_VAR_authentik_token` in an `EXIT` trap regardless of OpenTofu's exit status.

Offline subcommands (`init`, `validate`, `fmt`, `show`, `output`, `state`, `providers`, `version`) skip OpenBao login. `AUTHENTIK_TOFU_BOOTSTRAP=1` with a pre-set `TF_VAR_authentik_token` remains available as an explicit escape hatch without ever falling back to SOPS.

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

## Declarative activation and verification

1. **OpenBao roles & policies:** Apply `omni/secrets/openbao-identities.yaml` and `tofu/openbao` using `openbao-tofu-apply` (creating `authentik-tofu` and `eso-openbao-authentik`, adding `kv/services/*` to `openbao-publisher`, and updating `openbao-tofu` read paths). Verify `tofu -chdir=tofu/openbao plan` with `openbao-tofu` reports 0 changes.
2. **Publish initial token to OpenBao:** Generate a random 64-character token in a `umask 077` private temp file (`{"token":"..."}`) and publish it to `kv/services/authentik/tofu` (`-cas=0`) via `openbao-publisher` (see [managed-service credentials](../../omni/secrets/README.md#managed-service-credentials-kvservicesservice)).
3. **Sync Secret via ESO & deploy Blueprint:**
   - Apply `omni/secrets/openbao-trust.yaml` (adds `authentik/openbao-ca` ConfigMap), `omni/secrets/authentik-openbao-store.yaml` (creates `authentik/eso-openbao`, `SecretStore/openbao`, and `ExternalSecret/authentik-tofu-token`), and `omni/authentik/opentofu-blueprint.yaml` (`ConfigMap/authentik-opentofu-blueprint`).
   - Wait for `SecretStore/openbao` and `ExternalSecret/authentik-tofu-token` in `authentik` to become `Ready`.
   - Upgrade the pinned Authentik Helm release with `omni/authentik/values.yaml` (per [omni/authentik/README.md](../../omni/authentik/README.md#preview-and-install)) and wait for `authentik-worker` rollout and Blueprint application.
4. **Verify end-to-end access and boundaries:**
   - Run `just tofu-authentik plan` (with `TF_VAR_authentik_token` unset) and confirm **0 changes** and clean OpenBao token revocation.
   - Verify OpenBao privilege boundaries (`authentik-tofu` read-only on `kv/data/services/authentik/*`, denied write, denied `kv/data/kubernetes/cluster-secrets/*`; `openbao-publisher` write+metadata on `kv/services/*`, denied value reads).
   - Verify Authentik privilege boundaries using the `authentik-tofu` token: `/api/v3/core/users/me/` reports `type == "service_account"`, `is_superuser == false`, `groups == []`; `akadmin` and `authentik Admins` return 0 results; self-assigning permissions to `OpenTofu Automation` and reading `/api/v3/core/tokens/` return HTTP 403.
   - Exercise [token rotation](#token-rotation) once and run `bash omni/secrets/openbao-backup.sh`.

## Token rotation

Routine rotation is declarative and requires no Authentik admin session or OpenBao root token:

1. Generate a replacement random API token (for example `openssl rand -hex 32`) and write `{"token":"<new-token>"}` to a private file inside a `umask 077` temp directory.
2. With `svc/openbao-active` forwarded on `127.0.0.1:18200`, log in as `openbao-publisher`, read `current_version` with `bao kv metadata get -mount=kv services/authentik/tofu`, publish the replacement with `bao kv put -mount=kv -cas="$current_version" services/authentik/tofu @"$work/payload.json"`, and revoke the `openbao-publisher` token.
3. Wait for ESO to refresh `ExternalSecret/authentik-tofu-token` (or trigger an immediate refresh by annotating `force-sync`), wait for kubelet to update `/etc/authentik/tofu-token/token` in `authentik-worker`, and trigger blueprint reconciliation (no pod restart needed):
   ```bash
   kubectl --context sebalabs-kosmos-a -n authentik exec deployment/authentik-worker -c worker -- \
     ak apply_blueprint mounted/cm-authentik-opentofu-blueprint/opentofu-service-account.yaml
   ```
4. Run `just tofu-authentik plan` (with `TF_VAR_authentik_token` unset) and confirm **0 changes** using the rotated token, remove the temp directory, and run `bash omni/secrets/openbao-backup.sh`.

## Grafana OIDC pilot

LAB-14 first staged and tested a group-restricted Grafana application. The pilot now uses Authentik's default application access for signed-in users, as configured by `core_default_app_access` in [the adopted system settings](adopt.tf). Grafana assigns all OIDC sign-ins the Viewer role.

The provider generates the client secret. Its sensitive output is stored in the existing encrypted state. Authentik reveals that value only to a credential with `change_oauth2provider` permission on this provider (`OpenTofu Automation` includes this permission). Confirm the output is nonempty before publishing it. Keep the pilot user's interactive password in operator custody and outside the OpenTofu configuration and plan.

After changing the provider, verify the expected application access with an Authentik user who has no groups. Request `https://sso.jseba-auth.dev/application/o/grafana-pilot/.well-known/openid-configuration` over trusted HTTPS and verify the advertised issuer, authorization endpoint, token endpoint, userinfo endpoint, and JWKS URI against the Grafana overlay. [Grafana rollout and rollback](../../omni/monitoring/README.md#grafana-authentik-pilot)

## Nautobot OIDC provider (`LAB-68`)

[nautobot.tf](nautobot.tf) provisions the confidential OIDC provider (`client_id = "kosmos-nautobot"`, `issuer_mode = "per_provider"`) and application (`slug = "nautobot"`, `meta_launch_url = "https://nautobot.apps.jseba.dev/"`) with strict authorization callback `https://nautobot.apps.jseba.dev/complete/oidc/` and scopes `openid`, `profile`, and `email`. The Blueprint-managed `OpenTofu Automation` role assigned to `authentik-tofu` already includes global CRUD permissions on OAuth2 providers (including `change_oauth2provider` for `client_secret` readback) and applications, so no Blueprint or RBAC changes are required.

1. Start the OpenBao active-service loopback forward on `127.0.0.1:18200` (and, if targeting the private Authentik Service instead of `https://sso.jseba-auth.dev`, forward `svc/authentik-server` on `127.0.0.1:9000` with `TF_VAR_authentik_url=http://127.0.0.1:9000`), keep `TF_VAR_authentik_token` **unset** so `tofu/authentik/tofu.sh` fetches and revokes the `authentik-tofu` credential via OpenBao automatically, and plan/apply against the single encrypted Authentik state (pass `-backend-config="path=/path/to/authoritative/terraform.tfstate"` on `init -reconfigure` when running from another worktree):

   ```bash
   set +x
   umask 077
   unset TF_LOG TF_LOG_PATH TF_LOG_CORE TF_LOG_PROVIDER TF_ENCRYPTION TF_VAR_authentik_token
   work=$(mktemp -d)
   trap 'rm -rf -- "$work"' EXIT
   just tofu-authentik init -lockfile=readonly
   just tofu-authentik validate
   just tofu-authentik plan -input=false -out="$work/nautobot-oidc.tfplan"
   just tofu-authentik show "$work/nautobot-oidc.tfplan"
   # After reviewing the plan:
   just tofu-authentik apply "$work/nautobot-oidc.tfplan"
   ```

2. Verify the OIDC discovery document over trusted HTTPS (`https://sso.jseba-auth.dev/application/o/nautobot/.well-known/openid-configuration`), read `just tofu-authentik output -raw nautobot_oidc_client_secret` (an offline encrypted-state read that skips OpenBao login) into a `umask 077` temporary file, publish it to Google Secret Manager container `kosmos-a-nautobot-oidc`, record the numeric version under `oidc_client_secret_version` in [omni/nautobot/secret-versions.json](../../omni/nautobot/secret-versions.json), and converge with `just nautobot apply`. [Nautobot OIDC activation and break-glass recovery](../../omni/nautobot/README.md#5-authentik-oidc-integration-and-break-glass-recovery)
