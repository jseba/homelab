variable "aws_account_id" {
  description = "12-digit AWS account ID for the sebalabs foundation."
  type        = string
  default     = "530259686333"

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account ID."
  }
}

variable "aws_region" {
  description = "Primary AWS region for sebalabs infrastructure."
  type        = string
  default     = "us-west-2"
}

variable "state_kms_key_id" {
  description = "Out-of-band AWS KMS key ARN or alias used for OpenTofu client-side state encryption."
  type        = string

  validation {
    condition = can(regex(
      "^(arn:aws:kms:[a-z0-9-]+:[0-9]{12}:(key/[0-9a-f-]+|alias/[A-Za-z0-9/_-]+)|alias/[A-Za-z0-9/_-]+)$",
      var.state_kms_key_id
    ))
    error_message = "state_kms_key_id must be a valid AWS KMS key ARN or alias."
  }
}

variable "dns_zone_name" {
  description = "Delegated Route 53 public hosted zone for Kubernetes workload endpoints."
  type        = string
  default     = "apps.jseba.dev"
}

variable "oidc_hostname" {
  description = "Public HTTPS hostname serving the Kubernetes OIDC discovery document and JWKS via CloudFront + OAC."
  type        = string
  default     = "oidc.apps.jseba.dev"
}

variable "kubernetes_jwks_json" {
  description = "Live Kubernetes public JWKS JSON (/openid/v1/jwks) published to the OIDC discovery bucket."
  type        = string

  validation {
    condition     = can(jsondecode(var.kubernetes_jwks_json).keys) && length(jsondecode(var.kubernetes_jwks_json).keys) > 0
    error_message = "kubernetes_jwks_json must be a valid JWKS JSON document containing at least one public key."
  }
}

variable "github_repository" {
  description = "GitHub repository (owner/name) permitted to publish GitOps OCI manifests via OIDC."
  type        = string
  default     = "jseba/homelab"

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "github_repository must be formatted as owner/repo."
  }
}

variable "github_oidc_subject" {
  description = "Exact immutable GitHub Actions OIDC sub claim permitted to assume the GitOps publisher role."
  type        = string
  default     = "repo:jseba@8493711/homelab@1484206901:ref:refs/heads/main"

  validation {
    condition     = can(regex("^repo:[^:]+:ref:refs/heads/main$", var.github_oidc_subject))
    error_message = "github_oidc_subject must be pinned to refs/heads/main."
  }
}

variable "alert_email" {
  description = "Email address subscribed to SNS security alerts (Root and breakglass-admin sign-ins)."
  type        = string
  default     = "josh@jseba.dev"

  validation {
    condition     = can(regex("^[^[:space:]@]+@[^[:space:]@]+\\.[^[:space:]@]+$", var.alert_email))
    error_message = "alert_email must be a valid email address."
  }
}

variable "argocd_repo_github_app_json" {
  description = "Ephemeral JSON payload for sebalabs/k8s/argocd-repo-github-app, decrypted in memory by tofu/aws-admin/tofu.sh."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "acme_account_staging_json" {
  description = "Ephemeral JSON payload for sebalabs/k8s/acme-account-staging, decrypted in memory by tofu/aws-admin/tofu.sh."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "acme_account_prod_json" {
  description = "Ephemeral JSON payload for sebalabs/k8s/acme-account-prod, decrypted in memory by tofu/aws-admin/tofu.sh."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "linstor_controller_internal_tls_json" {
  description = "Ephemeral JSON payload for sebalabs/k8s/linstor-controller-internal-tls, decrypted in memory by tofu/aws-admin/tofu.sh."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "linstor_satellite_internal_tls_json" {
  description = "Ephemeral JSON payload for sebalabs/k8s/linstor-satellite-internal-tls, decrypted in memory by tofu/aws-admin/tofu.sh."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "authentik_signing_key" {
  description = "Ephemeral raw AUTHENTIK_SECRET_KEY payload for sebalabs/k8s/authentik-signing-key, decrypted in memory by tofu/aws-admin/tofu.sh."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "nautobot_secret_key" {
  description = "Ephemeral raw NAUTOBOT_SECRET_KEY payload for sebalabs/k8s/nautobot-secret-key, decrypted in memory by tofu/aws-admin/tofu.sh."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}
