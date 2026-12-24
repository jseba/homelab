resource "aws_kms_key" "openbao_seal" {
  description              = "OpenBao auto-unseal KMS key for SebaLabs Kubernetes"
  key_usage                = "ENCRYPT_DECRYPT"
  customer_master_key_spec = "SYMMETRIC_DEFAULT"
  enable_key_rotation      = true
  deletion_window_in_days  = 30

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "openbao_seal" {
  name          = "alias/sebalabs-k8s-openbao-seal"
  target_key_id = aws_kms_key.openbao_seal.key_id
}

data "aws_iam_policy_document" "openbao_seal_trust" {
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
      values   = [local.k8s_subjects.openbao]
    }
  }
}

resource "aws_iam_role" "openbao_seal" {
  name               = "sebalabs-k8s-openbao-seal"
  assume_role_policy = data.aws_iam_policy_document.openbao_seal_trust.json
}

data "aws_iam_policy_document" "openbao_seal" {
  statement {
    sid    = "OpenBaoAutoUnseal"
    effect = "Allow"
    actions = [
      "kms:Encrypt",
      "kms:Decrypt",
      "kms:DescribeKey",
    ]
    resources = [aws_kms_key.openbao_seal.arn]
  }
}

resource "aws_iam_role_policy" "openbao_seal" {
  name   = "kms-openbao-seal"
  role   = aws_iam_role.openbao_seal.id
  policy = data.aws_iam_policy_document.openbao_seal.json
}
