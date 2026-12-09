# Authentik configuration with OpenTofu

This root manages Authentik configuration on Kosmos. Helm manages the Authentik deployment. The initial imports target the existing `OIDC Operator Pilot` role definition and the instance settings, including `https://sso.jseba-auth.dev`. The `akadmin` account, passwords, MFA devices, and break-glass procedure belong to the identity operator. [LAB-48](../../.scratch/authentik/issues/12-manage-authentik-with-opentofu.md)

The provider is pinned to `goauthentik/authentik` `2026.11.0`, matching the deployed Authentik release. `rbac.tf` manages the `authentik_rbac.access_admin_interface` grant on the pilot role and its direct assignment to `josh_admin`. The user resource tracks the role list and ignores profile and password changes. The provider's native permission import fails to resolve grants because its read implementation needs the role and permission name in addition to the assignment ID. Its assign operation returns the original grant record when given an existing permission. [Provider release](https://github.com/goauthentik/terraform-provider-authentik/releases/tag/v2026.11.0) · [Permission importer source](https://github.com/goauthentik/terraform-provider-authentik/blob/v2026.11.0/pkg/provider/resource_rbac_permission_role.go)

## Private API and credentials

Use an Omni-authenticated port-forward during private bootstrap. The provider defaults to the canonical HTTPS URL when the application route is available. TLS certificate verification is enabled for HTTPS.

```bash
kubectl --context sebalabs-kosmos-a -n authentik port-forward \
  --address 127.0.0.1 svc/authentik-server 9000:80
```

Use a scoped API service account. The existing-object preview and import require `authentik_rbac.view_role` and `authentik_rbac.view_system_settings`. Grant additional write permissions for the specific resources an operator will change. Store its token using SOPS and repo age encryption, then pass it as an ephemeral input from a private terminal. Use fresh credentials for the live apply session.

```bash
set +x
unset TF_LOG TF_LOG_PATH TF_LOG_CORE TF_LOG_PROVIDER
export TF_VAR_authentik_url=http://127.0.0.1:9000
export TF_VAR_authentik_token="$(sops --decrypt --extract '["token"]' /absolute/path/authentik-api.sops.yaml)"
```

## Review the adoption

Run from the repository root in the project shell. `just tofu-authentik` loads the dedicated SOPS-encrypted state key and enforces AES-GCM encryption for local state and saved plans. Use one authoritative `tofu/authentik/terraform.tfstate` across worktrees. Keep its encrypted backup together with the recoverable SOPS key material. The `AUTHENTIK_TOFU_STATE_KEY_FILE` override takes an absolute path to a SOPS YAML file with a `passphrase` field. [OpenTofu state and plan encryption](https://opentofu.org/docs/v1.13/language/state/encryption/)

```bash
umask 077
work=$(mktemp -d)
just tofu-authentik init -lockfile=readonly
just tofu-authentik validate
just tofu-authentik plan -input=false -out="$work/adoption.tfplan"
just tofu-authentik show "$work/adoption.tfplan"
```

Review `adopt.tf` and `rbac.tf` together for an adoption. The role and instance settings have import IDs. The operator account also has an import ID. For the existing dashboard grant, verify the role and permission in an initial add plan and use a credential with `assign_role_permissions` and `add_role` on that role object. The exact assignment returns grant ID `272`. After applying, run a fresh plan against the same state to verify convergence. Unset the token and close the port-forward at the end of the session.

## Grafana OIDC pilot

LAB-14 first staged and tested a group-restricted Grafana application. The pilot now uses Authentik's default application access for signed-in users, as configured by `core_default_app_access` in [the adopted system settings](adopt.tf). Grafana assigns all OIDC sign-ins the Viewer role.

The provider generates the client secret. Its sensitive output is stored in the existing encrypted state. Authentik reveals that value only to a credential with `change_oauth2provider` permission on this provider. Use an object-scoped credential for any refresh or apply that persists the Grafana provider to state, and confirm the output is nonempty before publishing it. Keep the pilot user's interactive password in operator custody and outside the OpenTofu configuration and plan.

After changing the provider, verify the expected application access with an Authentik user who has no groups. Request `https://sso.jseba-auth.dev/application/o/grafana-pilot/.well-known/openid-configuration` over trusted HTTPS and verify the advertised issuer, authorization endpoint, token endpoint, userinfo endpoint, and JWKS URI against the Grafana overlay. [Grafana rollout and rollback](../../omni/monitoring/README.md#grafana-authentik-pilot)
