# Tier-0 GitOps OCI supply chain: sebalabs/gitops-manifests ECR repository,
# Cosign KMS publisher roles (Woodpecker + GitHub break-glass), Flux pull role,
# and Argo CD ESO ECR pull policy. Workload ECR repositories live in tofu/aws/.
resource "aws_ecr_repository" "gitops_manifests" {
  name                 = "sebalabs/gitops-manifests"
  image_tag_mutability = "MUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_ecr_lifecycle_policy" "gitops_manifests" {
  repository = aws_ecr_repository.gitops_manifests.name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Expire untagged manifest layers after 14 days"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 14
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep the 20 most recent sha-* manifest artifacts"
        selection = {
          tagStatus     = "tagged"
          tagPrefixList = ["sha-"]
          countType     = "imageCountMoreThan"
          countNumber   = 20
        }
        action = { type = "expire" }
      }
    ]
  })
}

# GitHub Actions OIDC publisher scoped strictly to refs/heads/main on var.github_repository.
data "aws_iam_policy_document" "github_gitops_publisher_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github_actions.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [var.github_oidc_subject]
    }
  }
}

resource "aws_iam_role" "github_gitops_publisher" {
  name               = "sebalabs-github-gitops-publisher"
  assume_role_policy = data.aws_iam_policy_document.github_gitops_publisher_trust.json
}

data "aws_iam_policy_document" "github_gitops_publisher" {
  statement {
    sid       = "EcrLogin"
    effect    = "Allow"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "PushGitopsManifests"
    effect = "Allow"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [aws_ecr_repository.gitops_manifests.arn]
  }
}

resource "aws_iam_role_policy" "github_gitops_publisher" {
  name   = "ecr-gitops-manifests-push"
  role   = aws_iam_role.github_gitops_publisher.id
  policy = data.aws_iam_policy_document.github_gitops_publisher.json
}

resource "aws_iam_role_policy" "github_gitops_cosign" {
  name   = "kms-gitops-cosign-sign"
  role   = aws_iam_role.github_gitops_publisher.id
  policy = data.aws_iam_policy_document.gitops_cosign_sign.json
}

# Isolated main-only Woodpecker GitOps publisher role (woodpecker-gitops-publish:ecr-publisher).
# Scoped exclusively to sebalabs/gitops-manifests ECR pushes and interim KMS Cosign signing (ADR 0003).
data "aws_iam_policy_document" "k8s_gitops_publisher_trust" {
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
      values   = [local.k8s_subjects.gitops_publisher]
    }
  }
}

resource "aws_iam_role" "k8s_gitops_publisher" {
  name               = "sebalabs-k8s-gitops-publisher"
  assume_role_policy = data.aws_iam_policy_document.k8s_gitops_publisher_trust.json
}

resource "aws_iam_role_policy" "k8s_gitops_publisher" {
  name   = "ecr-gitops-manifests-push"
  role   = aws_iam_role.k8s_gitops_publisher.id
  policy = data.aws_iam_policy_document.github_gitops_publisher.json
}

resource "aws_iam_role_policy" "k8s_gitops_cosign" {
  name   = "kms-gitops-cosign-sign"
  role   = aws_iam_role.k8s_gitops_publisher.id
  policy = data.aws_iam_policy_document.gitops_cosign_sign.json
}

# Flux source-controller read-only pull role for sebalabs/gitops-manifests.
data "aws_iam_policy_document" "flux_source_controller_trust" {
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
      values   = [local.k8s_subjects.flux_source_controller]
    }
  }
}

resource "aws_iam_role" "flux_source_controller" {
  name               = "sebalabs-k8s-flux-source-controller"
  assume_role_policy = data.aws_iam_policy_document.flux_source_controller_trust.json
}

data "aws_iam_policy_document" "ecr_pull_gitops" {
  statement {
    sid       = "EcrLogin"
    effect    = "Allow"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "PullGitopsManifests"
    effect = "Allow"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [aws_ecr_repository.gitops_manifests.arn]
  }
}

resource "aws_iam_role_policy" "flux_source_controller" {
  name   = "ecr-gitops-manifests-pull"
  role   = aws_iam_role.flux_source_controller.id
  policy = data.aws_iam_policy_document.ecr_pull_gitops.json
}

# ESO ECRAuthorizationToken grant for Argo CD GitOps manifest pulls.
resource "aws_iam_role_policy" "eso_argocd_ecr" {
  name   = "ecr-gitops-manifests-pull"
  role   = aws_iam_role.eso["argocd"].id
  policy = data.aws_iam_policy_document.ecr_pull_gitops.json
}
