resource "kanidm_group" "this" {
  for_each = var.groups

  name             = each.value.name
  description      = each.value.description
  mail             = each.value.mail == null ? null : length(each.value.mail) == 0 ? null : each.value.mail
  entry_managed_by = each.value.entry_managed_by
  members = setunion(
    toset([for key in each.value.person_keys : kanidm_person.this[key].id]),
    toset([for key in each.value.service_account_keys : kanidm_service_account.this[key].id]),
    each.value.existing_member_ids,
  )
}
