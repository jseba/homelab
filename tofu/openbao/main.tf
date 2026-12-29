resource "vault_mount" "kv" {
  path    = "kv"
  type    = "kv"
  options = { version = "2" }

  lifecycle {
    prevent_destroy = true
  }
}

resource "vault_kv_secret_backend_v2" "config" {
  mount                = vault_mount.kv.path
  cas_required         = true
  max_versions         = 10
  delete_version_after = 0
}

# Dedicated KV v2 mount for OpenTofu-managed Authentik OIDC client secrets.
# Kept separate from `kv/` so human-published secrets retain `cas_required = true`
# while `tofu/authentik` can declaratively create and rotate OIDC secrets.
resource "vault_mount" "oidc" {
  path    = "oidc"
  type    = "kv"
  options = { version = "2" }

  lifecycle {
    prevent_destroy = true
  }
}

resource "vault_kv_secret_backend_v2" "oidc_config" {
  mount                = vault_mount.oidc.path
  cas_required         = false
  max_versions         = 10
  delete_version_after = 0
}

# Dedicated KV v2 mount for Woodpecker CI pipeline secrets (LAB-148).
# Isolated from runtime infrastructure secrets in `kv/` and OIDC secrets in `oidc/`.
# `cas_required = false` allows `tofu/forgejo` to declaratively scaffold `_placeholder`
# paths while retaining 10-version history; operators may still pass explicit CAS.
resource "vault_mount" "ci" {
  path    = "ci"
  type    = "kv"
  options = { version = "2" }

  lifecycle {
    prevent_destroy = true
  }
}

resource "vault_kv_secret_backend_v2" "ci_config" {
  mount                = vault_mount.ci.path
  cas_required         = false
  max_versions         = 10
  delete_version_after = 0
}

resource "vault_auth_backend" "kubernetes" {
  path = "kubernetes"
  type = "kubernetes"

  lifecycle {
    prevent_destroy = true
  }
}

resource "vault_kubernetes_auth_backend_config" "this" {
  backend                = vault_auth_backend.kubernetes.path
  kubernetes_host        = "https://kubernetes.default.svc:443"
  disable_local_ca_jwt   = false
  disable_iss_validation = true
}

resource "vault_auth_backend" "recovery" {
  path = "recovery-userpass"
  type = "userpass"

  lifecycle {
    prevent_destroy = true
  }
}

resource "vault_kubernetes_auth_backend_role" "identity" {
  for_each = local.kubernetes_identities

  backend                          = vault_auth_backend.kubernetes.path
  role_name                        = each.key
  bound_service_account_names      = [each.value.service_account]
  bound_service_account_namespaces = [each.value.namespace]
  audience                         = "openbao"
  token_policies                   = [vault_policy.identity[each.key].name]
  token_type                       = "service"
  token_no_default_policy          = true
  token_ttl                        = 900
  token_explicit_max_ttl           = 900
}
