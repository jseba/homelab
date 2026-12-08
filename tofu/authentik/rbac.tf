resource "authentik_user" "oidc_operator" {
  username = "josh_admin"
  roles    = [authentik_rbac_role.oidc_operator_pilot.id]

  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      attributes, email, groups, is_active, name, password, path, type, username,
    ]
  }
}

import {
  to = authentik_user.oidc_operator
  id = "8"
}

resource "authentik_rbac_permission_role" "pilot_dashboard_access" {
  role       = authentik_rbac_role.oidc_operator_pilot.id
  permission = "authentik_rbac.access_admin_interface"

  lifecycle {
    prevent_destroy = true
  }
}
