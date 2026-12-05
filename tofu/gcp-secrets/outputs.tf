output "wif_audience" {
  description = "Audience for Kubernetes service account tokens exchanged with Google STS."
  value       = "//iam.googleapis.com/${local.pool_name}/providers/${google_iam_workload_identity_pool_provider.kubernetes.workload_identity_pool_provider_id}"
}

output "openbao_backups_bucket" {
  description = "Bucket for client-side encrypted OpenBao backups and matching nonsecret configuration."
  value       = google_storage_bucket.openbao_backups.name
}
