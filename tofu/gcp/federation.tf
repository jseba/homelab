provider "google" {
  project = var.project_id
}

data "google_project" "this" {
  project_id = var.project_id
}

locals {
  pool_name = "projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/kosmos-a"
  subjects = {
    openbao                = "system:serviceaccount:openbao:openbao"
    openbao_eso            = "system:serviceaccount:openbao:eso-gcpsm"
    piraeus_eso            = "system:serviceaccount:piraeus-datastore:eso-gcpsm"
    cas_issuer             = "system:serviceaccount:cert-manager:google-cas-issuer"
    pilot_acme             = "system:serviceaccount:cert-manager:cert-manager"
    pilot_external_dns     = "system:serviceaccount:workload-gateway:pilot-external-dns"
    workload_gateway_eso   = "system:serviceaccount:workload-gateway:eso-gcpsm"
    authentik_eso          = "system:serviceaccount:authentik:eso-gcpsm"
    authentik_backup       = "system:serviceaccount:authentik:authentik-db"
    authentik_restore      = "system:serviceaccount:authentik-restore:authentik-db-restore"
    nautobot_eso           = "system:serviceaccount:nautobot:eso-gcpsm"
    nautobot_backup        = "system:serviceaccount:nautobot:nautobot-db"
    nautobot_restore       = "system:serviceaccount:nautobot-restore:nautobot-db-restore"
    argocd_eso             = "system:serviceaccount:argocd:eso-gcpsm"
    cluster_autoscaler_eso = "system:serviceaccount:cluster-autoscaler:eso-gcpsm"
    flux_source_controller = "system:serviceaccount:flux-system:source-controller"
    seaweedfs_backup       = "system:serviceaccount:seaweedfs:seaweedfs-db"
    seaweedfs_restore      = "system:serviceaccount:seaweedfs-restore:seaweedfs-db-restore"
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
  attribute_condition = "assertion.sub in ['${join("', '", [
    local.subjects.openbao,
    local.subjects.openbao_eso,
    local.subjects.piraeus_eso,
    local.subjects.cas_issuer,
    local.subjects.pilot_acme,
    local.subjects.pilot_external_dns,
    local.subjects.workload_gateway_eso,
    local.subjects.authentik_eso,
    local.subjects.authentik_backup,
    local.subjects.authentik_restore,
    local.subjects.nautobot_eso,
    local.subjects.nautobot_backup,
    local.subjects.nautobot_restore,
    local.subjects.argocd_eso,
    local.subjects.cluster_autoscaler_eso,
    local.subjects.flux_source_controller,
    local.subjects.seaweedfs_backup,
    local.subjects.seaweedfs_restore,
  ])}']"

  oidc {
    issuer_uri = var.kubernetes_issuer
    jwks_json  = var.kubernetes_jwks_json
  }
}

resource "google_service_account_iam_member" "pilot_acme_federation" {
  service_account_id = google_service_account.pilot_acme.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.principals.pilot_acme

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_service_account_iam_member" "pilot_external_dns_federation" {
  service_account_id = google_service_account.pilot_external_dns.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.principals.pilot_external_dns

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}
