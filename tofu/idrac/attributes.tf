resource "redfish_dell_idrac_attributes" "this" {
  for_each = local.idrac_hosts

  redfish_server {
    redfish_alias = each.key
  }
  attributes = local.baselines[each.key]

  depends_on = [terraform_data.catalog]

  lifecycle {
    precondition {
      condition     = fileexists(local.baseline_paths[each.key])
      error_message = "${each.key}: missing baseline ${local.baseline_paths[each.key]}; capture it through the explicit Ansible idrac_baseline workflow before adoption."
    }
    precondition {
      condition     = local.baseline_valid[each.key]
      error_message = "${each.key}: ${local.baseline_paths[each.key]} must be a JSON object containing only non-null string attribute values."
    }
    precondition {
      condition     = length(local.baselines[each.key]) > 0
      error_message = "${each.key}: ${local.baseline_paths[each.key]} must not be an empty attribute map."
    }
    precondition {
      condition     = alltrue([for name in keys(local.baselines[each.key]) : !startswith(lower(name), "users.")])
      error_message = "${each.key}: ${local.baseline_paths[each.key]} contains Users.* account attributes; accounts are exclusively owned by Ansible."
    }
  }
}
