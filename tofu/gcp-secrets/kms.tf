resource "google_kms_key_ring" "secrets" {
  name     = "kosmos-a-secrets"
  location = "global"
}

resource "google_kms_crypto_key" "openbao_seal" {
  name     = "openbao-seal"
  key_ring = google_kms_key_ring.secrets.id
  purpose  = "ENCRYPT_DECRYPT"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_project_iam_custom_role" "openbao_seal" {
  role_id = "KosmosOpenBaoSeal"
  title   = "OpenBao seal"
  permissions = [
    "cloudkms.cryptoKeyVersions.useToEncrypt",
    "cloudkms.cryptoKeyVersions.useToDecrypt",
    "cloudkms.cryptoKeys.get",
  ]
}

resource "google_kms_crypto_key_iam_member" "openbao_seal" {
  crypto_key_id = google_kms_crypto_key.openbao_seal.id
  role          = google_project_iam_custom_role.openbao_seal.name
  member        = local.principals.openbao

  depends_on = [google_iam_workload_identity_pool_provider.kubernetes]
}
