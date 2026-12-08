# Authentik rollout

## Decisions-so-far

- Recover Authentik from the off-cluster PostgreSQL archive and the age-encrypted signing-key escrow. LAB-13 verified the pinned app in an isolated clone and added private HTTPS and backup monitoring. [LAB-13 evidence](issues/09-validate-https-and-restore.md#answer)
