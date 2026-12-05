provider "google" {
  project = var.project_id
}

data "google_project" "this" {
  project_id = var.project_id
}

locals {
  pool_name = "projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/kosmos-a"
  subjects = {
    openbao     = "system:serviceaccount:openbao:openbao"
    openbao_eso = "system:serviceaccount:openbao:eso-gcpsm"
    piraeus_eso = "system:serviceaccount:piraeus-datastore:eso-gcpsm"
    cas_issuer  = "system:serviceaccount:cert-manager:google-cas-issuer"
  }
  principals = { for name, subject in local.subjects : name => "principal://iam.googleapis.com/${local.pool_name}/subject/${subject}" }
}

resource "google_iam_workload_identity_pool" "kubernetes" {
  workload_identity_pool_id = "kosmos-a"
  display_name              = "kosmos-a"
}

resource "google_iam_workload_identity_pool_provider" "kubernetes" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.kubernetes.workload_identity_pool_id
  workload_identity_pool_provider_id = "kubernetes"
  attribute_mapping = {
    "google.subject" = "assertion.sub"
  }
  attribute_condition = "assertion.sub in ['system:serviceaccount:openbao:openbao', 'system:serviceaccount:openbao:eso-gcpsm', 'system:serviceaccount:piraeus-datastore:eso-gcpsm', 'system:serviceaccount:cert-manager:google-cas-issuer']"

  oidc {
    issuer_uri = var.kubernetes_issuer
    jwks_json  = var.kubernetes_jwks_json
  }
}
