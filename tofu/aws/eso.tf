# Tier-1 workload ESO IRSA roles. Core cluster ESO roles and static SOPS-managed
# Secrets Manager payloads remain in out-of-cluster tofu/aws-admin/secrets.tf.
locals {
  eso_roles = {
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

data "aws_iam_policy_document" "eso_trust" {
  for_each = local.eso_roles

  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.kubernetes.arn]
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

  name                 = each.value.role_name
  assume_role_policy   = data.aws_iam_policy_document.eso_trust[each.key].json
  permissions_boundary = data.aws_iam_policy.workload_role_boundary.arn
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
    resources = [for s in each.value.secrets : data.aws_secretsmanager_secret.workload[s].arn]
  }
}

resource "aws_iam_role_policy" "eso_secrets" {
  for_each = { for k, cfg in local.eso_roles : k => cfg if length(cfg.secrets) > 0 }

  name   = "secretsmanager-read"
  role   = aws_iam_role.eso[each.key].id
  policy = data.aws_iam_policy_document.eso_secrets[each.key].json
}
