#!/usr/bin/env bash
# Run manually from the repository root on the trusted, FileVault-protected Mac.
set -euo pipefail
set +x
umask 077

aws_region=${AWS_REGION:-us-west-2}
aws_profile=${AWS_PROFILE:-sebalabs-admin}
account_id=530259686333
bucket="sebalabs-k8s-openbao-backups-${account_id}"
state_bucket="sebalabs-tofu-state-${account_id}"
icloud="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Backups/OpenBao-Snapshots"
root=$(git rev-parse --show-toplevel)
cd "$root"

openbao_addr="${BAO_ADDR:-https://openbao.apps.jseba.dev}"
if [[ "$openbao_addr" != "https://openbao.apps.jseba.dev" ]]; then
  echo 'Refusing BAO_ADDR other than https://openbao.apps.jseba.dev' >&2
  exit 1
fi

for cmd in bao kubectl jq sops aws git tar cmp; do
  command -v "$cmd" >/dev/null || { echo "Missing command: $cmd" >&2; exit 1; }
done
[[ $(bao version) =~ (^|[[:space:]])v?2\.7\.3([[:space:]]|$) ]] || {
  echo 'A verified OpenBao 2.7.3 CLI is required' >&2; exit 1;
}
[[ -d "$icloud" ]] || { echo "iCloud backup folder missing: $icloud" >&2; exit 1; }
for rootdir in tofu/aws-admin tofu/aws tofu/openbao; do
  [[ -f "$rootdir/.terraform.lock.hcl" ]] || {
    echo "Missing lockfile in $rootdir" >&2; exit 1;
  }
done

