# Declaratively generated, write-only Project Zot runtime secrets (ADR 0004 / LAB-156).
#
# All credential material is generated via ephemeral random resources and written
# using `data_json_wo` with `disable_read = true`, so plaintext secrets never enter
# OpenTofu state or `.tfplan` artifacts and `tofu/openbao` retains zero read access
# to secret payloads under `kv/data/*`.
#
# Rotation: increment the corresponding `*_version` local (1 -> 2 -> ...) and apply.
# `options.cas` is derived as `<version> - 1` so writes satisfy `kv/`'s
# `cas_required = true` while failing closed if a path is modified out-of-band.
# Note: `opentofu/vault` v5.14.0 maps the top-level `cas` argument to a top-level
# JSON field ignored by KV v2 instead of nesting it under `options`
# (hashicorp/terraform-provider-vault#1727), so pass `cas` via `options`.

locals {
  zot_s3_secret_version   = 1
  zot_pull_secret_version = 1
}

ephemeral "random_bytes" "zot_s3_access_key" {
  length = 16
}

ephemeral "random_bytes" "zot_s3_secret_key" {
  length = 32
}

ephemeral "random_password" "zot_pull_token" {
  length  = 48
  special = false
}

resource "vault_kv_secret_v2" "zot_s3" {
  mount               = vault_mount.kv.path
  name                = "services/zot/s3"
  disable_read        = true
  delete_all_versions = false
  options = {
    cas = tostring(local.zot_s3_secret_version - 1)
  }
  data_json_wo_version = local.zot_s3_secret_version
  data_json_wo = jsonencode({
    access_key = ephemeral.random_bytes.zot_s3_access_key.hex
    secret_key = ephemeral.random_bytes.zot_s3_secret_key.hex
  })

  depends_on = [
    vault_kv_secret_backend_v2.config,
    vault_policy.identity,
  ]

  lifecycle {
    prevent_destroy = true
  }
}

resource "vault_kv_secret_v2" "zot_pull" {
  mount               = vault_mount.kv.path
  name                = "services/zot/pull"
  disable_read        = true
  delete_all_versions = false
  options = {
    cas = tostring(local.zot_pull_secret_version - 1)
  }
  data_json_wo_version = local.zot_pull_secret_version
  data_json_wo = jsonencode({
    username = "zot-pull"
    token    = ephemeral.random_password.zot_pull_token.result
    htpasswd = "zot-pull:${bcrypt(ephemeral.random_password.zot_pull_token.result, 12)}"
  })

  depends_on = [
    vault_kv_secret_backend_v2.config,
    vault_policy.identity,
  ]

  lifecycle {
    prevent_destroy = true
  }
}
