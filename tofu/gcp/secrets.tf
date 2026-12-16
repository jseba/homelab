locals {
  tls_secret_principals = {
    kosmos-a-openbao-server-tls              = local.principals.openbao_eso
    kosmos-a-linstor-controller-internal-tls = local.principals.piraeus_eso
    kosmos-a-linstor-satellite-internal-tls  = local.principals.piraeus_eso
  }
  linstor_tls_secret_files = {
    kosmos-a-linstor-controller-internal-tls = "${path.module}/linstor-controller-internal-tls.sops.json"
    kosmos-a-linstor-satellite-internal-tls  = "${path.module}/linstor-satellite-internal-tls.sops.json"
  }
  linstor_tls_managed = {
    for secret_id, file in local.linstor_tls_secret_files : secret_id => file
    if fileexists(file)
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
    # The "active" alias is updated after each secret version is created to avoid
    # a parent/child cycle on fresh cluster bootstrap.
    ignore_changes = [version_aliases]
  }
}

resource "google_secret_manager_secret_version" "linstor_tls" {
  for_each = local.linstor_tls_managed

  secret = google_secret_manager_secret.tls[each.key].id
  secret_data_wo = (
    each.key == "kosmos-a-linstor-controller-internal-tls"
    ? var.linstor_controller_internal_tls_json
    : var.linstor_satellite_internal_tls_json
  )
  secret_data_wo_version = filesha256(each.value)
  # Retain prior versions in GCP so the "active" alias can be rolled back immediately.
  deletion_policy = "ABANDON"

  lifecycle {
    create_before_destroy = true
  }
}

resource "terraform_data" "linstor_tls_active_alias" {
  for_each = local.linstor_tls_managed

  triggers_replace = [
    google_secret_manager_secret.tls[each.key].secret_id,
    google_secret_manager_secret_version.linstor_tls[each.key].version,
  ]

  provisioner "local-exec" {
    command = "gcloud secrets update \"$SECRET_ID\" --project=\"$GCP_PROJECT\" --update-version-aliases=\"active=$SECRET_VERSION\""
    environment = {
      GCP_PROJECT    = var.project_id
      SECRET_ID      = google_secret_manager_secret.tls[each.key].secret_id
      SECRET_VERSION = google_secret_manager_secret_version.linstor_tls[each.key].version
    }
  }
}

resource "google_secret_manager_secret_iam_member" "tls_accessor" {
  for_each  = local.tls_secret_principals
  secret_id = google_secret_manager_secret.tls[each.key].id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_secret_manager_secret_iam_member" "linstor_tls_operator" {
  for_each = {
    for pair in setproduct(keys(local.linstor_tls_secret_files), [
      "roles/secretmanager.secretVersionAdder",
      "roles/secretmanager.secretAccessor",
      ]) : "${pair[0]}:${pair[1]}" => {
      secret_id = pair[0]
      role      = pair[1]
    }
  }

  secret_id = google_secret_manager_secret.tls[each.value.secret_id].id
  role      = each.value.role
  member    = var.omni_operator_member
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
