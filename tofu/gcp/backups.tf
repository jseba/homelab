resource "google_storage_bucket" "openbao_backups" {
  name                        = "kosmos-a-openbao-backups-${data.google_project.this.number}"
  location                    = "us-central1"
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  lifecycle {
    prevent_destroy = true
  }
}
