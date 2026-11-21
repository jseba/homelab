terraform {
  encryption {
    key_provider "pbkdf2" "idrac" {}

    method "aes_gcm" "idrac" {
      keys = key_provider.pbkdf2.idrac
    }

    state {
      method   = method.aes_gcm.idrac
      enforced = true
    }

    plan {
      method   = method.aes_gcm.idrac
      enforced = true
    }
  }
}
