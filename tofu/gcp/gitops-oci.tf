resource "google_artifact_registry_repository" "gitops" {
  location      = "us-central1"
  repository_id = "kosmos-gitops"
  description   = "Private OCI manifest artifacts for Kubernetes GitOps"
  format        = "DOCKER"

  docker_config {
    # Floating main tag advances alongside immutable sha-<short> tags.
    immutable_tags = false
  }

  cleanup_policies {
    id     = "keep-main-tag"
    action = "KEEP"

    condition {
      tag_state    = "TAGGED"
      tag_prefixes = ["main"]
    }
  }

  cleanup_policies {
    id     = "keep-recent-sha-tags"
    action = "KEEP"

    most_recent_versions {
      package_name_prefixes = ["homelab-manifests"]
      keep_count            = 20
    }
  }

  cleanup_policies {
    id     = "delete-untagged-manifests"
    action = "DELETE"

    condition {
      tag_state  = "UNTAGGED"
      older_than = "1209600s" # 14 days
    }
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.artifact_registry]
}

resource "google_iam_workload_identity_pool" "github_actions" {
  workload_identity_pool_id = "github-actions"
  display_name              = "GitHub Actions"
  description               = "OIDC Workload Identity Pool for GitHub Actions OCI publishing"
}

resource "google_iam_workload_identity_pool_provider" "github_actions" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github_actions.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub OIDC"

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }

  attribute_condition = "assertion.repository == \"jseba/homelab\" && assertion.ref == \"refs/heads/main\""

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_artifact_registry_repository_iam_member" "gitops_github_writer" {
  location   = google_artifact_registry_repository.gitops.location
  repository = google_artifact_registry_repository.gitops.name
  role       = "roles/artifactregistry.writer"
  member     = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions.name}/attribute.repository/jseba/homelab"

  depends_on = [google_iam_workload_identity_pool_provider.github_actions]
}

resource "google_service_account" "argocd_registry_reader" {
  account_id   = "kosmos-argocd-gar-reader"
  display_name = "Argo CD GitOps Artifact Registry reader"
}

resource "google_service_account_iam_member" "argocd_registry_reader_federation" {
  service_account_id = google_service_account.argocd_registry_reader.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.principals.argocd_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_artifact_registry_repository_iam_member" "gitops_argocd_reader" {
  location   = google_artifact_registry_repository.gitops.location
  repository = google_artifact_registry_repository.gitops.name
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.argocd_registry_reader.member
}

resource "google_artifact_registry_repository_iam_member" "gitops_flux_source_controller_reader" {
  location   = google_artifact_registry_repository.gitops.location
  repository = google_artifact_registry_repository.gitops.name
  role       = "roles/artifactregistry.reader"
  member     = local.principals.flux_source_controller

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_service_account" "cluster_autoscaler_registry_reader" {
  account_id   = "kosmos-ca-gar-reader"
  display_name = "Cluster Autoscaler Artifact Registry reader"
}

resource "google_service_account_iam_member" "cluster_autoscaler_registry_reader_federation" {
  service_account_id = google_service_account.cluster_autoscaler_registry_reader.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.principals.cluster_autoscaler_eso

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}

resource "google_artifact_registry_repository_iam_member" "gitops_cluster_autoscaler_reader" {
  location   = google_artifact_registry_repository.gitops.location
  repository = google_artifact_registry_repository.gitops.name
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.cluster_autoscaler_registry_reader.member
}
