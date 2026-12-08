variable "kanidm_url" {
  type    = string
  default = "https://kanidm.jseba-auth.dev"
}

variable "secrets_file" {
  type    = string
  default = "secrets.sops.yaml"
}

variable "persons" {
  type = map(object({
    name                                    = string
    displayname                             = string
    legalname                               = optional(string)
    mail                                    = optional(list(string))
    valid_from                              = optional(string)
    expire_at                               = optional(string)
    generate_initial_credential_reset_token = optional(bool, false)
    initial_credential_reset_token_ttl      = optional(number, 3600)
  }))
  default = {}
}

variable "service_accounts" {
  type = map(object({
    name               = string
    displayname        = string
    entry_managed_by   = string
    mail               = optional(list(string))
    valid_from         = optional(string)
    expire_at          = optional(string)
    generate_api_token = optional(bool, false)
  }))
  default = {}
}

variable "groups" {
  type = map(object({
    name                 = string
    description          = optional(string)
    mail                 = optional(list(string))
    entry_managed_by     = optional(string)
    person_keys          = optional(set(string), [])
    service_account_keys = optional(set(string), [])
    existing_member_ids  = optional(set(string), [])
  }))
  default = {}

  validation {
    condition = alltrue([for group in values(var.groups) :
      length(setsubtract(group.person_keys, toset(keys(var.persons)))) == 0 &&
      length(setsubtract(group.service_account_keys, toset(keys(var.service_accounts)))) == 0
    ])
    error_message = "Each group person and service account key must exist in its corresponding catalog."
  }
}

variable "oidc_clients" {
  type = map(object({
    name                               = string
    displayname                        = string
    origin                             = string
    type                               = string
    redirect_uris                      = optional(set(string), [])
    prefer_short_username              = optional(bool, false)
    allow_insecure_client_disable_pkce = optional(bool, false)
    jwt_legacy_crypto_enable           = optional(bool, false)
    scope_maps                         = optional(map(set(string)), {})
    supplemental_scope_maps            = optional(map(set(string)), {})
    claim_maps = optional(list(object({
      group_key = string
      name      = string
      join      = string
      values    = set(string)
    })), [])
  }))
  default = {}

  validation {
    condition = alltrue([for client in values(var.oidc_clients) :
      contains(["confidential", "public"], client.type) &&
      alltrue([for claim in client.claim_maps : contains(["csv", "ssv", "array"], claim.join)]) &&
      alltrue([for group_key in concat(keys(client.scope_maps), keys(client.supplemental_scope_maps), [for claim in client.claim_maps : claim.group_key]) : contains(keys(var.groups), group_key)])
    ])
    error_message = "OIDC clients require a valid type, valid claim joins, and group keys present in groups."
  }
}
