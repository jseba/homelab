terraform {
  required_version = ">= 1.13.0, < 1.14.0"

  required_providers {
    kanidm = {
      source  = "SeanLatimer/kanidm"
      version = "= 0.1.10"
    }
    sops = {
      source  = "carlpett/sops"
      version = "= 1.4.1"
    }
  }

  backend "local" {
    path = "terraform.tfstate"
  }
}
