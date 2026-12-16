locals {
  authentik_signing_key_file    = "${path.module}/authentik-signing-key.sops.json"
  authentik_signing_key_managed = fileexists(local.authentik_signing_key_file)
}

resource "google_secret_manager_secret" "authentik_signing_key" {
  secret_id = "kosmos-a-authentik-signing-key"

  replication {
    auto {}
  }

  lifecycle {
    prevent_destroy = true
    # The "active" alias is updated after each secret version is created to avoid
    # a parent/child cycle on fresh cluster bootstrap.
    ignore_changes = [version_aliases]
  }
}

resource "google_secret_manager_secret_version" "authentik_signing_key" {
  count = local.authentik_signing_key_managed ? 1 : 0

  secret                 = google_secret_manager_secret.authentik_signing_key.id
  secret_data_wo         = var.authentik_signing_key
  secret_data_wo_version = local.authentik_signing_key_managed ? filesha256(local.authentik_signing_key_file) : ""
  # Retain prior versions in GCP so the "active" alias can be rolled back immediately.
  deletion_policy = "ABANDON"

  lifecycle {
    create_before_destroy = true
  }
}

resource "terraform_data" "authentik_signing_key_active_alias" {
  count = local.authentik_signing_key_managed ? 1 : 0

  triggers_replace = [
    google_secret_manager_secret.authentik_signing_key.secret_id,
    google_secret_manager_secret_version.authentik_signing_key[0].version,
  ]

  provisioner "local-exec" {
    command = "gcloud secrets update \"$SECRET_ID\" --project=\"$GCP_PROJECT\" --update-version-aliases=\"active=$SECRET_VERSION\""
    environment = {
      GCP_PROJECT    = var.project_id
      SECRET_ID      = google_secret_manager_secret.authentik_signing_key.secret_id
      SECRET_VERSION = google_secret_manager_secret_version.authentik_signing_key[0].version
    }
  }
}

resource "google_secret_manager_secret_iam_member" "authentik_eso" {
  secret_id = google_secret_manager_secret.authentik_signing_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = local.principals.authentik_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_secret_manager_secret_iam_member" "authentik_custodian" {
  for_each = toset([
    "roles/secretmanager.secretVersionAdder",
    "roles/secretmanager.secretAccessor",
  ])

  secret_id = google_secret_manager_secret.authentik_signing_key.id
  role      = each.value
  member    = var.authentik_custodian_member
}

resource "google_storage_bucket" "authentik_backups" {
  name                        = "kosmos-a-authentik-backups-${data.google_project.this.number}"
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
  authentik_backup_read_permissions = [
    "storage.buckets.get",
    "storage.objects.get",
    "storage.objects.list",
  ]
}

resource "google_project_iam_custom_role" "authentik_backup_writer" {
  role_id = "kosmosAuthentikBackupWriter"
  title   = "Kosmos Authentik backup writer"
  permissions = concat(local.authentik_backup_read_permissions, [
    "storage.multipartUploads.abort",
    "storage.multipartUploads.create",
    "storage.objects.create",
    "storage.objects.delete",
  ])
}

resource "google_project_iam_custom_role" "authentik_backup_reader" {
  role_id     = "kosmosAuthentikBackupReader"
  title       = "Kosmos Authentik backup reader"
  permissions = local.authentik_backup_read_permissions
}

resource "google_storage_bucket_iam_member" "authentik_backup_writer" {
  bucket = google_storage_bucket.authentik_backups.name
  role   = google_project_iam_custom_role.authentik_backup_writer.name
  member = local.principals.authentik_backup

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_storage_bucket_iam_member" "authentik_backup_reader" {
  bucket = google_storage_bucket.authentik_backups.name
  role   = google_project_iam_custom_role.authentik_backup_reader.name
  member = local.principals.authentik_restore

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_storage_bucket_iam_member" "authentik_backup_custodian" {
  bucket = google_storage_bucket.authentik_backups.name
  role   = google_project_iam_custom_role.authentik_backup_reader.name
  member = var.authentik_custodian_member
}
