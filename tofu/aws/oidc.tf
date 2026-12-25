locals {
  oidc_issuer_url = "https://${var.oidc_hostname}"

  k8s_subjects = {
    openbao                = "system:serviceaccount:openbao:openbao"
    openbao_eso            = "system:serviceaccount:openbao:eso-aws"
    piraeus_eso            = "system:serviceaccount:piraeus-datastore:eso-aws"
    cert_manager           = "system:serviceaccount:cert-manager:cert-manager"
    pilot_external_dns     = "system:serviceaccount:workload-gateway:pilot-external-dns"
    public_external_dns    = "system:serviceaccount:workload-gateway:public-external-dns"
    workload_gateway_eso   = "system:serviceaccount:workload-gateway:eso-aws"
    authentik_eso          = "system:serviceaccount:authentik:eso-aws"
    authentik_backup       = "system:serviceaccount:authentik:authentik-db"
    authentik_restore      = "system:serviceaccount:authentik-restore:authentik-db-restore"
    nautobot_eso           = "system:serviceaccount:nautobot:eso-aws"
    nautobot_backup        = "system:serviceaccount:nautobot:nautobot-db"
    nautobot_restore       = "system:serviceaccount:nautobot-restore:nautobot-db-restore"
    argocd_eso             = "system:serviceaccount:argocd:eso-aws"
    cluster_autoscaler_eso = "system:serviceaccount:cluster-autoscaler:eso-aws"
    flux_source_controller = "system:serviceaccount:flux-system:source-controller"
    seaweedfs_backup       = "system:serviceaccount:seaweedfs:seaweedfs-db"
    seaweedfs_restore      = "system:serviceaccount:seaweedfs-restore:seaweedfs-db-restore"
    forgejo_backup         = "system:serviceaccount:forgejo:forgejo-db"
    forgejo_restore        = "system:serviceaccount:forgejo-restore:forgejo-db-restore"
    forgejo_git_backup     = "system:serviceaccount:forgejo:forgejo-git-backup"
    woodpecker_backup      = "system:serviceaccount:woodpecker:woodpecker-db"
    woodpecker_restore     = "system:serviceaccount:woodpecker-restore:woodpecker-db-restore"
    gitops_publisher       = "system:serviceaccount:woodpecker-gitops-publish:ecr-publisher"
  }

  oidc_discovery_document = jsonencode({
    issuer                                = local.oidc_issuer_url
    jwks_uri                              = "${local.oidc_issuer_url}/openid/v1/jwks"
    authorization_endpoint                = "urn:kubernetes:programmatic_authorization"
    response_types_supported              = ["id_token"]
    subject_types_supported               = ["public"]
    id_token_signing_alg_values_supported = ["RS256"]
    claims_supported                      = ["sub", "iss"]
  })
}

