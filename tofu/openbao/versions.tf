terraform {
  required_version = ">= 1.13.0, < 1.14.0"

  required_providers {
    vault = {
      source  = "opentofu/vault"
      version = "= 5.14.0"
    }
  }

  backend "gcs" {
    bucket = "kosmos-a-tofu-state-194267936710"
    prefix = "openbao"
  }
}

provider "vault" {
  skip_child_token = true
  skip_tls_verify  = false
}
