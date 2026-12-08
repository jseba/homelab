persons = {
  josh_admin = {
    name        = "josh-admin"
    displayname = "Josh Seba (Admin)"
    legalname   = "Josh Seba"
    mail        = ["josh@ops.jseba.dev"]
  }
}
service_accounts = {
  tofu_kanidm = {
    name             = "tofu-kanidm"
    displayname      = "Tofu Kanidm Service Account"
    entry_managed_by = "tofu-kanidm-admins@kanidm.jseba-auth.dev"
  }
}
groups = {
  tofu_kanidm_admins = {
    name                 = "tofu-kanidm-admins"
    description          = "Tofu Kanidm API Token Admins"
    person_keys          = ["josh_admin"]
    service_account_keys = ["tofu_kanidm"]
  }
}
oidc_clients = {}
