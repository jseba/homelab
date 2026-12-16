variable "authentik_url" {
  description = "Canonical Authentik origin or the operator's local bootstrap port-forward."
  type        = string
  default     = "https://sso.jseba-auth.dev"

  validation {
    condition = (
      var.authentik_url == "https://sso.jseba-auth.dev" ||
      can(regex("^http://127\\.0\\.0\\.1:[0-9]+$", var.authentik_url))
    )
    error_message = "Use the canonical HTTPS origin or an IPv4 loopback port-forward."
  }
}

variable "authentik_token" {
  description = "API token for the scoped Authentik automation identity."
  type        = string
  sensitive   = true
  ephemeral   = true
}

provider "authentik" {
  url      = var.authentik_url
  token    = var.authentik_token
  insecure = false
}

provider "vault" {
  skip_child_token = true
  skip_tls_verify  = false
}
