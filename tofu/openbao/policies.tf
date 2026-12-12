locals {
  # Per-service credential readers bound to ServiceAccounts in openbao-admin.
  # Map key is the KSA, Kubernetes auth role, and ACL policy name (convention:
  # <service>-tofu); map value is the service prefix under kv/data/services/<service>/*.
  service_readers = {
    authentik-tofu = "authentik"
  }

  kubernetes_identities = merge(
    {
      eso-openbao        = "cluster-secrets"
      openbao-publisher  = "openbao-admin"
      openbao-tofu       = "openbao-admin"
      openbao-tofu-apply = "openbao-admin"
    },
    {
      for role_name in keys(local.service_readers) : role_name => "openbao-admin"
    },
  )

  self_service_policy = <<-EOT
    path "auth/token/lookup-self" {
      capabilities = ["read"]
    }
    path "auth/token/revoke-self" {
      capabilities = ["update"]
    }
  EOT

  service_reader_policies = {
    for role_name, service in local.service_readers : role_name => <<-EOT
      path "kv/data/services/${service}/*" {
        capabilities = ["read"]
      }
    EOT
  }

  openbao_tofu_role_paths = join("\n", [
    for role_name in sort(keys(local.kubernetes_identities)) :
    "path \"auth/kubernetes/role/${role_name}\" { capabilities = [\"read\"] }"
  ])

  openbao_tofu_policy_paths = join("\n", [
    for policy_name in sort(concat(keys(local.kubernetes_identities), ["openbao-root-recovery"])) :
    "path \"sys/policies/acl/${policy_name}\" { capabilities = [\"read\"] }"
  ])

  identity_policies = merge(
    {
      eso-openbao        = <<-EOT
        path "kv/data/kubernetes/cluster-secrets/*" {
          capabilities = ["read"]
        }
      EOT
      openbao-publisher  = <<-EOT
        path "kv/data/kubernetes/cluster-secrets/*" {
          capabilities = ["create", "update"]
        }
        path "kv/metadata/kubernetes/cluster-secrets/*" {
          capabilities = ["read"]
        }
        path "kv/data/services/*" {
          capabilities = ["create", "update"]
        }
        path "kv/metadata/services/*" {
          capabilities = ["read"]
        }
      EOT
      openbao-tofu       = <<-EOT
        path "sys/mounts/kv" { capabilities = ["read"] }
        path "sys/mounts/auth/kubernetes" { capabilities = ["read"] }
        path "sys/mounts/auth/recovery-userpass" { capabilities = ["read"] }
        path "sys/mounts/auth/kubernetes/tune" { capabilities = ["read"] }
        path "sys/mounts/auth/recovery-userpass/tune" { capabilities = ["read"] }
        path "sys/auth/kubernetes" { capabilities = ["read"] }
        path "sys/auth/recovery-userpass" { capabilities = ["read"] }
        path "auth/kubernetes/config" { capabilities = ["read"] }
        ${local.openbao_tofu_role_paths}
        ${local.openbao_tofu_policy_paths}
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
      openbao-tofu-apply = <<-EOT
        path "sys/mounts/kv" { capabilities = ["read"] }
        path "sys/mounts/auth/kubernetes" { capabilities = ["read"] }
        path "sys/mounts/auth/recovery-userpass" { capabilities = ["read"] }
        path "sys/mounts/auth/kubernetes/tune" { capabilities = ["read"] }
        path "sys/mounts/auth/recovery-userpass/tune" { capabilities = ["read"] }
        path "sys/auth/kubernetes" { capabilities = ["read"] }
        path "sys/auth/recovery-userpass" { capabilities = ["read"] }
        path "auth/kubernetes/config" { capabilities = ["create", "read", "update"] }
        path "auth/kubernetes/role/*" { capabilities = ["create", "read", "update", "delete"] }
        path "sys/policies/acl/*" { capabilities = ["create", "read", "update", "delete"] }
        path "sys/policies/acl/openbao-root-recovery" { capabilities = ["read"] }
        path "kv/config" {
          capabilities = ["create", "read", "update"]
          allowed_parameters = {
            cas_required         = []
            delete_version_after = []
            max_versions         = []
          }
        }
      EOT
    },
    local.service_reader_policies,
  )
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
