#!/usr/bin/env bash
set -euo pipefail
umask 077

source_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
output_dir=${1:?Usage: bash omni/nautobot/render.sh OUTPUT_DIRECTORY}

: "${GCP_PROJECT:?Set the Google project ID}"
: "${WIF_AUDIENCE:?Set the audience from the tofu/gcp output}"
: "${NAUTOBOT_BACKUP_BUCKET:?Set the bucket name from the tofu/gcp output}"
NAUTOBOT_SECRET_VERSION=${NAUTOBOT_SECRET_VERSION:-}

if [[ ! "$GCP_PROJECT" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ||
      ( -n "$NAUTOBOT_SECRET_VERSION" && ! "$NAUTOBOT_SECRET_VERSION" =~ ^[1-9][0-9]*$ ) ]]; then
  echo 'Expected a Google project ID and, when supplied, a positive numeric Secret Manager version.' >&2
  exit 1
fi
if [[ ! "$WIF_AUDIENCE" =~ ^//iam\.googleapis\.com/projects/([0-9]+)/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes$ ||
      "$NAUTOBOT_BACKUP_BUCKET" != "kosmos-a-nautobot-backups-${BASH_REMATCH[1]}" ]]; then
  echo 'The Kosmos WIF audience and backup bucket must use the same Google project number.' >&2
  exit 1
fi

export GCP_PROJECT WIF_AUDIENCE NAUTOBOT_BACKUP_BUCKET NAUTOBOT_SECRET_VERSION
export NAUTOBOT_ADC_BASE64
NAUTOBOT_ADC_BASE64=$(jq -cn --arg audience "$WIF_AUDIENCE" '{
  type: "external_account",
  audience: $audience,
  subject_token_type: "urn:ietf:params:oauth:token-type:jwt",
  token_url: "https://sts.googleapis.com/v1/token",
  credential_source: {file: "/projected/google-wif/token"}
}' | base64 | tr -d '\n')

mkdir "$output_dir"
yq '
  (select(.kind == "SecretStore").spec.provider.gcpsm.projectID) = strenv(GCP_PROJECT) |
  (select(.kind == "SecretStore").spec.provider.gcpsm.auth.workloadIdentityFederation.audience) = strenv(WIF_AUDIENCE) |
  (select(.kind == "SecretStore").spec.provider.gcpsm.auth.workloadIdentityFederation.serviceAccountRef.audiences[0]) = strenv(WIF_AUDIENCE)
' "$source_dir/secret-store.yaml" > "$output_dir/secret-store.yaml"
if [[ -n "$NAUTOBOT_SECRET_VERSION" ]]; then
  yq '.spec.data[0].remoteRef.version = strenv(NAUTOBOT_SECRET_VERSION)' \
    "$source_dir/secret-key.yaml" > "$output_dir/secret-key.yaml"
fi
yq '.data."credentials.json" = strenv(NAUTOBOT_ADC_BASE64)' \
  "$source_dir/backup-credentials.yaml" > "$output_dir/backup-adc.yaml"
yq '.metadata.namespace = "nautobot-restore"' \
  "$output_dir/backup-adc.yaml" > "$output_dir/restore-adc.yaml"

yq '
  select(.kind == "ObjectStore") |
  .spec.configuration.destinationPath = ("gs://" + strenv(NAUTOBOT_BACKUP_BUCKET) + "/postgres") |
  .spec.instanceSidecarConfiguration.env[0].value = strenv(GCP_PROJECT)
' "$source_dir/backup.yaml" > "$output_dir/object-store.yaml"
yq '.metadata.namespace = "nautobot-restore" | del(.spec.retentionPolicy)' \
  "$output_dir/object-store.yaml" > "$output_dir/restore-object-store.yaml"
yq 'select(.kind == "ScheduledBackup")' "$source_dir/backup.yaml" > "$output_dir/scheduled-backup.yaml"

yq '.spec.projectedVolumeTemplate.sources[0].serviceAccountToken.audience = strenv(WIF_AUDIENCE)' \
  "$source_dir/cnpg-backup-patch.yaml" > "$output_dir/cnpg-backup-patch.yaml"
yq eval-all '
  (select(fileIndex == 0).spec.projectedVolumeTemplate) as $volume |
  select(fileIndex == 1) | .spec.projectedVolumeTemplate = $volume
' "$output_dir/cnpg-backup-patch.yaml" "$source_dir/cnpg-restore-patch.yaml" > "$output_dir/cnpg-restore-patch.yaml"

yq '
  .spec.template.spec.volumes[0].projected.sources[0].serviceAccountToken.audience = strenv(WIF_AUDIENCE) |
  (.spec.template.spec.containers[0].env[] | select(.name == "GOOGLE_CLOUD_PROJECT").value) = strenv(GCP_PROJECT) |
  (.spec.template.spec.containers[0].env[] | select(.name == "BACKUP_BUCKET").value) = strenv(NAUTOBOT_BACKUP_BUCKET)
' "$source_dir/backup-smoke.yaml" > "$output_dir/backup-smoke.yaml"
yq '
  .metadata.namespace = "nautobot-restore" |
  .metadata.generateName = "nautobot-restore-smoke-" |
  .spec.template.spec.serviceAccountName = "nautobot-db-restore" |
  (.spec.template.spec.containers[0].env[] | select(.name == "SMOKE_MODE").value) = "restore"
' "$output_dir/backup-smoke.yaml" > "$output_dir/restore-smoke.yaml"
