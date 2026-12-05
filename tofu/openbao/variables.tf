variable "state_kms_key" {
  description = "Full resource name of the independently created state CryptoKey."
  type        = string

  validation {
    condition     = can(regex("^projects/[^/]+/locations/[^/]+/keyRings/[^/]+/cryptoKeys/[^/]+$", var.state_kms_key))
    error_message = "state_kms_key must be a full Google CryptoKey resource name."
  }
}
