locals {
  nautobot_secret_key_file    = "${path.module}/nautobot-secret-key.sops.json"
  nautobot_secret_key_managed = fileexists(local.nautobot_secret_key_file)
}

resource "google_secret_manager_secret" "nautobot_secret_key" {
  secret_id = "kosmos-a-nautobot-secret-key"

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

resource "google_secret_manager_secret_version" "nautobot_secret_key" {
  count = local.nautobot_secret_key_managed ? 1 : 0

  secret                 = google_secret_manager_secret.nautobot_secret_key.id
  secret_data_wo         = var.nautobot_secret_key
  secret_data_wo_version = local.nautobot_secret_key_managed ? filesha256(local.nautobot_secret_key_file) : ""
  # Retain prior versions in GCP so the "active" alias can be rolled back immediately.
  deletion_policy = "ABANDON"

  lifecycle {
    create_before_destroy = true
  }
}

resource "terraform_data" "nautobot_secret_key_active_alias" {
  count = local.nautobot_secret_key_managed ? 1 : 0

  triggers_replace = [
    google_secret_manager_secret.nautobot_secret_key.secret_id,
    google_secret_manager_secret_version.nautobot_secret_key[0].version,
  ]

  provisioner "local-exec" {
    command = "gcloud secrets update \"$SECRET_ID\" --project=\"$GCP_PROJECT\" --update-version-aliases=\"active=$SECRET_VERSION\""
    environment = {
      GCP_PROJECT    = var.project_id
      SECRET_ID      = google_secret_manager_secret.nautobot_secret_key.secret_id
      SECRET_VERSION = google_secret_manager_secret_version.nautobot_secret_key[0].version
    }
  }
}

resource "google_secret_manager_secret_iam_member" "nautobot_eso" {
  secret_id = google_secret_manager_secret.nautobot_secret_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = local.principals.nautobot_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_secret_manager_secret_iam_member" "nautobot_custodian" {
  for_each = toset([
    "roles/secretmanager.secretVersionAdder",
    "roles/secretmanager.secretAccessor",
  ])

  secret_id = google_secret_manager_secret.nautobot_secret_key.id
  role      = each.value
  member    = var.nautobot_custodian_member
}

resource "google_storage_bucket" "nautobot_backups" {
  name                        = "kosmos-a-nautobot-backups-${data.google_project.this.number}"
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
  nautobot_backup_read_permissions = [
    "storage.buckets.get",
    "storage.objects.get",
    "storage.objects.list",
  ]
}

resource "google_project_iam_custom_role" "nautobot_backup_writer" {
  role_id = "kosmosNautobotBackupWriter"
  title   = "Kosmos Nautobot backup writer"
  permissions = concat(local.nautobot_backup_read_permissions, [
    "storage.multipartUploads.abort",
    "storage.multipartUploads.create",
    "storage.objects.create",
    "storage.objects.delete",
  ])
}

resource "google_project_iam_custom_role" "nautobot_backup_reader" {
  role_id     = "kosmosNautobotBackupReader"
  title       = "Kosmos Nautobot backup reader"
  permissions = local.nautobot_backup_read_permissions
}

resource "google_storage_bucket_iam_member" "nautobot_backup_writer" {
  bucket = google_storage_bucket.nautobot_backups.name
  role   = google_project_iam_custom_role.nautobot_backup_writer.name
  member = local.principals.nautobot_backup

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_storage_bucket_iam_member" "nautobot_backup_reader" {
  bucket = google_storage_bucket.nautobot_backups.name
  role   = google_project_iam_custom_role.nautobot_backup_reader.name
  member = local.principals.nautobot_restore

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_storage_bucket_iam_member" "nautobot_backup_custodian" {
  bucket = google_storage_bucket.nautobot_backups.name
  role   = google_project_iam_custom_role.nautobot_backup_reader.name
  member = var.nautobot_custodian_member
}

resource "google_secret_manager_secret" "nautobot_oidc" {
  secret_id = "kosmos-a-nautobot-oidc"

  replication {
    auto {}
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_secret_manager_secret_iam_member" "nautobot_oidc_eso" {
  secret_id = google_secret_manager_secret.nautobot_oidc.id
  role      = "roles/secretmanager.secretAccessor"
  member    = local.principals.nautobot_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_secret_manager_secret_iam_member" "nautobot_oidc_custodian" {
  for_each = toset([
    "roles/secretmanager.secretVersionAdder",
    "roles/secretmanager.secretAccessor",
  ])

  secret_id = google_secret_manager_secret.nautobot_oidc.id
  role      = each.value
  member    = var.nautobot_custodian_member
}

resource "google_project_service" "artifact_registry" {
  project            = var.project_id
  service            = "artifactregistry.googleapis.com"
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "nautobot" {
  location      = "us-central1"
  repository_id = "kosmos-nautobot"
  description   = "Private container images for Kosmos Nautobot on kosmos-a"
  format        = "DOCKER"

  docker_config {
    immutable_tags = true
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.artifact_registry]
}

resource "google_service_account" "nautobot_registry_reader" {
  account_id   = "kosmos-nautobot-gar-reader"
  display_name = "Kosmos Nautobot Artifact Registry reader"
}

resource "google_service_account_iam_member" "nautobot_registry_reader_federation" {
  service_account_id = google_service_account.nautobot_registry_reader.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.principals.nautobot_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_artifact_registry_repository_iam_member" "nautobot_reader" {
  location   = google_artifact_registry_repository.nautobot.location
  repository = google_artifact_registry_repository.nautobot.name
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.nautobot_registry_reader.member
}

resource "google_artifact_registry_repository_iam_member" "nautobot_custodian_writer" {
  location   = google_artifact_registry_repository.nautobot.location
  repository = google_artifact_registry_repository.nautobot.name
  role       = "roles/artifactregistry.writer"
  member     = var.nautobot_custodian_member
}
