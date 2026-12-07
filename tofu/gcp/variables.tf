variable "state_kms_key" {
  description = "Full resource name of the independently created state CryptoKey."
  type        = string

  validation {
    condition     = can(regex("^projects/[^/]+/locations/[^/]+/keyRings/[^/]+/cryptoKeys/[^/]+$", var.state_kms_key))
    error_message = "state_kms_key must be a full Google CryptoKey resource name."
  }
}

variable "project_id" {
  type = string
}

variable "kubernetes_issuer" {
  type = string
}

variable "kubernetes_jwks_json" {
  type = string
}

variable "omni_operator_member" {
  description = "Google user principal allowed to access the selected Omni artifacts."
  type        = string

  validation {
    condition     = can(regex("^user:[^[:space:]]+@[^[:space:]]+$", var.omni_operator_member))
    error_message = "omni_operator_member must be a user: email principal."
  }
}

variable "artifact_secrets" {
  description = "Artifact containers whose compressed payloads were assessed at no more than 65,536 bytes."
  type        = set(string)
  default     = []

  validation {
    condition = length(setsubtract(var.artifact_secrets, toset([
      "kosmos-a-omni-template",
      "kosmos-a-cilium-render",
    ]))) == 0
    error_message = "artifact_secrets may contain only the two assessed Omni artifact container names."
  }
}
