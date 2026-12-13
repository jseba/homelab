locals {
  argocd_repo_secret_file    = "${path.module}/argocd-repo-github-app.sops.json"
  argocd_repo_secret_managed = fileexists(local.argocd_repo_secret_file)
}

resource "google_secret_manager_secret" "argocd_repo_github_app" {
  secret_id = "kosmos-a-argocd-repo-github-app"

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

resource "google_secret_manager_secret_version" "argocd_repo_github_app" {
  count = local.argocd_repo_secret_managed ? 1 : 0

  secret                 = google_secret_manager_secret.argocd_repo_github_app.id
  secret_data_wo         = var.argocd_repo_github_app_json
  secret_data_wo_version = local.argocd_repo_secret_managed ? filesha256(local.argocd_repo_secret_file) : ""
  # Retain prior versions in GCP so the "active" alias can be rolled back immediately.
  deletion_policy = "ABANDON"

  lifecycle {
    create_before_destroy = true
  }
}

resource "terraform_data" "argocd_repo_github_app_active_alias" {
  count = local.argocd_repo_secret_managed ? 1 : 0

  triggers_replace = [
    google_secret_manager_secret.argocd_repo_github_app.secret_id,
    google_secret_manager_secret_version.argocd_repo_github_app[0].version,
  ]

  provisioner "local-exec" {
    command = "gcloud secrets update \"$SECRET_ID\" --project=\"$GCP_PROJECT\" --update-version-aliases=\"active=$SECRET_VERSION\""
    environment = {
      GCP_PROJECT    = var.project_id
      SECRET_ID      = google_secret_manager_secret.argocd_repo_github_app.secret_id
      SECRET_VERSION = google_secret_manager_secret_version.argocd_repo_github_app[0].version
    }
  }
}

resource "google_secret_manager_secret_iam_member" "argocd_eso" {
  secret_id = google_secret_manager_secret.argocd_repo_github_app.id
  role      = "roles/secretmanager.secretAccessor"
  member    = local.principals.argocd_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_secret_manager_secret_iam_member" "argocd_operator" {
  for_each = toset([
    "roles/secretmanager.secretVersionAdder",
    "roles/secretmanager.secretAccessor",
  ])

  secret_id = google_secret_manager_secret.argocd_repo_github_app.id
  role      = each.value
  member    = var.omni_operator_member
}
