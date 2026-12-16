locals {
  acme_account_secrets = {
    staging = {
      secret_id = "kosmos-a-acme-account-staging"
      file      = "${path.module}/acme-account-staging.sops.json"
    }
    prod = {
      secret_id = "kosmos-a-acme-account-prod"
      file      = "${path.module}/acme-account-prod.sops.json"
    }
  }
  acme_account_managed = {
    for env, cfg in local.acme_account_secrets : env => cfg
    if fileexists(cfg.file)
  }
}

resource "google_secret_manager_secret" "acme_account" {
  for_each  = local.acme_account_secrets
  secret_id = each.value.secret_id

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

resource "google_secret_manager_secret_version" "acme_account" {
  for_each = local.acme_account_managed

  secret                 = google_secret_manager_secret.acme_account[each.key].id
  secret_data_wo         = each.key == "staging" ? var.acme_account_staging_json : var.acme_account_prod_json
  secret_data_wo_version = filesha256(each.value.file)
  # Retain prior versions in GCP so the "active" alias can be rolled back immediately.
  deletion_policy = "ABANDON"

  lifecycle {
    create_before_destroy = true
  }
}

resource "terraform_data" "acme_account_active_alias" {
  for_each = local.acme_account_managed

  triggers_replace = [
    google_secret_manager_secret.acme_account[each.key].secret_id,
    google_secret_manager_secret_version.acme_account[each.key].version,
  ]

  provisioner "local-exec" {
    command = "gcloud secrets update \"$SECRET_ID\" --project=\"$GCP_PROJECT\" --update-version-aliases=\"active=$SECRET_VERSION\""
    environment = {
      GCP_PROJECT    = var.project_id
      SECRET_ID      = google_secret_manager_secret.acme_account[each.key].secret_id
      SECRET_VERSION = google_secret_manager_secret_version.acme_account[each.key].version
    }
  }
}

resource "google_secret_manager_secret_iam_member" "acme_account_eso" {
  for_each  = local.acme_account_secrets
  secret_id = google_secret_manager_secret.acme_account[each.key].id
  role      = "roles/secretmanager.secretAccessor"
  member    = local.principals.workload_gateway_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_secret_manager_secret_iam_member" "acme_account_operator" {
  for_each = {
    for pair in setproduct(keys(local.acme_account_secrets), [
      "roles/secretmanager.secretVersionAdder",
      "roles/secretmanager.secretAccessor",
      ]) : "${pair[0]}:${pair[1]}" => {
      env  = pair[0]
      role = pair[1]
    }
  }

  secret_id = google_secret_manager_secret.acme_account[each.value.env].id
  role      = each.value.role
  member    = var.omni_operator_member
}
