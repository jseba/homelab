locals {
  self_service_policy = <<-EOT
    path "auth/token/lookup-self" {
      capabilities = ["read"]
    }
    path "auth/token/revoke-self" {
      capabilities = ["update"]
    }
  EOT

  identity_policies = {
    eso-openbao       = <<-EOT
      path "kv/data/kubernetes/cluster-secrets/*" {
        capabilities = ["read"]
      }
    EOT
    openbao-publisher = <<-EOT
      path "kv/data/kubernetes/cluster-secrets/*" {
        capabilities = ["create", "update"]
      }
      path "kv/metadata/kubernetes/cluster-secrets/*" {
        capabilities = ["read"]
      }
    EOT
    openbao-tofu      = <<-EOT
      path "sys/mounts/kv" { capabilities = ["read"] }
      path "sys/mounts/auth/kubernetes" { capabilities = ["read"] }
      path "sys/mounts/auth/recovery-userpass" { capabilities = ["read"] }
      path "sys/mounts/auth/kubernetes/tune" { capabilities = ["read"] }
      path "sys/mounts/auth/recovery-userpass/tune" { capabilities = ["read"] }
      path "sys/auth/kubernetes" { capabilities = ["read"] }
      path "sys/auth/recovery-userpass" { capabilities = ["read"] }
      path "auth/kubernetes/config" { capabilities = ["read"] }
      path "auth/kubernetes/role/eso-openbao" { capabilities = ["read"] }
      path "auth/kubernetes/role/openbao-publisher" { capabilities = ["read"] }
      path "auth/kubernetes/role/openbao-tofu" { capabilities = ["read"] }
      path "sys/policies/acl/eso-openbao" { capabilities = ["read"] }
      path "sys/policies/acl/openbao-publisher" { capabilities = ["read"] }
      path "sys/policies/acl/openbao-tofu" { capabilities = ["read"] }
      path "sys/policies/acl/openbao-root-recovery" { capabilities = ["read"] }
      path "sys/storage/raft/configuration" { capabilities = ["read"] }
      path "sys/storage/raft/snapshot" { capabilities = ["read"] }
      path "kv/config" {
        capabilities = ["create", "read", "update"]
        allowed_parameters = {
          cas_required         = []
          delete_version_after = []
          max_versions         = []
        }
      }
    EOT
  }
}

resource "vault_policy" "identity" {
  for_each = local.identity_policies
  name     = each.key
  policy   = "${each.value}\n${local.self_service_policy}"
}

resource "vault_policy" "root_recovery" {
  name   = "openbao-root-recovery"
  policy = <<-EOT
    path "sys/generate-root-token/attempt" {
      capabilities = ["read", "create", "update", "delete"]
    }
    path "sys/generate-root-token/update" {
      capabilities = ["create", "update"]
    }
    ${local.self_service_policy}
  EOT
}
