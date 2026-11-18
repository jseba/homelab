output "person_ids" {
  value = { for key, person in kanidm_person.this : key => person.id }
}

output "group_ids" {
  value = { for key, group in kanidm_group.this : key => group.id }
}

output "service_account_ids" {
  value = { for key, account in kanidm_service_account.this : key => account.id }
}

output "oidc_client_ids" {
  value = merge(
    { for key, client in kanidm_oauth2_basic.confidential : key => client.id },
    { for key, client in kanidm_oauth2_public.public : key => client.id },
  )
}

output "person_credential_reset_tokens" {
  value     = { for key, person in kanidm_person.this : key => person.initial_credential_reset_token if person.initial_credential_reset_token != null }
  sensitive = true
}

output "service_account_api_tokens" {
  value     = { for key, account in kanidm_service_account.this : key => account.api_token if account.api_token != null }
  sensitive = true
}

output "oidc_client_secrets" {
  value     = { for key, client in kanidm_oauth2_basic.confidential : key => client.client_secret if client.client_secret != null }
  sensitive = true
}
