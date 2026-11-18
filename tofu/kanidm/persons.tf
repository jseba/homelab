resource "kanidm_person" "this" {
  for_each = var.persons

  name                                    = each.value.name
  displayname                             = each.value.displayname
  legalname                               = each.value.legalname
  mail                                    = each.value.mail == null ? null : length(each.value.mail) == 0 ? null : each.value.mail
  valid_from                              = each.value.valid_from
  expire_at                               = each.value.expire_at
  generate_initial_credential_reset_token = each.value.generate_initial_credential_reset_token
  initial_credential_reset_token_ttl      = each.value.initial_credential_reset_token_ttl
  name_management                         = "managed"
  display_management                      = "managed"
  legalname_management                    = "managed"
}
