ephemeral "sops_file" "kanidm" {
  source_file = abspath(var.secrets_file)
}

provider "kanidm" {
  url                  = var.kanidm_url
  token                = ephemeral.sops_file.kanidm.data["kanidm_token"]
  insecure_skip_verify = false
}
