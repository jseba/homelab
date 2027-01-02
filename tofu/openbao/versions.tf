terraform {
  required_version = ">= 1.11.0"

  required_providers {
    random = {
      source  = "hashicorp/random"
      version = "= 3.9.1"
    }
    vault = {
      source  = "opentofu/vault"
      version = "= 5.14.0"
    }
  }

  backend "s3" {
    bucket       = "sebalabs-tofu-state-530259686333"
    key          = "openbao/terraform.tfstate"
    region       = "us-west-2"
    use_lockfile = true
    encrypt      = true
  }
}

provider "vault" {
  skip_child_token = true
  skip_tls_verify  = false
}
