locals {
  secrets_catalog = {
    linstor_controller_internal_tls = {
      name        = "sebalabs/k8s/linstor-controller-internal-tls"
      description = "Piraeus LINSTOR controller internal mTLS bundle"
      file        = "${path.module}/linstor-controller-internal-tls.sops.json"
    }
    linstor_satellite_internal_tls = {
      name        = "sebalabs/k8s/linstor-satellite-internal-tls"
      description = "Piraeus LINSTOR satellite internal mTLS bundle"
      file        = "${path.module}/linstor-satellite-internal-tls.sops.json"
    }
    acme_account_staging = {
      name        = "sebalabs/k8s/acme-account-staging"
      description = "Let's Encrypt staging ACME account key for workload-gateway"
      file        = "${path.module}/acme-account-staging.sops.json"
    }
    acme_account_prod = {
      name        = "sebalabs/k8s/acme-account-prod"
      description = "Let's Encrypt production ACME account key for workload-gateway"
      file        = "${path.module}/acme-account-prod.sops.json"
    }
    argocd_repo_github_app = {
      name        = "sebalabs/k8s/argocd-repo-github-app"
      description = "Argo CD GitHub App credentials"
      file        = "${path.module}/argocd-repo-github-app.sops.json"
    }
    authentik_signing_key = {
      name        = "sebalabs/k8s/authentik-signing-key"
      description = "Authentik AUTHENTIK_SECRET_KEY signing secret"
      file        = "${path.module}/authentik-signing-key.sops.json"
    }
    nautobot_secret_key = {
      name        = "sebalabs/k8s/nautobot-secret-key"
      description = "Nautobot NAUTOBOT_SECRET_KEY signing secret"
      file        = "${path.module}/nautobot-secret-key.sops.json"
    }
    nautobot_oidc = {
      name        = "sebalabs/k8s/nautobot-oidc"
      description = "Nautobot OIDC client credentials (managed out-of-band)"
      file        = ""
    }
  }

  managed_secret_files = {
    for k, cfg in local.secrets_catalog : k => cfg
    if cfg.file != "" && fileexists(cfg.file)
  }

  eso_roles = {
    openbao = {
      role_name = "sebalabs-k8s-eso-openbao"
      subject   = local.k8s_subjects.openbao_eso
      secrets = [
        "acme_account_staging",
        "acme_account_prod",
      ]
    }
    piraeus = {
      role_name = "sebalabs-k8s-eso-piraeus"
      subject   = local.k8s_subjects.piraeus_eso
      secrets = [
        "linstor_controller_internal_tls",
        "linstor_satellite_internal_tls",
      ]
    }
    workload_gateway = {
      role_name = "sebalabs-k8s-eso-workload-gateway"
      subject   = local.k8s_subjects.workload_gateway_eso
      secrets = [
        "acme_account_staging",
        "acme_account_prod",
      ]
    }
    argocd = {
      role_name = "sebalabs-k8s-eso-argocd"
      subject   = local.k8s_subjects.argocd_eso
      secrets   = ["argocd_repo_github_app"]
    }
    authentik = {
      role_name = "sebalabs-k8s-eso-authentik"
      subject   = local.k8s_subjects.authentik_eso
      secrets   = ["authentik_signing_key"]
    }
    nautobot = {
      role_name = "sebalabs-k8s-eso-nautobot"
      subject   = local.k8s_subjects.nautobot_eso
      secrets = [
        "nautobot_secret_key",
        "nautobot_oidc",
      ]
    }
    cluster_autoscaler = {
      role_name = "sebalabs-k8s-eso-cluster-autoscaler"
      subject   = local.k8s_subjects.cluster_autoscaler_eso
      secrets   = []
    }
  }
}

resource "aws_secretsmanager_secret" "this" {
  for_each = local.secrets_catalog

  name                    = each.value.name
  description             = each.value.description
  recovery_window_in_days = 30

  lifecycle {
    prevent_destroy = true
  }
}

# Write-only secret versions: payloads are decrypted in memory by tofu/aws/tofu.sh
# and never persisted in OpenTofu state or plan artifacts.
resource "aws_secretsmanager_secret_version" "managed" {
  for_each = local.managed_secret_files

  secret_id = aws_secretsmanager_secret.this[each.key].id
  secret_string_wo = (
    each.key == "linstor_controller_internal_tls" ? var.linstor_controller_internal_tls_json :
    each.key == "linstor_satellite_internal_tls" ? var.linstor_satellite_internal_tls_json :
    each.key == "acme_account_staging" ? var.acme_account_staging_json :
    each.key == "acme_account_prod" ? var.acme_account_prod_json :
    each.key == "argocd_repo_github_app" ? var.argocd_repo_github_app_json :
    each.key == "authentik_signing_key" ? var.authentik_signing_key :
    var.nautobot_secret_key
  )
  secret_string_wo_version = parseint(substr(filesha256(each.value.file), 0, 7), 16)
}

data "aws_iam_policy_document" "eso_trust" {
  for_each = local.eso_roles

  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.kubernetes.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_hostname}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_hostname}:sub"
      values   = [each.value.subject]
    }
  }
}

resource "aws_iam_role" "eso" {
  for_each = local.eso_roles

  name               = each.value.role_name
  assume_role_policy = data.aws_iam_policy_document.eso_trust[each.key].json
}

data "aws_iam_policy_document" "eso_secrets" {
  for_each = { for k, cfg in local.eso_roles : k => cfg if length(cfg.secrets) > 0 }

  statement {
    sid    = "ReadScopedSecrets"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
      "secretsmanager:DescribeSecret",
    ]
    resources = [for s in each.value.secrets : aws_secretsmanager_secret.this[s].arn]
  }
}

resource "aws_iam_role_policy" "eso_secrets" {
  for_each = { for k, cfg in local.eso_roles : k => cfg if length(cfg.secrets) > 0 }

  name   = "secretsmanager-read"
  role   = aws_iam_role.eso[each.key].id
  policy = data.aws_iam_policy_document.eso_secrets[each.key].json
}
