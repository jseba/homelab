terraform {
  required_version = ">= 1.13.0, < 1.14.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "= 8.12.0"
    }
  }

  backend "gcs" {
    bucket = "kosmos-a-tofu-state-194267936710"
    prefix = "gcp"
  }
}
