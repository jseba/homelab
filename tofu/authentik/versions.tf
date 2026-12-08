terraform {
  required_version = ">= 1.13.0, < 1.14.0"

  required_providers {
    authentik = {
      source  = "goauthentik/authentik"
      version = "= 2026.11.0"
    }
  }

  backend "local" {
    path = "terraform.tfstate"
  }
}
