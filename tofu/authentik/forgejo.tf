data "authentik_flow" "forgejo_authorization" {
  slug = "default-provider-authorization-explicit-consent"
}

data "authentik_flow" "forgejo_invalidation" {
  slug = "default-provider-invalidation-flow"
}

# Authentik's built-in scope-profile mapping emits standard profile fields plus
# the `groups` claim used by Forgejo for admin/team role mapping.
data "authentik_property_mapping_provider_scope" "forgejo" {
  for_each = toset(["openid", "profile", "email"])
  managed  = "goauthentik.io/providers/oauth2/scope-${each.key}"
}

data "authentik_certificate_key_pair" "forgejo" {
  name              = "authentik Self-signed Certificate"
  fetch_certificate = false
  fetch_key         = false
}

resource "authentik_provider_oauth2" "forgejo" {
  name                       = "Forgejo"
  client_id                  = "kosmos-forgejo"
  client_type                = "confidential"
  authorization_flow         = data.authentik_flow.forgejo_authorization.id
  invalidation_flow          = data.authentik_flow.forgejo_invalidation.id
  signing_key                = data.authentik_certificate_key_pair.forgejo.id
  issuer_mode                = "per_provider"
  grant_types                = ["authorization_code"]
  include_claims_in_id_token = true

  allowed_redirect_uris = [{
    matching_mode     = "strict"
    redirect_uri_type = "authorization"
    url               = "https://git.apps.jseba.dev/user/oauth2/authentik/callback"
  }]

  property_mappings = [
    for mapping in data.authentik_property_mapping_provider_scope.forgejo : mapping.id
  ]
}

resource "authentik_application" "forgejo" {
  name               = "Forgejo"
  slug               = "forgejo"
  meta_launch_url    = "https://git.apps.jseba.dev/"
  policy_engine_mode = "all"
  protocol_provider  = authentik_provider_oauth2.forgejo.id
}

resource "vault_kv_secret_v2" "forgejo_oidc" {
  mount               = "oidc"
  name                = "forgejo"
  delete_all_versions = false

  data_json = jsonencode({
    client_secret = authentik_provider_oauth2.forgejo.client_secret
  })
}

output "forgejo_oidc_client_secret" {
  description = "Generated Authentik OIDC client secret for Forgejo."
  value       = authentik_provider_oauth2.forgejo.client_secret
  sensitive   = true
}
