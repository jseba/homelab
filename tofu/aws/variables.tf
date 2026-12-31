variable "aws_account_id" {
  description = "12-digit AWS account ID for SebaLabs workload infrastructure."
  type        = string
  default     = "530259686333"

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account ID."
  }
}

variable "aws_region" {
  description = "Primary AWS region for SebaLabs workload infrastructure."
  type        = string
  default     = "us-west-2"
}

variable "state_kms_key_id" {
  description = "Shared out-of-band AWS KMS key ARN or alias for OpenTofu state encryption."
  type        = string
  default     = "alias/sebalabs-tofu-state"

  validation {
    condition = can(regex(
      "^(arn:aws:kms:[a-z0-9-]+:[0-9]{12}:(key/[0-9a-f-]+|alias/[A-Za-z0-9/_-]+)|alias/[A-Za-z0-9/_-]+)$",
      var.state_kms_key_id
    ))
    error_message = "state_kms_key_id must be a valid AWS KMS key ARN or alias."
  }
}

variable "oidc_hostname" {
  description = "Public HTTPS hostname of the Tier-0 Kubernetes OIDC provider managed by tofu/aws-admin."
  type        = string
  default     = "oidc.apps.jseba.dev"
}
