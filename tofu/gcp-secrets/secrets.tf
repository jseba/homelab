locals {
  tls_secret_principals = {
    kosmos-a-openbao-server-tls              = local.principals.openbao_eso
    kosmos-a-linstor-controller-internal-tls = local.principals.piraeus_eso
    kosmos-a-linstor-satellite-internal-tls  = local.principals.piraeus_eso
  }
}

resource "google_secret_manager_secret" "tls" {
  for_each  = local.tls_secret_principals
  secret_id = each.key

  replication {
    auto {}
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_secret_manager_secret_iam_member" "tls_accessor" {
  for_each  = local.tls_secret_principals
  secret_id = google_secret_manager_secret.tls[each.key].id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_secret_manager_secret" "artifact" {
  for_each  = var.artifact_secrets
  secret_id = each.key

  replication {
    auto {}
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_secret_manager_secret_iam_member" "artifact_accessor" {
  for_each  = var.artifact_secrets
  secret_id = google_secret_manager_secret.artifact[each.key].id
  role      = "roles/secretmanager.secretAccessor"
  member    = var.omni_operator_member
}
