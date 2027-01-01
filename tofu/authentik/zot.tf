data "authentik_flow" "zot_authorization" {
  slug = "default-provider-authorization-explicit-consent"
}

data "authentik_flow" "zot_invalidation" {
  slug = "default-provider-invalidation-flow"
}

# Authentik's built-in scope-profile mapping emits standard profile fields plus
# the `groups` claim used by Project Zot for admin/read role mapping (ADR 0004).
data "authentik_property_mapping_provider_scope" "zot" {
  for_each = toset(["openid", "profile", "email"])
  managed  = "goauthentik.io/providers/oauth2/scope-${each.key}"
}

data "authentik_certificate_key_pair" "zot" {
  name              = "authentik Self-signed Certificate"
  fetch_certificate = false
  fetch_key         = false
}

resource "authentik_provider_oauth2" "zot" {
  name                       = "Project Zot"
  client_id                  = "kosmos-zot"
  client_type                = "confidential"
  authorization_flow         = data.authentik_flow.zot_authorization.id
  invalidation_flow          = data.authentik_flow.zot_invalidation.id
  signing_key                = data.authentik_certificate_key_pair.zot.id
  issuer_mode                = "per_provider"
  grant_types                = ["authorization_code"]
  include_claims_in_id_token = true

  allowed_redirect_uris = [{
    matching_mode     = "strict"
    redirect_uri_type = "authorization"
    url               = "https://registry.apps.jseba.dev/zot/auth/callback/openid"
  }]

  property_mappings = [
    for mapping in data.authentik_property_mapping_provider_scope.zot : mapping.id
  ]
}

resource "authentik_application" "zot" {
  name               = "Project Zot"
  slug               = "zot"
  meta_launch_url    = "https://registry.apps.jseba.dev/"
  policy_engine_mode = "all"
  protocol_provider  = authentik_provider_oauth2.zot.id
}

resource "vault_kv_secret_v2" "zot_oidc" {
  mount               = "oidc"
  name                = "zot"
  delete_all_versions = false

  data_json = jsonencode({
    client_secret = authentik_provider_oauth2.zot.client_secret
  })
}

output "zot_oidc_client_secret" {
  description = "Generated Authentik OIDC client secret for Project Zot."
  value       = authentik_provider_oauth2.zot.client_secret
  sensitive   = true
}
