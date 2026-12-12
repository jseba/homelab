# Scoped non-superuser Authentik service account and least-privilege RBAC role
# for routine `tofu/authentik` plans and applies.
#
# Security boundaries enforced here:
# - No group membership (`groups = []`), so `is_superuser` is always false.
# - No global user or group permissions, keeping `akadmin`, `authentik Admins`,
#   personal operator passwords/MFA, and unrelated accounts outside reach.
# - No global `assign_role_permissions` / `unassign_role_permissions`, so the
#   service account cannot grant additional permissions to its own role.
# - No token, password, impersonation, MFA authenticator, or private-key perms.
#
# Note on refreshing object-scoped `authentik_rbac_permission_role` grants:
# `goauthentik/authentik` v2026.11.0 reads object permissions via
# `GET /api/v3/rbac/permissions/roles/?uuid=<role>`, which Authentik's
# `ObjectFilter` gates on `guardian.view_roleobjectpermission`. Because
# `GET /api/v3/rbac/permissions/` hides non-`authentik*` app labels, that single
# read-only permission cannot be declared as an `authentik_rbac_permission_role`
# resource without failing refresh and is granted once during bootstrap (see
# `tofu/authentik/README.md`).

locals {
  opentofu_global_permissions = toset([
    # Read-only lookups for data sources in this root (no certificate/key readback).
    "authentik_flows.view_flow",
    "authentik_providers_oauth2.view_scopemapping",
    "authentik_crypto.view_certificatekeypair",

    # Adopted instance system settings.
    "authentik_rbac.view_system_settings",
    "authentik_rbac.edit_system_settings",

    # Managed OAuth2/OIDC providers (`change_oauth2provider` is also required by
    # Authentik to read back `client_secret` on refresh/plan).
    "authentik_providers_oauth2.view_oauth2provider",
    "authentik_providers_oauth2.add_oauth2provider",
    "authentik_providers_oauth2.change_oauth2provider",
    "authentik_providers_oauth2.delete_oauth2provider",

    # Managed applications.
    "authentik_core.view_application",
    "authentik_core.add_application",
    "authentik_core.change_application",
    "authentik_core.delete_application",

    # Managed RBAC roles (`add_role` and `change_role` are also required by
    # Authentik alongside object-scoped role-permission assignment/unassignment
    # and user role updates; `assign_role_permissions` is NOT granted globally).
    "authentik_rbac.view_role",
    "authentik_rbac.add_role",
    "authentik_rbac.change_role",
  ])

  opentofu_object_permissions = {
    "oidc_operator_pilot:assign_role_permissions" = {
      model      = "authentik_rbac.role"
      object_id  = authentik_rbac_role.oidc_operator_pilot.id
      permission = "authentik_rbac.assign_role_permissions"
    }
    "oidc_operator_pilot:unassign_role_permissions" = {
      model      = "authentik_rbac.role"
      object_id  = authentik_rbac_role.oidc_operator_pilot.id
      permission = "authentik_rbac.unassign_role_permissions"
    }

    "grafana_pilot_group:view_group" = {
      model      = "authentik_core.group"
      object_id  = authentik_group.grafana_pilot.id
      permission = "authentik_core.view_group"
    }
    "grafana_pilot_group:change_group" = {
      model      = "authentik_core.group"
      object_id  = authentik_group.grafana_pilot.id
      permission = "authentik_core.change_group"
    }
    "grafana_pilot_group:delete_group" = {
      model      = "authentik_core.group"
      object_id  = authentik_group.grafana_pilot.id
      permission = "authentik_core.delete_group"
    }

    "oidc_operator_user:view_user" = {
      model      = "authentik_core.user"
      object_id  = authentik_user.oidc_operator.id
      permission = "authentik_core.view_user"
    }
    "oidc_operator_user:change_user" = {
      model      = "authentik_core.user"
      object_id  = authentik_user.oidc_operator.id
      permission = "authentik_core.change_user"
    }

    "grafana_pilot_user:view_user" = {
      model      = "authentik_core.user"
      object_id  = authentik_user.grafana_pilot.id
      permission = "authentik_core.view_user"
    }
    "grafana_pilot_user:change_user" = {
      model      = "authentik_core.user"
      object_id  = authentik_user.grafana_pilot.id
      permission = "authentik_core.change_user"
    }
    "grafana_pilot_user:delete_user" = {
      model      = "authentik_core.user"
      object_id  = authentik_user.grafana_pilot.id
      permission = "authentik_core.delete_user"
    }

    "opentofu_user:view_user" = {
      model      = "authentik_core.user"
      object_id  = authentik_user.opentofu.id
      permission = "authentik_core.view_user"
    }
    "opentofu_user:change_user" = {
      model      = "authentik_core.user"
      object_id  = authentik_user.opentofu.id
      permission = "authentik_core.change_user"
    }
  }
}

resource "authentik_rbac_role" "opentofu" {
  name = "OpenTofu Automation"

  lifecycle {
    prevent_destroy = true
  }
}

resource "authentik_user" "opentofu" {
  username  = "authentik-tofu"
  name      = "OpenTofu Automation"
  path      = "service-accounts"
  type      = "service_account"
  is_active = true
  groups    = []
  roles     = [authentik_rbac_role.opentofu.id]

  lifecycle {
    prevent_destroy = true
  }
}

resource "authentik_rbac_permission_role" "opentofu_global" {
  for_each = local.opentofu_global_permissions

  role       = authentik_rbac_role.opentofu.id
  permission = each.value
}

resource "authentik_rbac_permission_role" "opentofu_object" {
  for_each = local.opentofu_object_permissions

  role       = authentik_rbac_role.opentofu.id
  model      = each.value.model
  object_id  = each.value.object_id
  permission = each.value.permission
}

output "opentofu_role_id" {
  description = "UUID of the scoped OpenTofu Automation RBAC role."
  value       = authentik_rbac_role.opentofu.id
}

output "opentofu_service_account_id" {
  description = "Primary key of the scoped Authentik OpenTofu service account."
  value       = authentik_user.opentofu.id
}
