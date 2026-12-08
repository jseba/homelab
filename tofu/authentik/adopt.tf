resource "authentik_rbac_role" "oidc_operator_pilot" {
  name = "OIDC Operator Pilot"

  lifecycle {
    prevent_destroy = true
  }
}

import {
  to = authentik_rbac_role.oidc_operator_pilot
  id = "1a650e8d-f07e-41a7-ab95-db8ea4eeffaa"
}

resource "authentik_system_settings" "instance" {
  base_url               = "https://sso.jseba-auth.dev"
  default_token_duration = "days=1"
  flags = jsonencode({
    core_default_app_access                = true
    enterprise_audit_include_expanded_diff = false
    flows_continuous_login                 = false
    rbac_custom_permissions                = false
  })

  lifecycle {
    prevent_destroy = true
  }
}

import {
  to = authentik_system_settings.instance
  id = "system_settings"
}
