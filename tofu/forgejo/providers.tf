variable "forgejo_host" {
  description = "Canonical Forgejo HTTPS origin or local loopback port-forward."
  type        = string
  default     = "https://git.apps.jseba.dev"

  validation {
    condition = (
      var.forgejo_host == "https://git.apps.jseba.dev" ||
      can(regex("^http://127\\.0\\.0\\.1:[0-9]+$", var.forgejo_host))
    )
    error_message = "Use the canonical HTTPS origin or an IPv4 loopback port-forward."
  }
}

variable "forgejo_api_token" {
  description = "Scoped API token for the forgejo-tofu automation identity."
  type        = string
  sensitive   = true
  ephemeral   = true
}

provider "forgejo" {
  host      = var.forgejo_host
  api_token = var.forgejo_api_token
}

provider "vault" {
  skip_child_token = true
  skip_tls_verify  = false
}
