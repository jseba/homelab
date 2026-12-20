data "authentik_flow" "kubernetes_authorization" {
  slug = "default-provider-authorization-explicit-consent"
}

data "authentik_flow" "kubernetes_invalidation" {
  slug = "default-provider-invalidation-flow"
}

data "authentik_property_mapping_provider_scope" "kubernetes" {
  for_each = toset(["openid", "profile", "email"])
  managed  = "goauthentik.io/providers/oauth2/scope-${each.key}"
}

data "authentik_certificate_key_pair" "kubernetes" {
  name              = "authentik Self-signed Certificate"
  fetch_certificate = false
  fetch_key         = false
}

resource "authentik_provider_oauth2" "kubernetes" {
  name                       = "Kubernetes"
  client_id                  = "k8s-oidc-kubectl"
  client_type                = "public"
  authorization_flow         = data.authentik_flow.kubernetes_authorization.id
  invalidation_flow          = data.authentik_flow.kubernetes_invalidation.id
  signing_key                = data.authentik_certificate_key_pair.kubernetes.id
  issuer_mode                = "per_provider"
  grant_types                = ["authorization_code"]
  include_claims_in_id_token = true

  allowed_redirect_uris = [
    {
      matching_mode     = "strict"
      redirect_uri_type = "authorization"
      url               = "http://localhost:8000"
    },
    {
      matching_mode     = "strict"
      redirect_uri_type = "authorization"
      url               = "http://localhost:18000"
    },
  ]

  property_mappings = [
    for mapping in data.authentik_property_mapping_provider_scope.kubernetes : mapping.id
  ]
}

resource "authentik_application" "kubernetes" {
  name               = "Kubernetes"
  slug               = "kubernetes"
  meta_hide          = true
  policy_engine_mode = "all"
  protocol_provider  = authentik_provider_oauth2.kubernetes.id
}
