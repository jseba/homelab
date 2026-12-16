terraform {
  required_version = ">= 1.13.0, < 1.14.0"

  required_providers {
    authentik = {
      source  = "goauthentik/authentik"
      version = "= 2026.11.0"
    }
    vault = {
      source  = "opentofu/vault"
      version = "= 5.14.0"
    }
  }

  backend "gcs" {
    bucket = "kosmos-a-tofu-state-194267936710"
    prefix = "authentik"
  }
}
