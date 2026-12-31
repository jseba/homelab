# Tier-1 workload ECR repositories and ESO pull policies.
# sebelabs/gitops-manifests and Cosign publisher roles remain in tofu/aws-admin/ecr.tf.
resource "aws_ecr_repository" "nautobot" {
  name                 = "sebalabs/nautobot"
  image_tag_mutability = "IMMUTABLE"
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

resource "aws_ecr_lifecycle_policy" "nautobot" {
  repository = aws_ecr_repository.nautobot.name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Expire untagged images after 14 days"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 14
        }
        action = { type = "expire" }
      }
    ]
  })
}

resource "aws_ecr_repository" "cluster_autoscaler" {
  name                 = "sebalabs/cluster-autoscaler"
  image_tag_mutability = "IMMUTABLE"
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

resource "aws_ecr_lifecycle_policy" "cluster_autoscaler" {
  repository = aws_ecr_repository.cluster_autoscaler.name

  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Expire untagged images after 14 days"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 14
        }
        action = { type = "expire" }
      }
    ]
  })
}

data "aws_iam_policy_document" "ecr_pull_nautobot" {
  statement {
    sid       = "EcrLogin"
    effect    = "Allow"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "PullNautobot"
    effect = "Allow"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [aws_ecr_repository.nautobot.arn]
  }
}

resource "aws_iam_role_policy" "eso_nautobot_ecr" {
  name   = "ecr-nautobot-pull"
  role   = aws_iam_role.eso["nautobot"].id
  policy = data.aws_iam_policy_document.ecr_pull_nautobot.json
}

data "aws_iam_policy_document" "ecr_pull_cluster_autoscaler" {
  statement {
    sid       = "EcrLogin"
    effect    = "Allow"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "PullClusterAutoscaler"
    effect = "Allow"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [aws_ecr_repository.cluster_autoscaler.arn]
  }
}

resource "aws_iam_role_policy" "eso_cluster_autoscaler_ecr" {
  name   = "ecr-cluster-autoscaler-pull"
  role   = aws_iam_role.eso["cluster_autoscaler"].id
  policy = data.aws_iam_policy_document.ecr_pull_cluster_autoscaler.json
}
