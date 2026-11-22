locals {
  boot_order_paths = {
    for hostname in keys(local.r640_hosts) : hostname => abspath("${path.module}/boot-orders/${hostname}.json")
  }
  # Absence is intentional only during initial, per-host BIOS adoption.
  boot_order_hosts = {
    for hostname, host in local.r640_hosts : hostname => host
    if fileexists(local.boot_order_paths[hostname])
  }
  boot_order_documents = {
    for hostname in keys(local.boot_order_hosts) : hostname => try(jsondecode(file(local.boot_order_paths[hostname])), null)
  }
  boot_order_valid = {
    for hostname, document in local.boot_order_documents : hostname => try(
      document != null &&
      can(tolist(document)) &&
      length(document) > 0 &&
      alltrue([
        for reference in document :
        reference != null && reference == tostring(reference) &&
        can(regex("^Boot[0-9A-Fa-f]{4}$", reference))
      ]) &&
      length(distinct([for reference in document : lower(reference)])) == length(document),
      false
    )
  }
  # Keep malformed input out of the provider schema; the precondition diagnoses it.
  boot_orders = {
    for hostname, document in local.boot_order_documents : hostname => (
      local.boot_order_valid[hostname] ? tolist(document) : tolist([])
    )
  }
}

resource "redfish_boot_order" "r640" {
  for_each = local.boot_order_hosts

  redfish_server {
    redfish_alias = each.key
  }
  system_id              = "System.Embedded.1"
  boot_order             = local.boot_orders[each.key]
  reset_type             = "ForceRestart"
  reset_timeout          = 600
  boot_order_job_timeout = 1800

  # Deliberately not dependent on the BIOS collection: adoption is two reviewed
  # per-host applies, and targeting one order must not apply another host's BIOS.
  depends_on = [terraform_data.catalog]

  lifecycle {
    precondition {
      condition     = local.boot_order_valid[each.key]
      error_message = "${each.key}: ${local.boot_order_paths[each.key]} must be a nonempty JSON list of unique, non-null string BootXXXX references discovered from this server."
    }
  }
}
