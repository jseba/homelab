# Non-human Forgejo CI service accounts managed declaratively by OpenTofu.
# Human OIDC accounts (josh, josh_admin) are owned by Authentik, break-glass
# forgejo-admin is owned by k8s/apps/forgejo/workload.yaml (init-bootstrap), and
# forgejo-tofu itself is provisioned out-of-band via scripts/provision-forgejo-tofu.sh.
#
# PAT minting remains in scripts/provision-forgejo-oci-*.sh (storing tokens in OpenBao)
# because Forgejo forbids creating PATs via PAT auth and svalabs/forgejo does not yet
# support write-only token attributes.

resource "random_password" "ci_pull" {
  length  = 32
  special = false
}

resource "forgejo_user" "ci_pull" {
  login                 = "forgejo-ci-pull"
  login_name            = "forgejo-ci-pull"
  email                 = "forgejo-ci-pull@sebalabs.internal"
  full_name             = "Woodpecker CI Read-Only OCI Pull"
  password              = random_password.ci_pull.result
  active                = true
  admin                 = false
  must_change_password  = false
  prohibit_login        = false
  restricted            = false
  visibility            = "private"
  deactivate_on_destroy = true

  lifecycle {
    ignore_changes = [password, must_change_password]
  }
}

resource "random_password" "ci_push" {
  length  = 32
  special = false
}

resource "forgejo_user" "ci_push" {
  login                 = "forgejo-ci-push"
  login_name            = "forgejo-ci-push"
  email                 = "forgejo-ci-push@sebalabs.internal"
  full_name             = "Woodpecker CI Protected-Branch OCI Push"
  password              = random_password.ci_push.result
  active                = true
  admin                 = false
  must_change_password  = false
  prohibit_login        = false
  restricted            = false
  visibility            = "private"
  deactivate_on_destroy = true

  lifecycle {
    ignore_changes = [password, must_change_password]
  }
}

resource "random_password" "atlantis_bot" {
  length  = 32
  special = false
}

resource "forgejo_user" "atlantis_bot" {
  login                 = "atlantis-bot"
  login_name            = "atlantis-bot"
  email                 = "atlantis-bot@sebalabs.internal"
  full_name             = "Atlantis OpenTofu Automation"
  password              = random_password.atlantis_bot.result
  active                = true
  admin                 = false
  must_change_password  = false
  prohibit_login        = false
  restricted            = false
  visibility            = "private"
  deactivate_on_destroy = true

  lifecycle {
    ignore_changes = [password, must_change_password]
  }
}
