terraform {
  required_version = ">= 1.13.0, < 1.14.0"

  required_providers {
    redfish = {
      source  = "dell/redfish"
      version = "= 1.6.1"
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
