output "wif_audience" {
  description = "Audience for Kubernetes service account tokens exchanged with Google STS."
  value       = "//iam.googleapis.com/${local.pool_name}/providers/${google_iam_workload_identity_pool_provider.kubernetes.workload_identity_pool_provider_id}"
}

output "openbao_backups_bucket" {
  description = "Bucket for client-side encrypted OpenBao backups and matching nonsecret configuration."
  value       = google_storage_bucket.openbao_backups.name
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
