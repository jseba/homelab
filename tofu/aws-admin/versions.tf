terraform {
  required_version = ">= 1.10.0"

  backend "s3" {
    bucket       = "sebalabs-tofu-state-530259686333"
    key          = "aws-admin/terraform.tfstate"
    region       = "us-west-2"
    use_lockfile = true
    encrypt      = true
  }

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Project   = "sebalabs"
      ManagedBy = "opentofu"
      Root      = "tofu/aws-admin"
    }
  }
}

# CloudFront ACM certificates and global IAM/ConsoleLogin EventBridge events
# must reside in us-east-1.
provider "aws" {
  alias               = "us_east_1"
  region              = "us-east-1"
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      Project   = "sebalabs"
      ManagedBy = "opentofu"
      Root      = "tofu/aws-admin"
    }
  }
}
