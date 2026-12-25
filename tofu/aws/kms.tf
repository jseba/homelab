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

# Interim classical AWS KMS Cosign signing key for GitOps OCI manifests (ADR 0003).
# ECC_NIST_P256 / ECDSA_SHA_256 is required until upstream fluxcd/source-controller
# resolves #2266 (hardcoded SHA-256 verifier) and ships GA FIPS 204 ML-DSA support.
resource "aws_kms_key" "gitops_cosign" {
  description              = "Interim Cosign signing key for SebaLabs GitOps OCI manifests (ADR 0003)"
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "ECC_NIST_P256"
  deletion_window_in_days  = 30

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "gitops_cosign" {
  name          = "alias/sebalabs-k8s-gitops-cosign"
  target_key_id = aws_kms_key.gitops_cosign.key_id
}

data "aws_iam_policy_document" "gitops_cosign_sign" {
  statement {
    sid    = "SignGitopsManifests"
    effect = "Allow"
    actions = [
      "kms:Sign",
      "kms:GetPublicKey",
      "kms:DescribeKey",
    ]
    resources = [aws_kms_key.gitops_cosign.arn]
  }
}
