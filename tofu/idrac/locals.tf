locals {
  inventory_path = abspath("${path.module}/../../ansible/idrac-inventory.yml")
  inventory      = yamldecode(file(local.inventory_path))
  idrac_group    = local.inventory.all.children.idracs
  idrac_hosts    = tomap(local.idrac_group.hosts)
  admin_user     = local.idrac_group.vars.idrac_admin_user
  baseline_paths = {
    for hostname in keys(local.idrac_hosts) : hostname => abspath("${path.module}/baselines/${hostname}.json")
  }
  # Failed reads/decodes remain invalid; resource preconditions give host/path errors.
  baseline_documents = {
    for hostname, filename in local.baseline_paths : hostname => try(jsondecode(file(filename)), null)
  }
  baseline_valid = {
    for hostname, document in local.baseline_documents : hostname => try(
      document != null &&
      can(keys(document)) &&
      can(tomap(document)) &&
      alltrue([for value in values(document) : value != null && value == tostring(value)]),
      false
    )
  }
  baselines = {
    for hostname, document in local.baseline_documents : hostname => {
      for name, value in try(coalesce(tomap(document), {}), {}) : name => try(tostring(value), "")
      if local.baseline_valid[hostname]
    }
  }
}

# Guard the catalog even when an empty hosts map would otherwise create no instances.
resource "terraform_data" "catalog" {
  lifecycle {
    precondition {
      condition     = length(local.idrac_hosts) > 0 && local.admin_user == "automation"
      error_message = "${local.inventory_path}: idracs must contain hosts and idrac_admin_user must be automation."
    }
    precondition {
      condition = alltrue([
        for hostname, host in local.idrac_hosts :
        can(regex("^idrac-[A-Za-z0-9]+$", hostname)) &&
        can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+$", host.ansible_host)) &&
        can(cidrhost("${host.ansible_host}/32", 0)) &&
        try(host.idrac_validate_certs == true || host.idrac_validate_certs == false, false)
      ])
      error_message = "${local.inventory_path}: every host must have an idrac service-tag name, literal IPv4 ansible_host, and explicit boolean idrac_validate_certs."
    }
    precondition {
      condition     = length(distinct([for host in local.idrac_hosts : host.ansible_host])) == length(local.idrac_hosts)
      error_message = "${local.inventory_path}: duplicate iDRAC endpoint addresses are forbidden."
    }
  }
}
