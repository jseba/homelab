variable "aws_region" {
  description = "AWS region hosting the shared OpenTofu state bucket and KMS key."
  type        = string
  default     = "us-west-2"
}

variable "state_kms_key_id" {
  description = "Shared out-of-band AWS KMS key ARN or alias for OpenTofu state encryption."
  type        = string
  default     = "alias/sebalabs-tofu-state"

  validation {
    condition     = can(regex("^(arn:aws:kms:[a-z0-9-]+:[0-9]{12}:(key|alias)/.+|alias/.+)$", var.state_kms_key_id))
    error_message = "state_kms_key_id must be a valid AWS KMS key ARN or alias."
  }
}
