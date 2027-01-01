# Tier-0 AWS IRSA roles and IAM Permission Boundaries for in-cluster Atlantis
# (LAB-150). Owned strictly by out-of-cluster tofu/aws-admin so no Atlantis pod
# can ever mutate its own IAM role, trust policy, or permission boundary.

data "aws_kms_alias" "tofu_state" {
  name = "alias/sebalabs-tofu-state"
}

locals {
  tofu_state_bucket_arn = "arn:aws:s3:::sebalabs-tofu-state-${var.aws_account_id}"

  atlantis_roots = {
    aws = {
      role_name    = "sebalabs-atlantis-aws"
      subject      = "system:serviceaccount:atlantis:atlantis-aws"
      state_prefix = "aws"
    }
    openbao = {
      role_name    = "sebalabs-atlantis-openbao"
      subject      = "system:serviceaccount:atlantis:atlantis-openbao"
      state_prefix = "openbao"
    }
    authentik = {
      role_name    = "sebalabs-atlantis-authentik"
      subject      = "system:serviceaccount:atlantis:atlantis-authentik"
      state_prefix = "authentik"
    }
    forgejo = {
      role_name    = "sebalabs-atlantis-forgejo"
      subject      = "system:serviceaccount:atlantis:atlantis-forgejo"
      state_prefix = "forgejo"
    }
  }

  tier0_protected_s3_arns = [
    aws_s3_bucket.cloudtrail.arn,
    "${aws_s3_bucket.cloudtrail.arn}/*",
    aws_s3_bucket.oidc.arn,
    "${aws_s3_bucket.oidc.arn}/*",
    aws_s3_bucket.backups["openbao"].arn,
    "${aws_s3_bucket.backups["openbao"].arn}/*",
    aws_s3_bucket.backups["etcd"].arn,
    "${aws_s3_bucket.backups["etcd"].arn}/*",
  ]

  tier0_protected_iam_role_arns = [
    "arn:aws:iam::${var.aws_account_id}:role/sebalabs-atlantis-*",
    "arn:aws:iam::${var.aws_account_id}:role/sebalabs-github-*",
    aws_iam_role.openbao_seal.arn,
    aws_iam_role.cert_manager_acme.arn,
    aws_iam_role.external_dns.arn,
    aws_iam_role.flux_source_controller.arn,
    aws_iam_role.k8s_gitops_publisher.arn,
    aws_iam_role.k8s_oci_publisher.arn,
    aws_iam_role.eso["openbao"].arn,
    aws_iam_role.eso["piraeus"].arn,
    aws_iam_role.eso["workload_gateway"].arn,
    aws_iam_role.eso["argocd"].arn,
  ]
}

# Permission boundary attached to EVERY Tier-1 workload IAM role managed by
# tofu/aws (and required by IAM condition on any new role created by atlantis-aws).
# Mathematically caps workload roles to workload S3/ECR/SecretsManager reads with
# zero IAM, KMS, OIDC, CloudTrail, Route53, or Tier-0 resource access.
data "aws_iam_policy_document" "atlantis_workload_role_boundary" {
  statement {
    sid    = "AllowWorkloadBackupS3"
    effect = "Allow"
    actions = [
      "s3:ListBucket",
      "s3:GetBucketLocation",
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = [
      "arn:aws:s3:::sebalabs-k8s-*",
      "arn:aws:s3:::sebalabs-k8s-*/*",
    ]
  }

  statement {
    sid       = "AllowEcrAuthToken"
    effect    = "Allow"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "AllowWorkloadEcrPull"
    effect = "Allow"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = ["arn:aws:ecr:${var.aws_region}:${var.aws_account_id}:repository/sebalabs/*"]
  }

  statement {
    sid    = "AllowWorkloadSecretsRead"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
      "secretsmanager:DescribeSecret",
    ]
    resources = ["arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:sebalabs/k8s/*"]
  }

  statement {
    sid       = "DenyTier0S3"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = concat(local.tier0_protected_s3_arns, [local.tofu_state_bucket_arn, "${local.tofu_state_bucket_arn}/*"])
  }

  statement {
    sid       = "DenyGitopsEcr"
    effect    = "Deny"
    actions   = ["ecr:*"]
    resources = [aws_ecr_repository.gitops_manifests.arn]
  }

  statement {
    sid     = "DenyTier0Secrets"
    effect  = "Deny"
    actions = ["secretsmanager:*"]
    resources = [
      "arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:sebalabs/k8s/linstor-*",
      "arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:sebalabs/k8s/acme-account-*",
      "arn:aws:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:sebalabs/k8s/argocd-repo-github-app*",
    ]
  }
}

