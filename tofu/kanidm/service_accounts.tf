resource "kanidm_service_account" "this" {
  for_each = var.service_accounts

  name               = each.value.name
  displayname        = each.value.displayname
  entry_managed_by   = each.value.entry_managed_by
  mail               = each.value.mail == null ? null : length(each.value.mail) == 0 ? null : each.value.mail
  valid_from         = each.value.valid_from
  expire_at          = each.value.expire_at
  generate_api_token = each.value.generate_api_token
}
