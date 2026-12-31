# Reference the existing sebalabs organization via data source until upstream
# svalabs/terraform-provider-forgejo#166 / #248 adds forgejo_organization import
# support (preventing any destructive recreate of sebalabs repos or OCI packages).
data "forgejo_organization" "sebalabs" {
  name = "sebalabs"
}

# Least-privilege organization teams for sebalabs.
# Do NOT manage sebalabs/Owners here, and do NOT manage memberships of Owners,
# maintainers, or platform-admins via forgejo_team_member: those memberships are
# reconciled exclusively by Authentik OIDC (--group-team-map + --group-team-map-removal).
resource "forgejo_team" "maintainers" {
  organization              = data.forgejo_organization.sebalabs.name
  name                      = "maintainers"
  description               = "Non-admin daily repository maintainers (membership synced from Authentik)"
  permission                = "read"
  includes_all_repositories = true
  can_create_org_repo       = false

  units_map = {
    "repo.code"     = "write"
    "repo.issues"   = "write"
    "repo.pulls"    = "write"
    "repo.releases" = "write"
    "repo.packages" = "read"
  }
}

resource "forgejo_team" "platform_admins" {
  organization              = data.forgejo_organization.sebalabs.name
  name                      = "platform-admins"
  description               = "CODEOWNERS and Atlantis approval team (membership synced from Authentik)"
  permission                = "read"
  includes_all_repositories = true
  can_create_org_repo       = false

  units_map = {
    "repo.code"     = "read"
    "repo.issues"   = "write"
    "repo.pulls"    = "write"
    "repo.packages" = "read"
  }
}

resource "forgejo_team" "oci_pull" {
  organization              = data.forgejo_organization.sebalabs.name
  name                      = "oci-pull"
  description               = "Read-only OCI package pull for Woodpecker CI"
  permission                = "read"
  includes_all_repositories = false
  can_create_org_repo       = false

  units_map = {
    "repo.packages" = "read"
  }
}

resource "forgejo_team_member" "oci_pull_bot" {
  team_id = forgejo_team.oci_pull.id
  user    = forgejo_user.ci_pull.login
}

resource "forgejo_team" "oci_push" {
  organization              = data.forgejo_organization.sebalabs.name
  name                      = "oci-push"
  description               = "Package-only OCI push for Woodpecker CI protected-branch publisher"
  permission                = "write"
  includes_all_repositories = false
  can_create_org_repo       = false

  units_map = {
    "repo.packages" = "write"
  }
}

resource "forgejo_team_member" "oci_push_bot" {
  team_id = forgejo_team.oci_push.id
  user    = forgejo_user.ci_push.login
}

# Non-admin automation team for Atlantis PR comments, commit statuses, and
# branch-protected automerge (zero package push, zero admin privileges).
resource "forgejo_team" "atlantis" {
  organization              = data.forgejo_organization.sebalabs.name
  name                      = "atlantis"
  description               = "Atlantis OpenTofu PR automation and branch-protected automerge"
  permission                = "read"
  includes_all_repositories = true
  can_create_org_repo       = false

  units_map = {
    "repo.code"     = "write"
    "repo.issues"   = "write"
    "repo.pulls"    = "write"
    "repo.packages" = "read"
  }
}

resource "forgejo_team_member" "atlantis_bot" {
  team_id = forgejo_team.atlantis.id
  user    = forgejo_user.atlantis_bot.login
}

# Managed via Atlantis (atlantis-forgejo, LAB-150).
