terraform {
  required_version = ">= 1.10.0"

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

  backend "s3" {
    bucket       = "sebalabs-tofu-state-530259686333"
    key          = "authentik/terraform.tfstate"
    region       = "us-west-2"
    use_lockfile = true
    encrypt      = true
  }
}
