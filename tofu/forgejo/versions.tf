terraform {
  required_version = ">= 1.10.0"

  required_providers {
    forgejo = {
      source  = "svalabs/forgejo"
      version = "= 1.7.1"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    vault = {
      source  = "opentofu/vault"
      version = "= 5.14.0"
    }
  }

  backend "s3" {
    bucket       = "sebalabs-tofu-state-530259686333"
    key          = "forgejo/terraform.tfstate"
    region       = "us-west-2"
    use_lockfile = true
    encrypt      = true
  }
}
