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
  for_each = {
    eso-openbao       = "cluster-secrets"
    openbao-publisher = "openbao-admin"
    openbao-tofu      = "openbao-admin"
  }

  backend                          = vault_auth_backend.kubernetes.path
  role_name                        = each.key
  bound_service_account_names      = [each.key]
  bound_service_account_namespaces = [each.value]
  audience                         = "openbao"
  token_policies                   = [vault_policy.identity[each.key].name]
  token_type                       = "service"
  token_no_default_policy          = true
  token_ttl                        = 900
  token_explicit_max_ttl           = 900
}
