output "wif_audience" {
  description = "Audience for Kubernetes service account tokens exchanged with Google STS."
  value       = "//iam.googleapis.com/${local.pool_name}/providers/${google_iam_workload_identity_pool_provider.kubernetes.workload_identity_pool_provider_id}"
}

output "openbao_backups_bucket" {
  description = "Bucket for client-side encrypted OpenBao backups and matching nonsecret configuration."
  value       = google_storage_bucket.openbao_backups.name
}

output "etcd_backups_bucket" {
  description = "Bucket for SOPS/age encrypted Kubernetes etcd snapshots."
  value       = google_storage_bucket.etcd_backups.name
}

output "authentik_signing_key_secret" {
  description = "Secret Manager container for the operator-published Authentik signing key."
  value       = google_secret_manager_secret.authentik_signing_key.secret_id
}

output "authentik_backups_bucket" {
  description = "Private Google Cloud Storage bucket for Authentik PostgreSQL backups."
  value       = google_storage_bucket.authentik_backups.name
}

output "nautobot_secret_key_secret" {
  description = "Secret Manager container for the operator-published Nautobot secret key."
  value       = google_secret_manager_secret.nautobot_secret_key.secret_id
}

output "nautobot_backups_bucket" {
  description = "Private Google Cloud Storage bucket for Nautobot PostgreSQL backups."
  value       = google_storage_bucket.nautobot_backups.name
}

output "nautobot_oidc_secret" {
  description = "Secret Manager container for the Authentik OIDC client secret used by Nautobot."
  value       = google_secret_manager_secret.nautobot_oidc.secret_id
}

output "nautobot_image_repository" {
  description = "Private Google Artifact Registry Docker repository for Kosmos Nautobot images."
  value       = "${google_artifact_registry_repository.nautobot.location}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.nautobot.repository_id}"
}

output "nautobot_registry_reader_email" {
  description = "Federated Google service account impersonated by ESO to mint short-lived GAR pull tokens."
  value       = google_service_account.nautobot_registry_reader.email
}

output "argocd_repo_github_app_secret" {
  description = "Secret Manager container for the read-only Argo CD GitHub App repository credentials."
  value       = google_secret_manager_secret.argocd_repo_github_app.secret_id
}

output "acme_account_staging_secret" {
  description = "Secret Manager container for the Let's Encrypt staging ACME account key."
  value       = google_secret_manager_secret.acme_account["staging"].secret_id
}

output "acme_account_prod_secret" {
  description = "Secret Manager container for the Let's Encrypt production ACME account key."
  value       = google_secret_manager_secret.acme_account["prod"].secret_id
}

output "seaweedfs_backups_bucket" {
  description = "Private Google Cloud Storage bucket for SeaweedFS PostgreSQL metadata backups."
  value       = google_storage_bucket.seaweedfs_backups.name
}

output "gitops_oci_repository" {
  description = "Private Google Artifact Registry OCI repository for Kubernetes GitOps manifests."
  value       = "${google_artifact_registry_repository.gitops.location}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.gitops.repository_id}"
}

output "github_actions_wif_provider" {
  description = "GCP Workload Identity Provider resource name for GitHub Actions OIDC publishing."
  value       = google_iam_workload_identity_pool_provider.github_actions.name
}

output "argocd_registry_reader_email" {
  description = "Federated Google service account impersonated by ESO to mint short-lived GAR pull tokens for Argo CD."
  value       = google_service_account.argocd_registry_reader.email
}
