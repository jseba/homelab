locals {
  inventory_path = abspath("${path.module}/../../ansible/idrac-inventory.yml")
  inventory      = yamldecode(file(local.inventory_path))
  idrac_group    = local.inventory.all.children.idracs
  # Preserve YAML booleans when R640-only metadata makes host objects heterogeneous.
  idrac_hosts    = local.idrac_group.hosts
  admin_user     = local.idrac_group.vars.idrac_admin_user
  r640_hosts = {
    for hostname, host in local.idrac_hosts : hostname => host
    if try(host.idrac_model == "R640", false)
  }
  r640_group    = try(local.idrac_group.children.idrac_r640, {})
  r640_members  = try(toset(keys(local.r640_group.hosts)), toset([]))
  r640_boot_nic = try(local.r640_group.vars.idrac_boot_nic, "")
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
    precondition {
      condition     = length(local.r640_hosts) > 0 && toset(keys(local.r640_hosts)) == local.r640_members
      error_message = "${local.inventory_path}: idrac_r640 membership must exactly match the flat catalog's R640 hosts."
    }
    precondition {
      condition = alltrue([
        for host in local.r640_hosts : try(
          host.idrac_boot_mac == tostring(host.idrac_boot_mac) &&
          can(regex("^[0-9A-Fa-f][02468AaCcEe](:[0-9A-Fa-f]{2}){5}$", host.idrac_boot_mac)) &&
          lower(host.idrac_boot_mac) != "00:00:00:00:00:00" &&
          lower(host.idrac_boot_mac) != lower(host.idrac_mac) &&
          host.idrac_system_uuid == tostring(host.idrac_system_uuid) &&
          can(regex("^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$", host.idrac_system_uuid)) &&
          lower(host.idrac_system_uuid) != "00000000-0000-0000-0000-000000000000",
          false
        )
      ])
      error_message = "${local.inventory_path}: each R640 requires a full unicast host boot MAC distinct from its iDRAC MAC and a nonzero system UUID."
    }
    precondition {
      condition = try(
        length(distinct([for host in local.r640_hosts : lower(host.idrac_boot_mac)])) == length(local.r640_hosts) &&
        length(distinct([for host in local.r640_hosts : lower(host.idrac_system_uuid)])) == length(local.r640_hosts),
        false
      )
      error_message = "${local.inventory_path}: R640 boot MACs and system UUIDs must each be unique."
    }
    precondition {
      condition     = can(regex("^NIC\\.[A-Za-z0-9_.-]+$", local.r640_boot_nic))
      error_message = "${local.inventory_path}: idrac_r640.vars.idrac_boot_nic must name the selected NIC FQDD."
    }
  }
}
