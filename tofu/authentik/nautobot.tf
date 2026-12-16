data "authentik_flow" "nautobot_authorization" {
  slug = "default-provider-authorization-explicit-consent"
}

data "authentik_flow" "nautobot_invalidation" {
  slug = "default-provider-invalidation-flow"
}

data "authentik_property_mapping_provider_scope" "nautobot" {
  for_each = toset(["openid", "profile", "email"])
  managed  = "goauthentik.io/providers/oauth2/scope-${each.key}"
}

data "authentik_certificate_key_pair" "nautobot" {
  name              = "authentik Self-signed Certificate"
  fetch_certificate = false
  fetch_key         = false
}

resource "authentik_provider_oauth2" "nautobot" {
  name                       = "Nautobot"
  client_id                  = "kosmos-nautobot"
  client_type                = "confidential"
  authorization_flow         = data.authentik_flow.nautobot_authorization.id
  invalidation_flow          = data.authentik_flow.nautobot_invalidation.id
  signing_key                = data.authentik_certificate_key_pair.nautobot.id
  issuer_mode                = "per_provider"
  grant_types                = ["authorization_code"]
  include_claims_in_id_token = true

  allowed_redirect_uris = [{
    matching_mode     = "strict"
    redirect_uri_type = "authorization"
    url               = "https://nautobot.apps.jseba.dev/complete/oidc/"
  }]

  property_mappings = [
    for mapping in data.authentik_property_mapping_provider_scope.nautobot : mapping.id
  ]
}

resource "authentik_application" "nautobot" {
  name               = "Nautobot"
  slug               = "nautobot"
  meta_launch_url    = "https://nautobot.apps.jseba.dev/"
  policy_engine_mode = "all"
  protocol_provider  = authentik_provider_oauth2.nautobot.id
}

resource "vault_kv_secret_v2" "nautobot_oidc" {
  mount               = "oidc"
  name                = "nautobot"
  delete_all_versions = false

  data_json = jsonencode({
    client_secret = authentik_provider_oauth2.nautobot.client_secret
  })
}

output "nautobot_oidc_client_secret" {
  description = "Generated Authentik OIDC client secret for kosmos-a-nautobot-oidc."
  value       = authentik_provider_oauth2.nautobot.client_secret
  sensitive   = true
}
