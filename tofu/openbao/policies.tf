locals {
  # Per-service credential readers.
  # Map key is the OpenBao Kubernetes auth role and ACL policy name.
  # Operator automation readers use <service>-tofu in openbao-admin; workload
  # ESO readers bind a namespace-scoped ServiceAccount to the exact secret path.
  service_readers = {
    authentik-tofu = {
      namespace       = "openbao-admin"
      service_account = "authentik-tofu"
      mount           = "kv"
      kv_path         = "services/authentik/*"
    }
    forgejo-tofu = {
      namespace       = "openbao-admin"
      service_account = "forgejo-tofu"
      mount           = "kv"
      kv_path         = "services/forgejo/tofu"
    }
    eso-openbao-authentik = {
      namespace       = "authentik"
      service_account = "eso-openbao"
      mount           = "kv"
      kv_path         = "services/authentik/tofu"
    }
    eso-openbao-seaweedfs = {
      namespace       = "seaweedfs"
      service_account = "eso-openbao"
      mount           = "kv"
      kv_path         = "services/seaweedfs/s3"
    }
    eso-openbao-monitoring = {
      namespace       = "monitoring"
      service_account = "eso-openbao"
      mount           = "oidc"
      kv_path         = "grafana"
    }
    eso-openbao-nautobot = {
      namespace       = "nautobot"
      service_account = "eso-openbao"
      mount           = "oidc"
      kv_path         = "nautobot"
    }
    eso-openbao-cluster-autoscaler = {
      namespace       = "cluster-autoscaler"
      service_account = "eso-openbao"
      mount           = "kv"
      kv_path         = "services/cluster-autoscaler/idrac"
    }
    eso-openbao-forgejo = {
      namespace       = "forgejo"
      service_account = "eso-openbao"
      mount           = "kv"
      kv_path         = "services/forgejo/*"
    }
    eso-openbao-woodpecker = {
      namespace       = "woodpecker"
      service_account = "eso-openbao"
      mount           = "kv"
      kv_path         = "services/woodpecker/*"
    }
    eso-openbao-atlantis = {
      namespace       = "atlantis"
      service_account = "eso-openbao"
      mount           = "kv"
      kv_path         = "services/atlantis/*"
    }
    eso-openbao-zot = {
      namespace       = "zot"
      service_account = "eso-openbao"
      mount           = "kv"
      kv_path         = "services/zot/*"
    }
    atlantis-authentik = {
      namespace       = "atlantis"
      service_account = "atlantis-authentik"
      mount           = "kv"
      kv_path         = "services/authentik/tofu"
    }
    atlantis-forgejo = {
      namespace       = "atlantis"
      service_account = "atlantis-forgejo"
      mount           = "kv"
      kv_path         = "services/forgejo/tofu"
    }
  }

  kubernetes_identities = merge(
    {
      eso-openbao = {
        namespace       = "cluster-secrets"
        service_account = "eso-openbao"
      }
      openbao-publisher = {
        namespace       = "openbao-admin"
        service_account = "openbao-publisher"
      }
      openbao-tofu = {
        namespace       = "openbao-admin"
        service_account = "openbao-tofu"
      }
      openbao-tofu-apply = {
        namespace       = "openbao-admin"
        service_account = "openbao-tofu-apply"
      }
      atlantis-openbao-plan = {
        namespace       = "atlantis"
        service_account = "atlantis-openbao"
      }
      atlantis-openbao-apply = {
        namespace       = "atlantis"
        service_account = "atlantis-openbao"
      }
      woodpecker-openbao-bridge = {
        namespace       = "woodpecker"
        service_account = "woodpecker-openbao-bridge"
      }
    },
    {
      for role_name, cfg in local.service_readers : role_name => {
        namespace       = cfg.namespace
        service_account = cfg.service_account
      }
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
    for role_name, cfg in local.service_readers : role_name => <<-EOT
      path "${cfg.mount}/data/${cfg.kv_path}" {
        capabilities = ["read"]
      }
    EOT
  }

  authentik_oidc_publisher_policy = <<-EOT
    path "oidc/data/*" {
      capabilities = ["create", "read", "update", "delete"]
    }
    path "oidc/metadata/*" {
      capabilities = ["read"]
    }
  EOT

  # Scoped strictly to _placeholder sentinels under ci/ so tofu/forgejo can
  # automatically scaffold org and repo KV paths without ever reading or
  # overwriting real CI secrets.
  forgejo_tofu_ci_scaffolding_policy = <<-EOT
    path "ci/data/shared/+/_placeholder" {
      capabilities = ["create", "read", "update", "delete"]
    }
    path "ci/metadata/shared/+/_placeholder" {
      capabilities = ["create", "read", "update", "delete"]
    }
    path "ci/data/orgs/+/+/_placeholder" {
      capabilities = ["create", "read", "update", "delete"]
    }
    path "ci/metadata/orgs/+/+/_placeholder" {
      capabilities = ["create", "read", "update", "delete"]
    }
    path "ci/data/repos/+/+/+/_placeholder" {
      capabilities = ["create", "read", "update", "delete"]
    }
    path "ci/metadata/repos/+/+/+/_placeholder" {
      capabilities = ["create", "read", "update", "delete"]
    }
  EOT

  openbao_tofu_role_paths = join("\n", [
    for role_name in sort(keys(local.kubernetes_identities)) :
    "path \"auth/kubernetes/role/${role_name}\" { capabilities = [\"read\"] }"
  ])

  openbao_tofu_policy_paths = join("\n", [
    for policy_name in sort(concat(keys(local.kubernetes_identities), ["openbao-root-recovery"])) :
    "path \"sys/policies/acl/${policy_name}\" { capabilities = [\"read\"] }"
  ])

  openbao_tofu_plan_base_policy = <<-EOT
    path "sys/mounts/kv" { capabilities = ["read"] }
    path "sys/mounts/oidc" { capabilities = ["read"] }
    path "sys/mounts/oidc/tune" { capabilities = ["read"] }
    path "sys/mounts/ci" { capabilities = ["read"] }
    path "sys/mounts/ci/tune" { capabilities = ["read"] }
    path "sys/mounts/auth/kubernetes" { capabilities = ["read"] }
    path "sys/mounts/auth/recovery-userpass" { capabilities = ["read"] }
    path "sys/mounts/auth/kubernetes/tune" { capabilities = ["read"] }
    path "sys/mounts/auth/recovery-userpass/tune" { capabilities = ["read"] }
    path "sys/auth/kubernetes" { capabilities = ["read"] }
    path "sys/auth/recovery-userpass" { capabilities = ["read"] }
    path "auth/kubernetes/config" { capabilities = ["read"] }
    ${local.openbao_tofu_role_paths}
    ${local.openbao_tofu_policy_paths}
    path "kv/config" {
      capabilities = ["create", "read", "update"]
      allowed_parameters = {
        cas_required         = []
        delete_version_after = []
        max_versions         = []
      }
    }
    path "kv/metadata/services/zot/*" { capabilities = ["read"] }
    path "oidc/config" {
      capabilities = ["read"]
    }
    path "ci/config" {
      capabilities = ["read"]
    }
  EOT

  openbao_tofu_apply_policy = <<-EOT
    path "sys/mounts/kv" { capabilities = ["read"] }
    path "sys/mounts/oidc" { capabilities = ["create", "read", "update"] }
    path "sys/mounts/oidc/tune" { capabilities = ["read", "update"] }
    path "sys/mounts/ci" { capabilities = ["create", "read", "update"] }
    path "sys/mounts/ci/tune" { capabilities = ["read", "update"] }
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
    path "kv/data/services/zot/*" { capabilities = ["create", "update"] }
    path "kv/metadata/services/zot/*" { capabilities = ["create", "read", "update"] }
    path "oidc/config" {
      capabilities = ["create", "read", "update"]
      allowed_parameters = {
        cas_required         = []
        delete_version_after = []
        max_versions         = []
      }
    }
    path "ci/config" {
      capabilities = ["create", "read", "update"]
      allowed_parameters = {
        cas_required         = []
        delete_version_after = []
        max_versions         = []
      }
    }
  EOT

  identity_policies = merge(
    {
      eso-openbao               = <<-EOT
        path "kv/data/kubernetes/cluster-secrets/*" {
          capabilities = ["read"]
        }
      EOT
      openbao-publisher         = <<-EOT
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
        path "ci/data/*" {
          capabilities = ["create", "update"]
        }
        path "ci/metadata/*" {
          capabilities = ["create", "read", "update", "list"]
        }
      EOT
      woodpecker-openbao-bridge = <<-EOT
        # Single read-only CI bridge policy strictly isolated to the ci/ mount
        # (shared + sebalabs org/repos only; zero access to kv/ or oidc/).
        path "ci/data/shared/*" {
          capabilities = ["read"]
        }
        path "ci/metadata/shared" {
          capabilities = ["list"]
        }
        path "ci/metadata/shared/*" {
          capabilities = ["list", "read"]
        }
        path "ci/data/orgs/sebalabs/*" {
          capabilities = ["read"]
        }
        path "ci/metadata/orgs/sebalabs" {
          capabilities = ["list"]
        }
        path "ci/metadata/orgs/sebalabs/*" {
          capabilities = ["list", "read"]
        }
        path "ci/data/repos/sebalabs/*" {
          capabilities = ["read"]
        }
        path "ci/metadata/repos/sebalabs" {
          capabilities = ["list"]
        }
        path "ci/metadata/repos/sebalabs/*" {
          capabilities = ["list", "read"]
        }
      EOT
      openbao-tofu              = <<-EOT
        ${local.openbao_tofu_plan_base_policy}
        path "sys/storage/raft/configuration" { capabilities = ["read"] }
        path "sys/storage/raft/snapshot" { capabilities = ["read"] }
      EOT
      openbao-tofu-apply        = local.openbao_tofu_apply_policy
      atlantis-openbao-plan     = local.openbao_tofu_plan_base_policy
      atlantis-openbao-apply    = local.openbao_tofu_apply_policy
    },
    local.service_reader_policies,
    {
      authentik-tofu        = "${local.service_reader_policies["authentik-tofu"]}\n${local.authentik_oidc_publisher_policy}"
      atlantis-authentik    = "${local.service_reader_policies["atlantis-authentik"]}\n${local.authentik_oidc_publisher_policy}"
      forgejo-tofu          = "${local.service_reader_policies["forgejo-tofu"]}\n${local.forgejo_tofu_ci_scaffolding_policy}"
      atlantis-forgejo      = "${local.service_reader_policies["atlantis-forgejo"]}\n${local.forgejo_tofu_ci_scaffolding_policy}"
      eso-openbao-seaweedfs = <<-EOT
        ${local.service_reader_policies["eso-openbao-seaweedfs"]}
        path "kv/data/services/zot/s3" {
          capabilities = ["read"]
        }
      EOT
      eso-openbao-forgejo   = <<-EOT
        ${local.service_reader_policies["eso-openbao-forgejo"]}
        path "oidc/data/forgejo" {
          capabilities = ["read"]
        }
      EOT
      eso-openbao-zot       = <<-EOT
        ${local.service_reader_policies["eso-openbao-zot"]}
        path "oidc/data/zot" {
          capabilities = ["read"]
        }
      EOT
    },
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
