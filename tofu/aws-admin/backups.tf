# Tier-0 cluster disaster-recovery backup buckets (OpenBao Raft & etcd snapshots).
# Workload database backup buckets and CNPG IRSA roles live in Tier-1 tofu/aws/.
locals {
  backup_buckets = {
    openbao = {
      bucket         = "sebalabs-k8s-openbao-backups-${var.aws_account_id}"
      noncurrent_age = 90
      current_age    = null
    }
    etcd = {
      bucket         = "sebalabs-k8s-etcd-backups-${var.aws_account_id}"
      noncurrent_age = 7
      current_age    = 30
    }
  }
}

resource "aws_s3_bucket" "backups" {
  for_each = local.backup_buckets

  bucket        = each.value.bucket
  force_destroy = false

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "backups" {
  for_each = local.backup_buckets

  bucket = aws_s3_bucket.backups[each.key].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  for_each = local.backup_buckets

  bucket                  = aws_s3_bucket.backups[each.key].id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "backups" {
  for_each = local.backup_buckets

  bucket = aws_s3_bucket.backups[each.key].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  for_each = local.backup_buckets

  bucket = aws_s3_bucket.backups[each.key].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "backups_tls_only" {
  for_each = local.backup_buckets

  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.backups[each.key].arn,
      "${aws_s3_bucket.backups[each.key].arn}/*",
    ]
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
}

resource "aws_s3_bucket_policy" "backups" {
  for_each = local.backup_buckets

  bucket = aws_s3_bucket.backups[each.key].id
  policy = data.aws_iam_policy_document.backups_tls_only[each.key].json
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  for_each = local.backup_buckets

  bucket = aws_s3_bucket.backups[each.key].id

  rule {
    id     = "noncurrent-and-multipart-cleanup"
    status = "Enabled"
    filter {}

    noncurrent_version_expiration {
      noncurrent_days = each.value.noncurrent_age
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  dynamic "rule" {
    for_each = each.value.current_age != null ? [each.value.current_age] : []
    content {
      id     = "expire-current-snapshots"
      status = "Enabled"
      filter {}

      expiration {
        days = rule.value
      }
    }
  }

  depends_on = [aws_s3_bucket_versioning.backups]
}
