# Manage Authentik configuration with OpenTofu

Status: resolved
Type: task
Linear: [LAB-48](https://linear.app/sebalabs/issue/LAB-48/manage-authentik-configuration-with-opentofu)
Blocked by: 07

Adopt operator-managed Authentik configuration in the Kosmos instance before the Grafana OIDC pilot. Use the private bootstrap API path, a scoped automation identity, and an encrypted OpenTofu state and plan.

- Inventory existing roles, groups, assignments, and integrations. Start with the existing `OIDC Operator Pilot` role and identify which related objects the provider can import.
- Review a live adoption plan that preserves existing configuration and verify a clean plan after approved imports. Keep `akadmin`, personal credentials, MFA enrollment and break-glass recovery with the identity operator.
- Use the OpenTofu root for future managed Authentik changes and the LAB-14 Grafana integration.

## Progress

- Created `tofu/authentik` with the official Authentik provider `2026.11.0`, a provider lockfile verified against the upstream release asset digests, an ephemeral API token input, and enforced encryption for state and saved plans. The dedicated passphrase is protected by the repo age recipients.
- On December 8, 2026 the live root found zero applications and zero OAuth2/OIDC providers. The custom `OIDC Operator Pilot` role has the dashboard access grant and one direct user assignment. The provider's role definition can be imported by UUID. The grant importer requires additional role and permission context that its current import implementation does not populate. The direct user assignment also needs an adoption path.
- The first live preview found two provider defaults that would alter instance settings. The configuration now preserves the existing one-day default token duration and current feature flags. A second live preview through the private forward showed **2 to import, 0 to add, 0 to change, 0 to destroy** for the pilot role and instance settings. The plan is encrypted, its JSON has no API token input value, and no state was written. The read-only preview identity and token were removed and the forward was closed.
- The operator approved the two imports. OpenTofu applied the saved plan to encrypted state, reporting **2 imported, 0 added, 0 changed, 0 destroyed**. A fresh live plan was clean.
- Inventoried the existing dashboard-access grant as Authentik grant `272` and the direct role assignment as assignment `2` on `josh_admin` (user `8`). A rolled-back transaction verified that assigning the same dashboard permission returns grant `272` and leaves the set of grants unchanged. The user resource manages the role list and leaves the credential and profile fields to the operator.
- A live read-only preview in disposable state confirmed that the provider's native permission import returns `permission not found`. The user assignment import preview had no updates or deletions. The alternate grant path uses the provider's ordinary assign operation, which returns the existing grant ID.

## Answer

- Applied the role and instance settings imports. Imported `josh_admin` (user `8`) with its existing direct pilot role assignment. OpenTofu tracks only the operator account's role list for reconciliation.
- Authentik required both `assign_role_permissions` and `add_role` on the target role for the grant operation. The final temporary identity held both permissions on the pilot role only. OpenTofu recorded the existing grant as `272`. A live check confirmed the original grant `272` and direct assignment `2` are still the only records on that role.
- The encrypted state contains the four managed resources. A fresh live plan reports no changes. The temporary identities, roles, and tokens were removed and the private forwards were closed.

[OpenTofu runbook](../../../tofu/authentik/README.md)