# Never inherit an ambient token, TLS override or proxy for the OpenBao API.
unset BAO_TOKEN VAULT_TOKEN BAO_SKIP_VERIFY BAO_CACERT BAO_TLS_SERVER_NAME BAO_CLIENT_CERT BAO_CLIENT_KEY
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
unset SOPS_AGE_RECIPIENTS SOPS_KMS_ARN SOPS_PGP_FP SOPS_GCP_KMS_IDS SOPS_AZURE_KEYVAULT_URLS
export BAO_ADDR="$openbao_addr"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
base="sebalabs-$stamp"
work=$(mktemp -d "$HOME/.openbao-backup.XXXXXXXX")
token_acquired=0
cleanup() {
  status=$?
  trap - EXIT
  if [[ $token_acquired == 1 ]]; then
    if ! bao token revoke -self >/dev/null; then
      echo 'ERROR: token revocation failed; investigate the short-lived token.' >&2
      status=1
    fi
  fi
  unset BAO_TOKEN
  if ! rm -rf "$work"; then
    echo "ERROR: private temporary files remain at $work" >&2
    status=1
  fi
  if (( status != 0 )); then
    echo "Backup incomplete: inspect $icloud/$base.* and s3://$bucket/$base.*; existing copies were not removed. Never treat a partial pair as verified." >&2
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# Refuse even a partial local name collision; S3 writes are conditional too.
for kind in snap config; do
  [[ ! -e "$icloud/$base.$kind.sops.json" ]] || { echo 'Backup timestamp already exists locally' >&2; exit 1; }
done
for rootdir in tofu/aws-admin tofu/aws tofu/openbao tofu/authentik tofu/forgejo; do
  prefix="${rootdir#tofu/}"
  mkdir -p "$work/state/$rootdir"
  aws --profile "$aws_profile" --region "$aws_region" s3api get-object \
    --bucket "$state_bucket" \
    --key "$prefix/terraform.tfstate" \
    "$work/state/$rootdir/terraform.tfstate" >/dev/null
  jq -e 'has("encrypted_data") and has("encryption_version") and (has("resources") | not)' \
    "$work/state/$rootdir/terraform.tfstate" >/dev/null || {
      echo "Remote state is not encrypted: s3://$state_bucket/$prefix/terraform.tfstate" >&2; exit 1;
    }
done

export BAO_TOKEN
kube_context=${KUBE_CONTEXT:-k8s-admin}
BAO_TOKEN=$(kubectl --context "$kube_context" -n openbao-admin create token openbao-tofu --audience=openbao --duration=10m |
  bao write -format=json auth/kubernetes/login role=openbao-tofu jwt=- | jq -er '.auth.client_token | select(type == "string" and length > 0)')
token_acquired=1
bao operator raft snapshot save "$work/snapshot"
sops --config "$root/.sops.yaml" encrypt --filename-override openbao-snapshot.sops.json --input-type binary --output-type json \
  "$work/snapshot" > "$work/$base.snap.sops.json"
sops decrypt --input-type json --output-type binary "$work/$base.snap.sops.json" > "$work/snapshot.check"
cmp -s "$work/snapshot" "$work/snapshot.check" || { echo 'Snapshot decrypt comparison failed' >&2; exit 1; }
rm "$work/snapshot" "$work/snapshot.check"

mkdir -p "$work/config"
paths=(
  .sops.yaml
  k8s/bootstrap/secrets/README.md k8s/bootstrap/secrets/eso-values.yaml
  k8s/bootstrap/secrets/aws-stores.yaml k8s/bootstrap/secrets/bootstrap-external-secrets.yaml
  k8s/bootstrap/secrets/openbao-values.yaml k8s/bootstrap/secrets/openbao-tls.yaml
  k8s/bootstrap/secrets/openbao-private-endpoint.yaml
  k8s/bootstrap/secrets/openbao-network.yaml k8s/bootstrap/secrets/openbao-identities.yaml
  k8s/bootstrap/secrets/openbao-store.yaml k8s/bootstrap/secrets/authentik-openbao-store.yaml
  k8s/bootstrap/secrets/operators/namespaces.yaml
  k8s/bootstrap/secrets/openbao-recover.py k8s/bootstrap/secrets/openbao-backup.sh
  k8s/bootstrap/secrets/cert-manager-values.yaml
  k8s/bootstrap/workload-endpoints/https/route53-policy.yaml
  k8s/bootstrap/workload-endpoints/https/acme-accounts.yaml
  k8s/bootstrap/workload-endpoints/https/issuers.yaml
  tofu/aws-admin/*.tf tofu/aws-admin/.terraform.lock.hcl
  tofu/aws/*.tf tofu/aws/.terraform.lock.hcl
  tofu/openbao/*.tf tofu/openbao/.terraform.lock.hcl
  tofu/authentik/*.tf tofu/authentik/.terraform.lock.hcl
  tofu/forgejo/*.tf tofu/forgejo/.terraform.lock.hcl
)
for path in "${paths[@]}"; do
  [[ -f "$path" && ! -L "$path" ]] || { echo "Missing or symlinked input: $path" >&2; exit 1; }
  mkdir -p "$work/config/$(dirname "$path")"
  cp "$path" "$work/config/$path"
done
for rootdir in tofu/aws-admin tofu/aws tofu/openbao tofu/authentik tofu/forgejo; do
  mkdir -p "$work/config/$rootdir"
  cp "$work/state/$rootdir/terraform.tfstate" "$work/config/$rootdir/terraform.tfstate"
done
jq -n --arg timestamp "$stamp" --arg account_id "$account_id" --arg region "$aws_region" \
  --arg commit "$(git rev-parse HEAD)" --arg state_bucket "s3://$state_bucket" \
  '{timestamp_utc:$timestamp, aws_account_id:$account_id, aws_region:$region, git_commit:$commit,
    state_bucket:$state_bucket, openbao_cli:"2.7.3", openbao_chart:"0.30.8", openbao_app:"2.7.3",
    seal_key:"alias/sebalabs-k8s-openbao-seal", state_key:"alias/sebalabs-tofu-state"}' \
  > "$work/config/backup-metadata.json"
tar -czf "$work/config.tar.gz" -C "$work/config" .
sops --config "$root/.sops.yaml" encrypt --filename-override openbao-config.sops.json --input-type binary --output-type json \
  "$work/config.tar.gz" > "$work/$base.config.sops.json"
sops decrypt --input-type json --output-type binary "$work/$base.config.sops.json" > "$work/config.check"
cmp -s "$work/config.tar.gz" "$work/config.check" || { echo 'Config decrypt comparison failed' >&2; exit 1; }
rm -rf "$work/config" "$work/config.tar.gz" "$work/config.check"

for kind in snap config; do
  name="$base.$kind.sops.json"
  (set -C; cat "$work/$name" > "$icloud/$name")
  cmp -s "$work/$name" "$icloud/$name" || { echo "iCloud local copy mismatch: $name" >&2; exit 1; }
  aws --profile "$aws_profile" --region "$aws_region" s3api put-object \
    --bucket "$bucket" \
    --key "$name" \
    --body "$work/$name" \
    --if-none-match '*' >/dev/null
  aws --profile "$aws_profile" --region "$aws_region" s3api get-object \
    --bucket "$bucket" \
    --key "$name" \
    "$work/readback" >/dev/null
  cmp -s "$work/$name" "$work/readback" || { echo "S3 read-back mismatch: $name" >&2; exit 1; }
done
echo "Encrypted backup pair verified locally and in s3://$bucket: $base"
echo 'iCloud verification covers the local folder only, not cloud upload or sync.'
