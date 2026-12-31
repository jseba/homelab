# Canonical homelab repository (object_format=sha256 enforced server-side via
# [repository] DEFAULT_OBJECT_FORMAT = sha256 in k8s/apps/forgejo/workload.yaml).
# All repo settings are declared explicitly to prevent post-import resets
# (svalabs/terraform-provider-forgejo#263).
#
# Note: GitHub push-mirroring (sebalabs/homelab -> github.com/jseba/homelab) is
# unsupported by svalabs/forgejo v1.7.1 (issue #108) and remains managed via
# OpenBao kv/services/forgejo/mirror.
resource "forgejo_repository" "homelab" {
  owner              = data.forgejo_organization.sebalabs.name
  name               = "homelab"
  description        = "SebaLabs homelab infrastructure & GitOps manifests"
  private            = true
  default_branch     = "main"
  archived           = false
  archive_on_destroy = true

  has_actions       = false
  has_issues        = true
  has_packages      = true
  has_projects      = false
  has_pull_requests = true
  has_releases      = true
  has_wiki          = false

  # Keep merge commits enabled so Atlantis v0.50.0 automerge (Gitea MergeStyleMerge)
  # succeeds while human PRs default to fast-forward-only in the Forgejo UI.
  allow_merge_commits               = true
  allow_squash_merge                = true
  allow_rebase                      = true
  allow_rebase_explicit             = false
  allow_fast_forward_only_merge     = true
  allow_rebase_update               = true
  allow_manual_merge                = false
  autodetect_manual_merge           = false
  default_allow_maintainer_edit     = false
  default_delete_branch_after_merge = true
  default_merge_style               = "fast-forward-only"
  default_update_style              = "merge"
  ignore_whitespace_conflicts       = false
}
