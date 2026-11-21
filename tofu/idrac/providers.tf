variable "secrets_file" {
  description = "SOPS-encrypted iDRAC credentials; relative paths are resolved from this root."
  type        = string
  default     = "../../ansible/group_vars/idracs.sops.yaml"
}

ephemeral "sops_file" "idrac" {
  source_file = abspath(var.secrets_file)
}

provider "redfish" {
  redfish_servers = {
    for hostname, host in local.idrac_hosts : hostname => {
      endpoint     = "https://${host.ansible_host}"
      user         = local.admin_user
      password     = ephemeral.sops_file.idrac.data["idrac_credentials.${hostname}.admin_password"]
      ssl_insecure = !host.idrac_validate_certs
    }
  }
}
