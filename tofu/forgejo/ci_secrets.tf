# Automatically scaffold layered OpenBao KV v2 `_placeholder` sentinel paths under
# the `ci/` mount for shared tiers, managed organizations, and every managed
# Forgejo repository (`branches`, `protected`, `tags`).
#
# `forgejo-tofu` is restricted by OpenBao ACLs strictly to `_placeholder` leaf
# paths, so it can maintain the directory hierarchy without ever reading or
# overwriting real CI secrets seeded by operators via `openbao-publisher`.

locals {
  ci_shared_paths = toset([
    "shared/branches/_placeholder",
    "shared/protected/_placeholder",
  ])

  ci_org_names = toset([
    data.forgejo_organization.sebalabs.name,
  ])

  ci_org_paths = toset(flatten([
    for org in local.ci_org_names : [
      "orgs/${org}/branches/_placeholder",
      "orgs/${org}/protected/_placeholder",
    ]
  ]))

  # Construct `<owner>/<name>` from known attributes so `for_each` works cleanly
  # during plan even for brand-new repositories.
  ci_repo_slugs = toset([
    "${forgejo_repository.homelab.owner}/${forgejo_repository.homelab.name}",
  ])

  ci_repo_paths = toset(flatten([
    for slug in local.ci_repo_slugs : [
      "repos/${slug}/branches/_placeholder",
      "repos/${slug}/protected/_placeholder",
      "repos/${slug}/tags/_placeholder",
    ]
  ]))

  ci_placeholder_paths = setunion(
    local.ci_shared_paths,
    local.ci_org_paths,
    local.ci_repo_paths,
  )
}

resource "vault_kv_secret_v2" "ci_placeholders" {
  for_each = local.ci_placeholder_paths

  mount               = "ci"
  name                = each.value
  delete_all_versions = true

  data_json = jsonencode({
    managed_by = "tofu/forgejo"
  })
}
