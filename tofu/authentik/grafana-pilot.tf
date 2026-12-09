data "authentik_flow" "grafana_authorization" {
  slug = "default-provider-authorization-explicit-consent"
}

data "authentik_flow" "grafana_invalidation" {
  slug = "default-provider-invalidation-flow"
}

data "authentik_property_mapping_provider_scope" "grafana" {
  for_each = toset(["openid", "profile", "email"])
  managed  = "goauthentik.io/providers/oauth2/scope-${each.key}"
}

data "authentik_certificate_key_pair" "grafana" {
  name              = "authentik Self-signed Certificate"
  fetch_certificate = false
  fetch_key         = false
}

resource "authentik_group" "grafana_pilot" {
  name         = "Grafana Pilot"
  is_superuser = false
}

resource "authentik_user" "grafana_pilot" {
  username  = "grafana_pilot"
  name      = "Grafana Pilot"
  email     = "grafana-pilot@example.invalid"
  type      = "internal"
  is_active = true
  groups    = [authentik_group.grafana_pilot.id]
}

resource "authentik_provider_oauth2" "grafana_pilot" {
  name                       = "Grafana Pilot"
  client_id                  = "kosmos-grafana-pilot"
  client_type                = "confidential"
  authorization_flow         = data.authentik_flow.grafana_authorization.id
  invalidation_flow          = data.authentik_flow.grafana_invalidation.id
  signing_key                = data.authentik_certificate_key_pair.grafana.id
  issuer_mode                = "per_provider"
  grant_types                = ["authorization_code"]
  include_claims_in_id_token = true

  allowed_redirect_uris = [{
    matching_mode     = "strict"
    redirect_uri_type = "authorization"
    url               = "https://grafana.apps.jseba.dev/login/generic_oauth"
  }]

  property_mappings = [
    for mapping in data.authentik_property_mapping_provider_scope.grafana : mapping.id
  ]
}

resource "authentik_application" "grafana_pilot" {
  name               = "Grafana Pilot"
  slug               = "grafana-pilot"
  meta_hide          = true
  policy_engine_mode = "all"
  protocol_provider  = authentik_provider_oauth2.grafana_pilot.id
}

output "grafana_pilot_client_secret" {
  description = "Generated client secret for the Grafana pilot Kubernetes Secret."
  value       = authentik_provider_oauth2.grafana_pilot.client_secret
  sensitive   = true
}
