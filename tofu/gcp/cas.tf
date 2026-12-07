resource "google_privateca_ca_pool" "openbao" {
  name            = "kosmos-a-openbao"
  location        = "us-central1"
  tier            = "DEVOPS"
  deletion_policy = "PREVENT"

  issuance_policy {
    maximum_lifetime = "2592000s"

    identity_constraints {
      allow_subject_passthrough           = false
      allow_subject_alt_names_passthrough = true
      cel_expression {
        expression = <<-CEL
          subject_alt_names.size() > 0 && subject_alt_names.all(san,
            (san.type == DNS && san.value in [
              'openbao-active.openbao.svc',
              'openbao-0.openbao-internal.openbao.svc',
              'openbao-1.openbao-internal.openbao.svc',
              'openbao-2.openbao-internal.openbao.svc'
            ]) || (san.type == IP_ADDRESS && san.value == '127.0.0.1'))
        CEL
      }
    }

    baseline_values {
      ca_options {
        is_ca = false
      }
      key_usage {
        base_key_usage {
          digital_signature = true
          key_encipherment  = true
        }
        extended_key_usage {
          server_auth = true
        }
      }
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_privateca_certificate_authority" "openbao" {
  pool                     = google_privateca_ca_pool.openbao.name
  location                 = google_privateca_ca_pool.openbao.location
  certificate_authority_id = "kosmos-a-openbao"
  type                     = "SELF_SIGNED"
  lifetime                 = "315360000s"
  deletion_protection      = true
  deletion_policy          = "PREVENT"

  config {
    subject_config {
      subject {
        common_name = "kosmos-a-openbao"
      }
    }
    x509_config {
      ca_options {
        is_ca                       = true
        zero_max_issuer_path_length = true
      }
      key_usage {
        base_key_usage {
          cert_sign = true
          crl_sign  = true
        }
        extended_key_usage {}
      }
    }
  }

  key_spec {
    algorithm = "RSA_PKCS1_4096_SHA256"
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_privateca_ca_pool_iam_member" "openbao_issuer" {
  ca_pool = google_privateca_ca_pool.openbao.id
  role    = "roles/privateca.certificateRequester"
  member  = local.principals.cas_issuer

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}
