# OpenTofu state management

All OpenTofu roots in this repository store **client-side encrypted state** in one out-of-band Google Cloud Storage bucket (`gs://kosmos-a-tofu-state-194267936710`, project `project-1ddac4e9-eb29-4bf1-b5b`):

| Root | GCS Prefix | Client-side encryption | Wrapper |
| --- | --- | --- | --- |
| `tofu/gcp` | `gcp` | `aes_gcm` + GCP KMS (`kosmos-a-tofu-state/google-secrets`) | `just tofu-gcp` |
| `tofu/openbao` | `openbao` | `aes_gcm` + GCP KMS (`kosmos-a-tofu-state/openbao`) | `tofu -chdir=tofu/openbao` |
| `tofu/authentik` | `authentik` | `aes_gcm` + SOPS `pbkdf2` (`tofu/authentik/state-key.sops.yaml`) | `just tofu-authentik` |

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
export TF_VAR_state_kms_key=projects/project-1ddac4e9-eb29-4bf1-b5b/locations/global/keyRings/kosmos-a-tofu-state/cryptoKeys/google-secrets
just tofu-gcp init -migrate-state -lockfile=readonly

# tofu/openbao
export TF_VAR_state_kms_key=projects/project-1ddac4e9-eb29-4bf1-b5b/locations/global/keyRings/kosmos-a-tofu-state/cryptoKeys/openbao
tofu -chdir=tofu/openbao init -migrate-state -lockfile=readonly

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
