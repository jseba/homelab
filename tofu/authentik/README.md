# Authentik configuration with OpenTofu

This root manages Authentik system settings and OIDC providers/applications on Kosmos. Helm manages the Authentik deployment and its checked-in Blueprints: [k8s/apps/authentik/opentofu-blueprint.yaml](../../k8s/apps/authentik/opentofu-blueprint.yaml) reconciles the least-privilege `authentik-tofu` service account and API token, while [k8s/apps/authentik/rbac-blueprint.yaml](../../k8s/apps/authentik/rbac-blueprint.yaml) owns the scoped `Homelab Daily Admin` role, explicit non-superuser app/role groups (`forgejo-*`, `grafana-*`, `k8s-admins`), and guarded memberships for `josh_admin` and `josh`. The `akadmin` account, passwords, MFA devices, and break-glass procedure belong to the identity operator and remain outside OpenTofu management and outside the automation service account's permissions. [LAB-48](../../.scratch/authentik/issues/12-manage-authentik-with-opentofu.md)

The provider is pinned to `goauthentik/authentik` `2026.11.0`, matching the deployed Authentik release. Keeping bootstrap RBAC and user role assignments in `rbac-blueprint.yaml` eliminates the clean-slate reprovisioning deadlock (where `authentik-tofu` deliberately has no user/group/role write permissions) so `just tofu-authentik apply` succeeds in one shot against both existing and fresh databases. [Provider release](https://github.com/goauthentik/terraform-provider-authentik/releases/tag/v2026.11.0)

## Service account, Blueprint, and OpenBao credential delivery

The dedicated non-superuser Authentik service account `authentik-tofu` (`type = "service_account"`, `groups = []`), its scoped RBAC role `OpenTofu Automation`, and its API token are reconciled **declaratively** by the checked-in Authentik Blueprint [omni/authentik/opentofu-blueprint.yaml](../../omni/authentik/opentofu-blueprint.yaml) (mounted into `authentik-worker` alongside [omni/authentik/rbac-blueprint.yaml](../../omni/authentik/rbac-blueprint.yaml) via [omni/authentik/values.yaml](../../omni/authentik/values.yaml)):

- **Least-privilege RBAC:**
  - Global read-only lookups for flows, OAuth2 scope mappings, and certificate key-pair metadata (`fetch_certificate = false`, `fetch_key = false`; no private-key readback).
  - Read/edit access to adopted system settings and CRUD access to OAuth2 providers (including `change_oauth2provider` for `client_secret` readback) and applications.
  - Zero user, group, or role permissions—no `add_user`, `change_user`, `add_group`, `enable_group_superuser`, `assign_role_permissions`, token/password/MFA/impersonation permissions, and no access to `akadmin`, `authentik Admins`, or `OpenTofu Automation`.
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

`just tofu-authentik` automatically opens an ephemeral loopback `kubectl port-forward` to `openbao/svc/openbao-active:8200` (unless `BAO_ADDR` is already set), authenticates to OpenBao as `authentik-tofu`, fetches the Authentik API token, forwards `VAULT_*` for OpenBao OIDC secret publication, revokes the short-lived token, and closes the port-forward on exit.

When targeting the private Authentik Service instead of `https://sso.jseba-auth.dev` (for example during bootstrap), set `AUTHENTIK_TOFU_PORT_FORWARD=1` to also manage a temporary `authentik/svc/authentik-server:80` port-forward automatically.

From the repository root in `devenv shell`, keep `TF_VAR_authentik_token` and `VAULT_TOKEN` unset and run `just tofu-authentik`:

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

`just tofu-authentik` enforces AES-GCM encryption for remote GCS state (`gs://kosmos-a-tofu-state-194267936710/authentik`) and saved plans. Retain the recoverable state-key material across worktrees. [OpenTofu state and plan encryption](https://opentofu.org/docs/v1.13/language/state/encryption/)

## Declarative activation and verification

1. **OpenBao roles & policies:** Apply `omni/secrets/openbao-identities.yaml` and `tofu/openbao` using `openbao-tofu-apply` (creating `authentik-tofu` and `eso-openbao-authentik`, adding `kv/services/*` to `openbao-publisher`, and updating `openbao-tofu` read paths). Verify `tofu -chdir=tofu/openbao plan` with `openbao-tofu` reports 0 changes.
2. **Publish initial token to OpenBao:** Generate a random 64-character token in a `umask 077` private temp file (`{"token":"..."}`) and publish it to `kv/services/authentik/tofu` (`-cas=0`) via `openbao-publisher` (see [managed-service credentials](../../omni/secrets/README.md#managed-service-credentials-kvservicesservice)).
3. **Sync Secret via ESO & deploy Blueprint:**
   - Ensure `omni/authentik/namespaces.yaml` (labeled `k8s.jseba.dev/openbao-ca: "true"` so `trust-manager` syncs `authentik/openbao-ca` from `Bundle/openbao-ca`) is applied, then apply `omni/secrets/authentik-openbao-store.yaml` (creates `authentik/eso-openbao`, `SecretStore/openbao`, and `ExternalSecret/authentik-tofu-token`), `omni/authentik/opentofu-blueprint.yaml` (`ConfigMap/authentik-opentofu-blueprint`), and `omni/authentik/rbac-blueprint.yaml` (`ConfigMap/authentik-rbac-blueprint`).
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

2. Verify the OIDC discovery document over trusted HTTPS (`https://sso.jseba-auth.dev/application/o/nautobot/.well-known/openid-configuration`). `just tofu-authentik apply` publishes the generated `client_secret` directly to OpenBao (`oidc/nautobot`, and `oidc/grafana` for Grafana), so ESO delivers it automatically without manual `tofu output` piping or version files — converge with `just nautobot apply`. [Nautobot OIDC activation and break-glass recovery](../../omni/nautobot/README.md#5-authentik-oidc-integration-and-break-glass-recovery)
