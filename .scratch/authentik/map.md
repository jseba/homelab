# Authentik rollout

## Decisions-so-far

- Recover Authentik from the off-cluster PostgreSQL archive and the age-encrypted signing-key escrow. LAB-13 verified the pinned app in an isolated clone and added private HTTPS and backup monitoring. [LAB-13 evidence](issues/09-validate-https-and-restore.md#answer)
- Grafana is the first Authentik OIDC client. It uses the private workload Gateway, an exact HTTPS callback, PKCE, Viewer access for Authentik sign-ins, and the built-in administrator fallback. [LAB-14 evidence](issues/10-operator-pilot-oidc.md#private-workload-endpoint)
- Kanidm had zero configured application consumers and was retired. Its final database passed an isolated restore and is retained with the server package and configuration in age-encrypted iCloud escrow. Authentik, Grafana, and independent Omni access passed after cleanup. [LAB-15 retirement record](issues/11-operator-transition-from-kanidm.md#answer)
