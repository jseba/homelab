#!/usr/bin/env bash
# Idempotently create and harden the out-of-band GCS bucket for OpenTofu state.
# Run from the repository root with a GCP identity that can manage buckets in the project.
set -euo pipefail
set +x
umask 077

project=${GCP_PROJECT:-project-1ddac4e9-eb29-4bf1-b5b}
bucket_name=${TOFU_STATE_BUCKET:-kosmos-a-tofu-state-194267936710}
location=${TOFU_STATE_LOCATION:-us-central1}
bucket="gs://${bucket_name}"

for cmd in gcloud jq mktemp; do
  command -v "$cmd" >/dev/null || { echo "Missing command: $cmd" >&2; exit 1; }
done

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

# Keep at least 10 newer versions and retain noncurrent versions for 30 days so
# state rollback history is preserved while superseded .tflock/state versions expire.
# Do NOT set a bucket retention_policy: OpenTofu deletes default.tflock on unlock.
cat >"$work/lifecycle.json" <<'EOF'
{
  "rule": [
    {
      "action": { "type": "Delete" },
      "condition": {
        "isLive": false,
        "daysSinceNoncurrentTime": 30,
        "numNewerVersions": 10
      }
    }
  ]
}
EOF

if ! gcloud storage buckets describe "$bucket" --project="$project" >/dev/null 2>&1; then
  gcloud storage buckets create "$bucket" \
    --project="$project" \
    --location="$location" \
    --default-storage-class=STANDARD \
    --uniform-bucket-level-access \
    --public-access-prevention \
    --soft-delete-duration=7d
fi

gcloud storage buckets update "$bucket" \
  --project="$project" \
  --uniform-bucket-level-access \
  --public-access-prevention \
  --versioning \
  --soft-delete-duration=7d \
  --lifecycle-file="$work/lifecycle.json"

gcloud storage buckets describe "$bucket" --project="$project" \
  --format='yaml(name,location,default_storage_class,uniform_bucket_level_access,public_access_prevention,versioning_enabled,soft_delete_policy.retentionDurationSeconds,retention_policy,lifecycle_config.rule)'
