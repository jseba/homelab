# Authentik rollout

## Decisions-so-far

- Recover Authentik from the off-cluster PostgreSQL archive and the age-encrypted signing-key escrow. LAB-13 verified the pinned app in an isolated clone and added private HTTPS and backup monitoring. [LAB-13 evidence](issues/09-validate-https-and-restore.md#answer)
- Grafana is the first Authentik OIDC client. It uses the private workload Gateway, an exact HTTPS callback, PKCE, Viewer access for Authentik sign-ins, and the built-in administrator fallback. [LAB-14 evidence](issues/10-operator-pilot-oidc.md#private-workload-endpoint)
