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

variable "authentik_custodian_member" {
  description = "Google user or group principal responsible for publishing the Authentik key and recovering backups independently of the cluster."
  type        = string

  validation {
    condition     = can(regex("^(user|group):[^[:space:]@]+@[^[:space:]@]+$", var.authentik_custodian_member))
    error_message = "authentik_custodian_member must be a user: or group: email principal."
  }
}

variable "nautobot_custodian_member" {
  description = "Google user or group principal responsible for publishing the Nautobot secret key and recovering backups independently of the cluster."
  type        = string

  validation {
    condition     = can(regex("^(user|group):[^[:space:]@]+@[^[:space:]@]+$", var.nautobot_custodian_member))
    error_message = "nautobot_custodian_member must be a user: or group: email principal."
  }
}

variable "argocd_repo_github_app_json" {
  description = "Ephemeral JSON payload for kosmos-a-argocd-repo-github-app, decrypted in memory by tofu/gcp/tofu.sh from argocd-repo-github-app.sops.json."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "seaweedfs_custodian_member" {
  description = "Optional Google user or group principal for read-only SeaweedFS backup recovery; defaults to omni_operator_member."
  type        = string
  default     = null

  validation {
    condition     = var.seaweedfs_custodian_member == null || can(regex("^(user|group):[^[:space:]@]+@[^[:space:]@]+$", var.seaweedfs_custodian_member))
    error_message = "seaweedfs_custodian_member must be null or a user:/group: email principal."
  }
}
