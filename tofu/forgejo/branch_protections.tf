resource "forgejo_branch_protection" "homelab_main" {
  repository_id = forgejo_repository.homelab.id
  branch_name   = "main"

  enable_push                       = false
  required_approvals                = 1
  enable_status_check               = true
  status_check_contexts             = ["ci/woodpecker/pr/*"]
  dismiss_stale_approvals           = true
  block_on_rejected_reviews         = true
  block_on_outdated_branch          = false
  block_on_official_review_requests = true
  require_signed_commits            = false
  enable_merge_whitelist            = false
  enable_approvals_whitelist        = false
}