resource "aws_iam_policy" "atlantis_workload_role_boundary" {
  name        = "sebalabs-atlantis-workload-role-boundary"
  description = "Hard IAM Permission Boundary for Tier-1 workload roles managed by tofu/aws"
  policy      = data.aws_iam_policy_document.atlantis_workload_role_boundary.json
}

# Permission boundary attached to sebalabs-atlantis-aws itself. Enforces that
# even a full pod compromise cannot escalate to KMS signing/unseal, OIDC,
# CloudTrail, Tier-0 S3/ECR/IAM, cross-root OpenTofu state, or unbounded roles.
data "aws_iam_policy_document" "atlantis_aws_boundary" {
  statement {
    sid       = "AllowAwsStateList"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [local.tofu_state_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["aws/*", "aws"]
    }
  }

  statement {
    sid    = "AllowAwsStateObjects"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
    ]
    resources = ["${local.tofu_state_bucket_arn}/aws/*"]
  }

  statement {
    sid    = "AllowStateKmsOnly"
    effect = "Allow"
    actions = [
      "kms:Encrypt",
      "kms:Decrypt",
      "kms:GenerateDataKey",
      "kms:DescribeKey",
    ]
    resources = [data.aws_kms_alias.tofu_state.target_key_arn]
  }

  statement {
    sid     = "AllowWorkloadS3Buckets"
    effect  = "Allow"
    actions = ["s3:*"]
    resources = [
      "arn:aws:s3:::sebalabs-k8s-*",
      "arn:aws:s3:::sebalabs-k8s-*/*",
    ]
  }

  statement {
    sid    = "AllowWorkloadEcrRepos"
    effect = "Allow"
    actions = [
      "ecr:CreateRepository",
      "ecr:DeleteRepository",
      "ecr:DescribeRepositories",
      "ecr:ListTagsForResource",
      "ecr:TagResource",
      "ecr:UntagResource",
      "ecr:PutImageScanningConfiguration",
      "ecr:PutImageTagMutability",
      "ecr:PutLifecyclePolicy",
      "ecr:GetLifecyclePolicy",
      "ecr:DeleteLifecyclePolicy",
      "ecr:GetRepositoryPolicy",
      "ecr:SetRepositoryPolicy",
      "ecr:DeleteRepositoryPolicy",
    ]
    resources = ["arn:aws:ecr:${var.aws_region}:${var.aws_account_id}:repository/sebalabs/*"]
  }

  statement {
    sid    = "AllowReadOnlyTier0Metadata"
    effect = "Allow"
    actions = [
      "iam:GetOpenIDConnectProvider",
      "iam:ListOpenIDConnectProviders",
      "iam:GetPolicy",
      "secretsmanager:DescribeSecret",
      "secretsmanager:GetResourcePolicy",
      "secretsmanager:ListSecrets",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "AllowBoundedWorkloadIamRoles"
    effect = "Allow"
    actions = [
      "iam:CreateRole",
      "iam:DeleteRole",
      "iam:GetRole",
      "iam:UpdateRole",
      "iam:UpdateRoleDescription",
      "iam:UpdateAssumeRolePolicy",
      "iam:TagRole",
      "iam:UntagRole",
      "iam:ListRoleTags",
      "iam:PutRolePolicy",
      "iam:GetRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
      "iam:PutRolePermissionsBoundary",
    ]
    resources = ["arn:aws:iam::${var.aws_account_id}:role/sebalabs-k8s-*"]
  }

  statement {
    sid     = "DenyTier0S3AndCrossRootState"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = concat(local.tier0_protected_s3_arns, [
      "${local.tofu_state_bucket_arn}/aws-admin/*",
      "${local.tofu_state_bucket_arn}/openbao/*",
      "${local.tofu_state_bucket_arn}/authentik/*",
      "${local.tofu_state_bucket_arn}/forgejo/*",
    ])
  }

  statement {
    sid       = "DenyGitopsEcr"
    effect    = "Deny"
    actions   = ["ecr:*"]
    resources = [aws_ecr_repository.gitops_manifests.arn]
  }

  statement {
    sid     = "DenyTier0IamRolesAndPolicies"
    effect  = "Deny"
    actions = ["iam:*"]
    resources = concat(local.tier0_protected_iam_role_arns, [
      "arn:aws:iam::${var.aws_account_id}:policy/sebalabs-atlantis-*",
    ])
  }

  statement {
    sid    = "RequireWorkloadBoundaryOnRoleCreateOrUpdate"
    effect = "Deny"
    actions = [
      "iam:CreateRole",
      "iam:PutRolePermissionsBoundary",
    ]
    resources = ["arn:aws:iam::${var.aws_account_id}:role/*"]
    condition {
      test     = "StringNotEquals"
      variable = "iam:PermissionsBoundary"
      values   = [aws_iam_policy.atlantis_workload_role_boundary.arn]
    }
  }
}

