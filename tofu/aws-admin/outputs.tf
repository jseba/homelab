output "aws_account_id" {
  value = var.aws_account_id
}

output "aws_region" {
  value = var.aws_region
}

output "route53_zone_id" {
  value = aws_route53_zone.workload_apps.zone_id
}

output "route53_name_servers" {
  value = aws_route53_zone.workload_apps.name_servers
}

output "oidc_issuer_url" {
  value = local.oidc_issuer_url
}

output "oidc_cloudfront_domain" {
  value = aws_cloudfront_distribution.oidc.domain_name
}

output "oidc_provider_arn" {
  value = aws_iam_openid_connect_provider.kubernetes.arn
}

output "github_oidc_provider_arn" {
  value = aws_iam_openid_connect_provider.github_actions.arn
}

output "openbao_seal_kms_key_id" {
  value = aws_kms_key.openbao_seal.key_id
}

output "openbao_seal_kms_key_arn" {
  value = aws_kms_key.openbao_seal.arn
}

output "openbao_seal_kms_alias" {
  value = aws_kms_alias.openbao_seal.name
}

output "gitops_cosign_kms_key_id" {
  value = aws_kms_key.gitops_cosign.key_id
}

output "gitops_cosign_kms_key_arn" {
  value = aws_kms_key.gitops_cosign.arn
}

output "gitops_cosign_kms_alias" {
  value = aws_kms_alias.gitops_cosign.name
}

output "oci_cosign_kms_key_id" {
  value = aws_kms_key.oci_cosign.key_id
}

output "oci_cosign_kms_key_arn" {
  value = aws_kms_key.oci_cosign.arn
}

output "oci_cosign_kms_alias" {
  value = aws_kms_alias.oci_cosign.name
}

output "ecr_repository_urls" {
  value = {
    gitops_manifests = aws_ecr_repository.gitops_manifests.repository_url
  }
}

output "backup_buckets" {
  value = { for k, b in aws_s3_bucket.backups : k => b.bucket }
}

output "secret_arns" {
  value = { for k, s in aws_secretsmanager_secret.this : k => s.arn }
}

output "iam_role_arns" {
  value = merge(
    {
      openbao_seal            = aws_iam_role.openbao_seal.arn
      cert_manager_acme       = aws_iam_role.cert_manager_acme.arn
      external_dns            = aws_iam_role.external_dns.arn
      flux_source_controller  = aws_iam_role.flux_source_controller.arn
      github_gitops_publisher = aws_iam_role.github_gitops_publisher.arn
      k8s_gitops_publisher    = aws_iam_role.k8s_gitops_publisher.arn
      k8s_oci_publisher       = aws_iam_role.k8s_oci_publisher.arn
    },
    { for k, r in aws_iam_role.eso : "eso_${k}" => r.arn },
    { for k, r in aws_iam_role.atlantis : "atlantis_${k}" => r.arn },
  )
}

output "atlantis_permission_boundary_arns" {
  value = {
    atlantis_aws  = aws_iam_policy.atlantis_aws_boundary.arn
    workload_role = aws_iam_policy.atlantis_workload_role_boundary.arn
  }
}

output "cloudtrail_bucket" {
  value = aws_s3_bucket.cloudtrail.bucket
}

output "security_alerts_topic_arn" {
  value = aws_sns_topic.security_alerts.arn
}
