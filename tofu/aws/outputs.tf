output "aws_account_id" {
  value = var.aws_account_id
}

output "aws_region" {
  value = var.aws_region
}

output "ecr_repository_urls" {
  value = {
    nautobot           = aws_ecr_repository.nautobot.repository_url
    cluster_autoscaler = aws_ecr_repository.cluster_autoscaler.repository_url
  }
}

output "backup_buckets" {
  value = { for k, b in aws_s3_bucket.backups : k => b.bucket }
}

output "iam_role_arns" {
  value = merge(
    {
      forgejo_git_backup = aws_iam_role.forgejo_git_backup.arn
    },
    { for k, r in aws_iam_role.eso : "eso_${k}" => r.arn },
    { for k, r in aws_iam_role.cnpg_backup : k => r.arn },
  )
}
