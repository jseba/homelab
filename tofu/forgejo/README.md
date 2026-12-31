# Forgejo configuration with OpenTofu

This root manages declarative Forgejo resources on `kosmos-a` (`https://git.apps.jseba.dev`) using `svalabs/forgejo` (`= 1.7.1`), storing client-side AWS KMS encrypted state in `s3://sebalabs-tofu-state-530259686333/forgejo/terraform.tfstate`.

## Ownership Boundaries

| Domain | Owner | Notes |
| --- | --- | --- |
| `app.ini`, OIDC auth source, break-glass `forgejo-admin` | [k8s/apps/forgejo/workload.yaml](../../k8s/apps/forgejo/workload.yaml) | Cold-bootstrap dependency (`init-bootstrap`) |
| Human OIDC users (`josh`, `josh_admin`) & team memberships (`sebalabs/Owners`, `sebalabs/maintainers`, `sebalabs/platform-admins`) | [k8s/apps/authentik/rbac-blueprint.yaml](../../k8s/apps/authentik/rbac-blueprint.yaml) | Reconciled by Forgejo OIDC `--group-team-map` + `--group-team-map-removal` (`josh` stepped down to non-admin `maintainers`; `josh_admin` holds `Owners` + `platform-admins`) |
| Non-human CI users (`forgejo-ci-pull`, `forgejo-ci-push`), teams (`maintainers`, `platform-admins`, `oci-pull`, `oci-push`), CI team memberships, org repos (`sebalabs/homelab`), branch protections (`main`), and OpenBao `ci/` KV path `_placeholder` scaffolding | **`tofu/forgejo/`** | Managed here via `svalabs/forgejo` + `opentofu/vault` (`forgejo-tofu` ACL is restricted strictly to `_placeholder` sentinels under `ci/`; human OIDC team memberships are never managed here) |
| `sebalabs` org object | Referenced via `data "forgejo_organization"` | Pending upstream `import` support (`svalabs/terraform-provider-forgejo#166` / `#248`) |
| GitHub push-mirror (`sebalabs/homelab` → `github.com/jseba/homelab`) | OpenBao `kv/services/forgejo/mirror` + Forgejo API | Push mirrors unsupported in `svalabs/forgejo` (`#108`) |
| Woodpecker OAuth2 client & bot PAT minting (`forgejo-ci-pull`, `forgejo-ci-push`, `forgejo-tofu`) | OpenBao seeding scripts (`scripts/provision-forgejo-*.sh`) | Forgejo API forbids PAT-authenticated PAT creation |

## Authentication & Routine Session

`just tofu-forgejo` wraps [tofu.sh](tofu.sh) and [tofu/lib/tofu-common.sh](../lib/tofu-common.sh):

1. Mints a 10-minute Kubernetes ServiceAccount JWT for `openbao-admin/forgejo-tofu` (`--audience=openbao`) and logs into OpenBao role `forgejo-tofu` (read-only on `kv/data/services/forgejo/tofu` + `_placeholder`-only scaffolding under `ci/`).
2. Reads the `forgejo-tofu` Site Admin API token (scopes `write:admin,write:organization,write:repository,write:user`, explicitly excluding `write:package`) into ephemeral `TF_VAR_forgejo_api_token` and exports `VAULT_TOKEN` for `ci_secrets.tf` path scaffolding.
3. Revokes the short-lived OpenBao token and unsets `TF_VAR_forgejo_api_token` in an `EXIT` trap regardless of exit status.

```bash
just tofu-forgejo init
just tofu-forgejo plan
just tofu-forgejo apply
```

Set `FORGEJO_TOFU_PORT_FORWARD=1` to target `forgejo/svc/forgejo-http:3000` over an automatic loopback port-forward during bootstrap, or `FORGEJO_TOFU_BOOTSTRAP=1` with `TF_VAR_forgejo_api_token` set for break-glass use.

## One-Time Bootstrap & Adoption

1. Reconcile `openbao-admin/forgejo-tofu` ([openbao-identities.yaml](../../k8s/bootstrap/secrets/openbao-identities.yaml)) and apply `just tofu-openbao apply` so the `forgejo-tofu` OpenBao Kubernetes auth role and policy exist.
2. Provision `forgejo-tofu` and seed `kv/services/forgejo/tofu` using a short-lived `josh_admin` Forgejo PAT (`write:admin` + `write:organization`):
   ```bash
   FORGEJO_ADMIN_TOKEN='<josh_admin-pat>' ./scripts/provision-forgejo-tofu.sh
   ```
3. Initialize and import existing live Forgejo resources before the first apply:
   ```bash
   just tofu-forgejo init
   just tofu-forgejo import forgejo_user.ci_pull forgejo-ci-pull
   just tofu-forgejo import forgejo_user.ci_push forgejo-ci-push
   just tofu-forgejo import forgejo_team.oci_pull sebalabs/oci-pull
   just tofu-forgejo import forgejo_team.oci_push sebalabs/oci-push
   just tofu-forgejo import forgejo_repository.homelab sebalabs/homelab
   just tofu-forgejo import forgejo_branch_protection.homelab_main sebalabs/homelab/main
   just tofu-forgejo plan
   ```
