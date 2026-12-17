# OpenTofu state management

All OpenTofu roots in this repository store **client-side encrypted state** in one out-of-band Google Cloud Storage bucket (`gs://kosmos-a-tofu-state-194267936710`, project `project-1ddac4e9-eb29-4bf1-b5b`):

| Root | GCS Prefix | Client-side encryption | Wrapper |
| --- | --- | --- | --- |
| `tofu/gcp` | `gcp` | `aes_gcm` + GCP KMS (`kosmos-a-tofu-state/google-secrets`) | `just tofu-gcp` (auto-loads `tofu/gcp/tfvars.sops.json`) |
| `tofu/openbao` | `openbao` | `aes_gcm` + GCP KMS (`kosmos-a-tofu-state/openbao`) | `just tofu-openbao` (auto-loads `tofu/openbao/tfvars.sops.json`, manages OpenBao port-forward + short-lived role token) |
| `tofu/authentik` | `authentik` | `aes_gcm` + SOPS `pbkdf2` (`tofu/authentik/state-key.sops.yaml`) | `just tofu-authentik` (manages OpenBao port-forward + short-lived `authentik-tofu` token) |

All three root wrappers share [tofu/lib/tofu-common.sh](lib/tofu-common.sh):

* **In-memory SOPS loading & fail-closed live JWKS check:** `just tofu-gcp` and `just tofu-openbao` decrypt their `tfvars.sops.json` into `TF_VAR_*` without writing plaintext to disk (explicit caller `TF_VAR_*` values still override individual fields). On `plan`, `apply`, and `refresh`, `just tofu-gcp` compares `kubernetes_issuer` and `kubernetes_jwks_json` against the live cluster's `/.well-known/openid-configuration` and `/openid/v1/jwks` endpoints and fails closed on mismatch or unreachable cluster so stale signing keys are never pushed to GCP Workload Identity Federation. After a cluster rebuild, run `just gcp-refresh-jwks` to update `kubernetes_issuer` and `kubernetes_jwks_json` in `tofu/gcp/tfvars.sops.json` (set `GCP_TOFU_SKIP_LIVE_JWKS_CHECK=1` only when intentionally operating offline without cluster access).
* **Managed loopback port-forwards:** `just tofu-openbao` and `just tofu-authentik` automatically start an ephemeral `kubectl port-forward` on a free `127.0.0.1` port to `openbao/svc/openbao-active:8200` (unless `BAO_ADDR` is explicitly provided), mint and revoke their short-lived Kubernetes auth token, and tear down the port-forward on exit. `just tofu-openbao` defaults to read-only `openbao-tofu` for `plan`/`refresh` and `openbao-tofu-apply` for `apply`/`destroy`/`import` (override with `OPENBAO_TOFU_ROLE=...`). For `just tofu-authentik`, set `AUTHENTIK_TOFU_PORT_FORWARD=1` to also forward `authentik/svc/authentik-server:80` during bootstrap.

## Out-of-band bucket bootstrap

Like the `kosmos-a-tofu-state` KMS keyring, the state bucket is provisioned out-of-band so `tofu/gcp` never owns its own backend bucket. Run once (safe to re-run to verify hardening):

```bash
just tofu-bootstrap-state-bucket
```

Bucket settings:

* Uniform bucket-level access and enforced public access prevention.
* Object versioning enabled and 7-day soft delete.
* Lifecycle rule expiring noncurrent versions after 30 days while keeping at least 10 newer versions.
* **No bucket `retention_policy`**: OpenTofu creates and deletes `default.tflock` on every run; a minimum-age retention policy would block lock release.

## Migrating an existing local state to GCS

Run from the worktree containing the authoritative encrypted `terraform.tfstate` (after pulling the `backend "gcs"` change):

```bash
# tofu/gcp
just tofu-gcp init -migrate-state -lockfile=readonly

# tofu/openbao
just tofu-openbao init -migrate-state -lockfile=readonly

# tofu/authentik
just tofu-authentik init -migrate-state -lockfile=readonly
```

Verify each migrated remote object is client-side encrypted (never plaintext):

```bash
for prefix in gcp openbao authentik; do
  gcloud storage cat --project=project-1ddac4e9-eb29-4bf1-b5b \
    "gs://kosmos-a-tofu-state-194267936710/$prefix/default.tfstate" | \
    jq -e 'has("encrypted_data") and has("encryption_version") and (has("resources") | not)' >/dev/null
  echo "$prefix: encrypted OK"
done
```

Once verified, archive or securely remove the superseded local `terraform.tfstate` and `terraform.tfstate.backup` files so they cannot drift.
