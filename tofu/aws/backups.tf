locals {
  backup_buckets = {
    openbao = {
      bucket         = "sebalabs-k8s-openbao-backups-${var.aws_account_id}"
      noncurrent_age = 90
      current_age    = null
      smoke_age      = null
    }
    etcd = {
      bucket         = "sebalabs-k8s-etcd-backups-${var.aws_account_id}"
      noncurrent_age = 7
      current_age    = 30
      smoke_age      = null
    }
    authentik = {
      bucket         = "sebalabs-k8s-authentik-backups-${var.aws_account_id}"
      noncurrent_age = 8
      current_age    = null
      smoke_age      = 8
    }
    nautobot = {
      bucket         = "sebalabs-k8s-nautobot-backups-${var.aws_account_id}"
      noncurrent_age = 8
      current_age    = null
      smoke_age      = 8
    }
    seaweedfs = {
      bucket         = "sebalabs-k8s-seaweedfs-backups-${var.aws_account_id}"
      noncurrent_age = 8
      current_age    = null
      smoke_age      = 8
    }
  }

  cnpg_backup_roles = {
    authentik_backup = {
      role_name = "sebalabs-k8s-authentik-backup"
      subject   = local.k8s_subjects.authentik_backup
      bucket    = "authentik"
      write     = true
    }
    authentik_restore = {
      role_name = "sebalabs-k8s-authentik-restore"
      subject   = local.k8s_subjects.authentik_restore
      bucket    = "authentik"
      write     = false
    }
    nautobot_backup = {
      role_name = "sebalabs-k8s-nautobot-backup"
      subject   = local.k8s_subjects.nautobot_backup
      bucket    = "nautobot"
      write     = true
    }
    nautobot_restore = {
      role_name = "sebalabs-k8s-nautobot-restore"
      subject   = local.k8s_subjects.nautobot_restore
      bucket    = "nautobot"
      write     = false
    }
    seaweedfs_backup = {
      role_name = "sebalabs-k8s-seaweedfs-backup"
      subject   = local.k8s_subjects.seaweedfs_backup
      bucket    = "seaweedfs"
      write     = true
    }
    seaweedfs_restore = {
      role_name = "sebalabs-k8s-seaweedfs-restore"
      subject   = local.k8s_subjects.seaweedfs_restore
      bucket    = "seaweedfs"
      write     = false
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

  dynamic "rule" {
    for_each = each.value.smoke_age != null ? [each.value.smoke_age] : []
    content {
      id     = "expire-smoke-backups"
      status = "Enabled"
      filter {
        prefix = "smoke/"
      }

      expiration {
        days = rule.value
      }
    }
  }

  depends_on = [aws_s3_bucket_versioning.backups]
}

data "aws_iam_policy_document" "cnpg_backup_trust" {
  for_each = local.cnpg_backup_roles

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

resource "aws_iam_role" "cnpg_backup" {
  for_each = local.cnpg_backup_roles

  name               = each.value.role_name
  assume_role_policy = data.aws_iam_policy_document.cnpg_backup_trust[each.key].json
}

data "aws_iam_policy_document" "cnpg_backup" {
  for_each = local.cnpg_backup_roles

  statement {
    sid       = "ListBucket"
    effect    = "Allow"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [aws_s3_bucket.backups[each.value.bucket].arn]
  }

  statement {
    sid    = each.value.write ? "ReadWriteBackupObjects" : "ReadBackupObjects"
    effect = "Allow"
    actions = each.value.write ? [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ] : ["s3:GetObject"]
    resources = ["${aws_s3_bucket.backups[each.value.bucket].arn}/*"]
  }
}

resource "aws_iam_role_policy" "cnpg_backup" {
  for_each = local.cnpg_backup_roles

  name   = each.value.write ? "s3-backup-writer" : "s3-backup-reader"
  role   = aws_iam_role.cnpg_backup[each.key].id
  policy = data.aws_iam_policy_document.cnpg_backup[each.key].json
}
