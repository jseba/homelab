resource "kanidm_oauth2_basic" "confidential" {
  for_each = { for key, client in var.oidc_clients : key => client if client.type == "confidential" }

  name                               = each.value.name
  displayname                        = each.value.displayname
  origin                             = each.value.origin
  redirect_uris                      = each.value.redirect_uris
  prefer_short_username              = each.value.prefer_short_username
  allow_insecure_client_disable_pkce = each.value.allow_insecure_client_disable_pkce
  jwt_legacy_crypto_enable           = each.value.jwt_legacy_crypto_enable

  dynamic "scope_map" {
    for_each = each.value.scope_maps
    content {
      group  = kanidm_group.this[scope_map.key].id
      scopes = scope_map.value
    }
  }

  dynamic "sup_scope_map" {
    for_each = each.value.supplemental_scope_maps
    content {
      group  = kanidm_group.this[sup_scope_map.key].id
      scopes = sup_scope_map.value
    }
  }

  dynamic "claim_map" {
    for_each = each.value.claim_maps
    content {
      group  = kanidm_group.this[claim_map.value.group_key].id
      name   = claim_map.value.name
      join   = claim_map.value.join
      values = claim_map.value.values
    }
  }
}

resource "kanidm_oauth2_public" "public" {
  for_each = { for key, client in var.oidc_clients : key => client if client.type == "public" }

  name                               = each.value.name
  displayname                        = each.value.displayname
  origin                             = each.value.origin
  redirect_uris                      = each.value.redirect_uris
  prefer_short_username              = each.value.prefer_short_username
  allow_insecure_client_disable_pkce = each.value.allow_insecure_client_disable_pkce
  jwt_legacy_crypto_enable           = each.value.jwt_legacy_crypto_enable

  dynamic "scope_map" {
    for_each = each.value.scope_maps
    content {
      group  = kanidm_group.this[scope_map.key].id
      scopes = scope_map.value
    }
  }

  dynamic "sup_scope_map" {
    for_each = each.value.supplemental_scope_maps
    content {
      group  = kanidm_group.this[sup_scope_map.key].id
      scopes = sup_scope_map.value
    }
  }

  dynamic "claim_map" {
    for_each = each.value.claim_maps
    content {
      group  = kanidm_group.this[claim_map.value.group_key].id
      name   = claim_map.value.name
      join   = claim_map.value.join
      values = claim_map.value.values
    }
  }
}