# Private S3 bucket holding ONLY the public OIDC discovery JSON and public JWKS.
# Account-level and bucket-level S3 Block Public Access remain fully enforced;
# CloudFront Origin Access Control (OAC) is the sole reader.
resource "aws_s3_bucket" "oidc" {
  bucket = "sebalabs-k8s-oidc-${var.aws_account_id}"

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "oidc" {
  bucket = aws_s3_bucket.oidc.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "oidc" {
  bucket                  = aws_s3_bucket.oidc.id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "oidc" {
  bucket = aws_s3_bucket.oidc.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "oidc" {
  bucket = aws_s3_bucket.oidc.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_object" "oidc_discovery" {
  bucket        = aws_s3_bucket.oidc.id
  key           = ".well-known/openid-configuration"
  content       = local.oidc_discovery_document
  content_type  = "application/json"
  cache_control = "public, max-age=300"
  etag          = md5(local.oidc_discovery_document)
}

resource "aws_s3_object" "oidc_jwks" {
  bucket        = aws_s3_bucket.oidc.id
  key           = "openid/v1/jwks"
  content       = var.kubernetes_jwks_json
  content_type  = "application/json"
  cache_control = "public, max-age=300"
  etag          = md5(var.kubernetes_jwks_json)
}

resource "aws_acm_certificate" "oidc" {
  provider          = aws.us_east_1
  domain_name       = var.oidc_hostname
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "oidc_acm_validation" {
  for_each = {
    for dvo in aws_acm_certificate.oidc.domain_validation_options : dvo.domain_name => {
      name   = dvo.resource_record_name
      record = dvo.resource_record_value
      type   = dvo.resource_record_type
    }
  }

  allow_overwrite = true
  name            = each.value.name
  records         = [each.value.record]
  ttl             = 60
  type            = each.value.type
  zone_id         = aws_route53_zone.workload_apps.zone_id
}

resource "aws_acm_certificate_validation" "oidc" {
  provider                = aws.us_east_1
  certificate_arn         = aws_acm_certificate.oidc.arn
  validation_record_fqdns = [for record in aws_route53_record.oidc_acm_validation : record.fqdn]
}

resource "aws_cloudfront_origin_access_control" "oidc" {
  name                              = "sebalabs-k8s-oidc-oac"
  description                       = "OAC for private Kubernetes OIDC discovery bucket"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

data "aws_cloudfront_cache_policy" "caching_optimized" {
  name = "Managed-CachingOptimized"
}

resource "aws_cloudfront_distribution" "oidc" {
  enabled             = true
  is_ipv6_enabled     = true
  http_version        = "http2and3"
  price_class         = "PriceClass_100"
  comment             = "Public OIDC discovery & JWKS endpoint for SebaLabs Kubernetes"
  aliases             = [var.oidc_hostname]
  wait_for_deployment = true

  origin {
    domain_name              = aws_s3_bucket.oidc.bucket_regional_domain_name
    origin_id                = "oidc-s3"
    origin_access_control_id = aws_cloudfront_origin_access_control.oidc.id
  }

  default_cache_behavior {
    target_origin_id       = "oidc-s3"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.caching_optimized.id
    compress               = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    acm_certificate_arn      = aws_acm_certificate_validation.oidc.certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}

data "aws_iam_policy_document" "oidc_bucket_policy" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.oidc.arn, "${aws_s3_bucket.oidc.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  statement {
    sid     = "AllowCloudFrontOacReadOidcObjects"
    effect  = "Allow"
    actions = ["s3:GetObject"]
    resources = [
      "${aws_s3_bucket.oidc.arn}/.well-known/openid-configuration",
      "${aws_s3_bucket.oidc.arn}/openid/v1/jwks",
    ]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.oidc.arn]
    }
  }
}

resource "aws_s3_bucket_policy" "oidc" {
  bucket = aws_s3_bucket.oidc.id
  policy = data.aws_iam_policy_document.oidc_bucket_policy.json
}

resource "aws_route53_record" "oidc_a" {
  zone_id = aws_route53_zone.workload_apps.zone_id
  name    = var.oidc_hostname
  type    = "A"

  alias {
    name                   = aws_cloudfront_distribution.oidc.domain_name
    zone_id                = aws_cloudfront_distribution.oidc.hosted_zone_id
    evaluate_target_health = false
  }
}

resource "aws_route53_record" "oidc_aaaa" {
  zone_id = aws_route53_zone.workload_apps.zone_id
  name    = var.oidc_hostname
  type    = "AAAA"

  alias {
    name                   = aws_cloudfront_distribution.oidc.domain_name
    zone_id                = aws_cloudfront_distribution.oidc.hosted_zone_id
    evaluate_target_health = false
  }
}

resource "aws_iam_openid_connect_provider" "kubernetes" {
  url            = local.oidc_issuer_url
  client_id_list = ["sts.amazonaws.com"]

  depends_on = [
    aws_s3_bucket_policy.oidc,
    aws_s3_object.oidc_discovery,
    aws_s3_object.oidc_jwks,
    aws_route53_record.oidc_a,
    aws_route53_record.oidc_aaaa,
  ]
}

resource "aws_iam_openid_connect_provider" "github_actions" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}
