resource "google_storage_bucket" "seaweedfs_backups" {
  name                        = "kosmos-a-seaweedfs-backups-${data.google_project.this.number}"
  location                    = "us-central1"
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  retention_policy {
    retention_period = 604800 # 7 days, below Barman's recovery window.
  }

  # Barman replaces backup.info as a base backup progresses. Versioning keeps
  # the superseded generation under retention while permitting the new write.
  versioning {
    enabled = true
  }

  soft_delete_policy {
    retention_duration_seconds = 604800 # 7 days after deletion.
  }

  # Barman prunes base backups and WAL together under postgres/.
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age            = 8
      matches_prefix = ["smoke/"]
    }
  }

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      with_state                 = "ARCHIVED"
      days_since_noncurrent_time = 8
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

locals {
  seaweedfs_backup_read_permissions = [
    "storage.buckets.get",
    "storage.objects.get",
    "storage.objects.list",
  ]
  seaweedfs_custodian_member = coalesce(var.seaweedfs_custodian_member, var.omni_operator_member)
}

resource "google_project_iam_custom_role" "seaweedfs_backup_writer" {
  role_id = "kosmosSeaweedfsBackupWriter"
  title   = "Kosmos SeaweedFS backup writer"
  permissions = concat(local.seaweedfs_backup_read_permissions, [
    "storage.multipartUploads.abort",
    "storage.multipartUploads.create",
    "storage.objects.create",
    "storage.objects.delete",
  ])
}

resource "google_project_iam_custom_role" "seaweedfs_backup_reader" {
  role_id     = "kosmosSeaweedfsBackupReader"
  title       = "Kosmos SeaweedFS backup reader"
  permissions = local.seaweedfs_backup_read_permissions
}

resource "google_storage_bucket_iam_member" "seaweedfs_backup_writer" {
  bucket = google_storage_bucket.seaweedfs_backups.name
  role   = google_project_iam_custom_role.seaweedfs_backup_writer.name
  member = local.principals.seaweedfs_backup

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_storage_bucket_iam_member" "seaweedfs_backup_reader" {
  bucket = google_storage_bucket.seaweedfs_backups.name
  role   = google_project_iam_custom_role.seaweedfs_backup_reader.name
  member = local.principals.seaweedfs_restore

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_storage_bucket_iam_member" "seaweedfs_backup_custodian" {
  bucket = google_storage_bucket.seaweedfs_backups.name
  role   = google_project_iam_custom_role.seaweedfs_backup_reader.name
  member = local.seaweedfs_custodian_member
}
