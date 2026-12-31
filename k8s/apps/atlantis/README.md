# Atlantis on `kosmos-a` (`LAB-150`)

Four isolated, rootless (`PSA restricted`) **Atlantis `v0.50.0` + OpenTofu `1.11`** instances managing Tier-1 OpenTofu roots via Forgejo pull requests (`sebalabs/homelab`), reconciled by Argo CD (`AppProject/core-services`).

> Tier-0 **`tofu/aws-admin/`** (CloudTrail, OIDC, KMS root keys, GitOps Cosign publisher, DR buckets, all 7 `.sops.json` secrets, and Atlantis's own IRSA roles + IAM Permission Boundaries) intentionally remains out-of-cluster via local AWS SSO (`just tofu-aws-admin`). Zero SOPS `age` private keys are mounted in any Atlantis pod.

## Architecture & Per-Root Isolation

| Deployment | Root | AWS IRSA Role | OpenBao Role(s) | Webhook Secret |
| --- | --- | --- | --- | --- |
| `atlantis-aws` | `tofu/aws` | `sebalabs-atlantis-aws` (capped by `sebalabs-atlantis-aws-boundary`) | **None** (no token, no NetworkPolicy) | `atlantis-webhook-aws` |
| `atlantis-openbao` | `tofu/openbao` | `sebalabs-atlantis-openbao` (state `openbao/*` + KMS only) | `atlantis-openbao-plan` (RO) / `atlantis-openbao-apply` (RW) | `atlantis-webhook-openbao` |
| `atlantis-authentik` | `tofu/authentik` | `sebalabs-atlantis-authentik` (state `authentik/*` + KMS only) | `atlantis-authentik` (`kv/services/authentik/tofu` + `oidc/*`) | `atlantis-webhook-authentik` |
| `atlantis-forgejo` | `tofu/forgejo` | `sebalabs-atlantis-forgejo` (state `forgejo/*` + KMS only) | `atlantis-forgejo` (`kv/services/forgejo/tofu` + `ci/*/_placeholder`) | `atlantis-webhook-forgejo` |

- **ClusterIP-only Web UI**: Zero Gateway `HTTPRoute` or `LoadBalancer`. Inspect locks if ever needed via `kubectl --context k8s-admin -n atlantis port-forward svc/atlantis-<root> 4141:4141`.
- **Locked server-side workflows ([config.yaml](config.yaml))**: `allow_custom_workflows: false`, `allowed_overrides: []`, `autoplan.enabled: false`, `--silence-no-projects=true`, `--silence-vcs-status-no-projects=true`.
- **Authentik-backed `@sebalabs/platform-admins` & CI gates**: Every `plan` and `apply` runs `/etc/atlantis/scripts/require-platform-admin.sh` before touching OpenBao or OpenTofu:
  1. Actor (`USER_NAME`) must be an active member of Authentik-synced `@sebalabs/platform-admins` (daily `josh` and bots are rejected).
  2. `apply` requires an active, non-stale `APPROVED` review on `HEAD_COMMIT` from `@sebalabs/platform-admins` (and zero active `REQUEST_CHANGES`).
  3. `apply` verifies all `ci/woodpecker/pr/*` checks on `HEAD_COMMIT` are `success` so `automerge` succeeds atomically.
- **Credential scrubbing**: `/etc/atlantis/scripts/run-tofu.sh` unsets `ATLANTIS_GITEA_TOKEN` and `ATLANTIS_GITEA_WEBHOOK_SECRET` before invoking OpenBao or OpenTofu and revokes short-lived OpenBao tokens in an `EXIT` trap.

## Standard PR Workflow

1. Author and push changes to `tofu/<root>/` from daily `josh` and open a PR against `main` (Forgejo `CODEOWNERS` automatically requests `@sebalabs/platform-admins` review; Atlantis stays silent on open).
2. Switch to `josh_admin` (`@sebalabs/platform-admins`), review the diff, and comment `atlantis plan` (or `atlantis plan -p <root>`).
3. Once Woodpecker CI (`ci/woodpecker/pr/*`) is green and the plan looks right, submit a formal **Approve** review as `josh_admin` and comment `atlantis apply`.
4. Atlantis applies the KMS-encrypted saved planfile, posts the result, automatically merges the PR (`--automerge=true`), and deletes the source branch.
5. **Rare multi-root PRs**: Apply label `no-automerge` (`--disable-auto-merge-label=no-automerge`) so the first root does not merge before the second root applies; remove the label (or merge manually) after the final root applies.

## Break-Glass Local Fallback

If Forgejo or Atlantis is unavailable, operators can still run `just tofu-{aws,openbao,authentik,forgejo}` locally using AWS SSO `sebalabs-admin` and `k8s-admin` (client-side KMS-encrypted S3 state and native S3 lockfiles remain identical).
