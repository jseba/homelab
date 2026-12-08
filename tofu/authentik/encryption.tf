terraform {
  encryption {
    key_provider "pbkdf2" "authentik" {}

    method "aes_gcm" "authentik" {
      keys = key_provider.pbkdf2.authentik
    }

    state {
      method   = method.aes_gcm.authentik
      enforced = true
    }

    plan {
      method   = method.aes_gcm.authentik
      enforced = true
    }
  }
}
