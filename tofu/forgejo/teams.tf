# Reference the existing sebalabs organization via data source until upstream
# svalabs/terraform-provider-forgejo#166 / #248 adds forgejo_organization import
# support (preventing any destructive recreate of sebalabs repos or OCI packages).
data "forgejo_organization" "sebalabs" {
  name = "sebalabs"
}

# Least-privilege OCI package teams for Woodpecker CI.
# Do NOT manage sebalabs/Owners here: Owners membership is reconciled declaratively
# by Authentik OIDC (--group-team-map + --group-team-map-removal).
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