resource "aws_iam_policy" "atlantis_aws_boundary" {
  name        = "sebalabs-atlantis-aws-boundary"
  description = "Hard IAM Permission Boundary for in-cluster atlantis-aws IRSA role"
  policy      = data.aws_iam_policy_document.atlantis_aws_boundary.json
}

data "aws_iam_policy_document" "atlantis_trust" {
  for_each = local.atlantis_roots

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

resource "aws_iam_role" "atlantis" {
  for_each = local.atlantis_roots

  name                 = each.value.role_name
  assume_role_policy   = data.aws_iam_policy_document.atlantis_trust[each.key].json
  permissions_boundary = each.key == "aws" ? aws_iam_policy.atlantis_aws_boundary.arn : null
}

data "aws_iam_policy_document" "atlantis_state" {
  for_each = local.atlantis_roots

  statement {
    sid       = "ListScopedStatePrefix"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [local.tofu_state_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${each.value.state_prefix}/*", each.value.state_prefix]
    }
  }

  statement {
    sid    = "ReadWriteScopedStateAndLockfile"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
    ]
    resources = ["${local.tofu_state_bucket_arn}/${each.value.state_prefix}/*"]
  }

  statement {
    sid    = "EncryptDecryptStateAndPlans"
    effect = "Allow"
    actions = [
      "kms:Encrypt",
      "kms:Decrypt",
      "kms:GenerateDataKey",
      "kms:DescribeKey",
    ]
    resources = [data.aws_kms_alias.tofu_state.target_key_arn]
  }
}

resource "aws_iam_role_policy" "atlantis_state" {
  for_each = local.atlantis_roots

  name   = "tofu-state-scoped"
  role   = aws_iam_role.atlantis[each.key].id
  policy = data.aws_iam_policy_document.atlantis_state[each.key].json
}

# Tier-1 workload management policy for atlantis-aws (further capped by
# aws_iam_policy.atlantis_aws_boundary attached as permissions_boundary).
data "aws_iam_policy_document" "atlantis_aws_workloads" {
  statement {
    sid     = "ManageWorkloadS3Buckets"
    effect  = "Allow"
    actions = ["s3:*"]
    resources = [
      "arn:aws:s3:::sebalabs-k8s-*",
      "arn:aws:s3:::sebalabs-k8s-*/*",
    ]
  }

  statement {
    sid    = "ManageWorkloadEcrRepos"
    effect = "Allow"
    actions = [
      "ecr:CreateRepository",
      "ecr:DeleteRepository",
      "ecr:DescribeRepositories",
      "ecr:ListTagsForResource",
      "ecr:TagResource",
      "ecr:UntagResource",
      "ecr:PutImageScanningConfiguration",
      "ecr:PutImageTagMutability",
      "ecr:PutLifecyclePolicy",
      "ecr:GetLifecyclePolicy",
      "ecr:DeleteLifecyclePolicy",
      "ecr:GetRepositoryPolicy",
      "ecr:SetRepositoryPolicy",
      "ecr:DeleteRepositoryPolicy",
    ]
    resources = ["arn:aws:ecr:${var.aws_region}:${var.aws_account_id}:repository/sebalabs/*"]
  }

  statement {
    sid    = "ReadTier0Metadata"
    effect = "Allow"
    actions = [
      "iam:GetOpenIDConnectProvider",
      "iam:ListOpenIDConnectProviders",
      "iam:GetPolicy",
      "secretsmanager:DescribeSecret",
      "secretsmanager:GetResourcePolicy",
      "secretsmanager:ListSecrets",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "ManageBoundedWorkloadIamRoles"
    effect = "Allow"
    actions = [
      "iam:CreateRole",
      "iam:DeleteRole",
      "iam:GetRole",
      "iam:UpdateRole",
      "iam:UpdateRoleDescription",
      "iam:UpdateAssumeRolePolicy",
      "iam:TagRole",
      "iam:UntagRole",
      "iam:ListRoleTags",
      "iam:PutRolePolicy",
      "iam:GetRolePolicy",
      "iam:DeleteRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
      "iam:PutRolePermissionsBoundary",
    ]
    resources = ["arn:aws:iam::${var.aws_account_id}:role/sebalabs-k8s-*"]
  }
}

resource "aws_iam_role_policy" "atlantis_aws_workloads" {
  name   = "tofu-aws-workloads"
  role   = aws_iam_role.atlantis["aws"].id
  policy = data.aws_iam_policy_document.atlantis_aws_workloads.json
}
