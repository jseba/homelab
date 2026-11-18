terraform {
  encryption {
    key_provider "pbkdf2" "kanidm" {}

    method "aes_gcm" "kanidm" {
      keys = key_provider.pbkdf2.kanidm
    }

    state {
      method   = method.aes_gcm.kanidm
      enforced = true
    }

    plan {
      method   = method.aes_gcm.kanidm
      enforced = true
    }
  }
}
