resource "google_dns_managed_zone" "workload_apps" {
  name        = "kosmos-workload-apps"
  dns_name    = "apps.jseba.dev."
  description = "Delegated public DNS for Kosmos workload endpoints"
  visibility  = "public"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_service_account" "pilot_acme" {
  account_id   = "kosmos-pilot-acme"
  display_name = "Kosmos pilot ACME DNS-01"
}

resource "google_project_iam_custom_role" "pilot_acme_dns" {
  role_id = "kosmosPilotAcmeDns"
  title   = "Kosmos pilot ACME DNS-01"
  stage   = "GA"
  permissions = [
    "dns.changes.create",
    "dns.changes.get",
    "dns.resourceRecordSets.create",
    "dns.resourceRecordSets.delete",
    "dns.resourceRecordSets.list",
    "dns.resourceRecordSets.update",
  ]
}

resource "google_dns_managed_zone_iam_member" "pilot_acme_dns" {
  managed_zone = google_dns_managed_zone.workload_apps.name
  role         = google_project_iam_custom_role.pilot_acme_dns.name
  member       = google_service_account.pilot_acme.member
}

resource "google_service_account" "pilot_external_dns" {
  account_id   = "kosmos-pilot-external-dns"
  display_name = "Kosmos pilot ExternalDNS"
}

resource "google_project_iam_custom_role" "pilot_external_dns_discovery" {
  role_id     = "kosmosPilotExternalDnsDiscovery"
  title       = "Kosmos pilot ExternalDNS zone discovery"
  permissions = ["dns.managedZones.list"]
}

resource "google_project_iam_member" "pilot_external_dns_discovery" {
  project = var.project_id
  role    = google_project_iam_custom_role.pilot_external_dns_discovery.name
  member  = google_service_account.pilot_external_dns.member
}

resource "google_project_iam_custom_role" "pilot_external_dns_records" {
  role_id = "kosmosPilotExternalDnsRecords"
  title   = "Kosmos pilot ExternalDNS record upserts"
  permissions = [
    "dns.changes.create",
    "dns.changes.get",
    "dns.resourceRecordSets.create",
    "dns.resourceRecordSets.list",
    "dns.resourceRecordSets.update",
  ]
}

resource "google_dns_managed_zone_iam_member" "pilot_external_dns_records" {
  managed_zone = google_dns_managed_zone.workload_apps.name
  role         = google_project_iam_custom_role.pilot_external_dns_records.name
  member       = google_service_account.pilot_external_dns.member
}
