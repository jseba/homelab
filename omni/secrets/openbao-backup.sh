#!/usr/bin/env bash
# Run manually from the repository root on the trusted, FileVault-protected Mac.
set -euo pipefail
set +x
umask 077

project=project-1ddac4e9-eb29-4bf1-b5b
bucket=gs://kosmos-a-openbao-backups-194267936710
state_bucket=gs://kosmos-a-tofu-state-194267936710
icloud="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Backups/OpenBao-Snapshots"
root=$(git rev-parse --show-toplevel)
cd "$root"
[[ "${BAO_ADDR:-https://127.0.0.1:18200}" == https://127.0.0.1:18200 ]] || {
  echo 'Refusing BAO_ADDR other than the production active-service forward on 127.0.0.1:18200' >&2; exit 1;
}
for cmd in bao kubectl jq sops gcloud git tar cmp; do
  command -v "$cmd" >/dev/null || { echo "Missing command: $cmd" >&2; exit 1; }
done
[[ $(bao version) =~ (^|[[:space:]])v?2\.7\.3([[:space:]]|$) ]] || {
  echo 'A verified OpenBao 2.7.3 CLI is required' >&2; exit 1;
}
[[ -d "$icloud" ]] || { echo "iCloud backup folder missing: $icloud" >&2; exit 1; }
[[ -f omni/secrets/openbao-ca.pem ]] || { echo 'OpenBao public CA missing' >&2; exit 1; }
for rootdir in tofu/gcp tofu/openbao; do
  [[ -f "$rootdir/.terraform.lock.hcl" ]] || {
    echo "Missing lockfile in $rootdir" >&2; exit 1;
  }
done

# Never inherit an ambient token, TLS override or proxy for the local forward.
unset BAO_TOKEN VAULT_TOKEN BAO_SKIP_VERIFY BAO_TLS_SERVER_NAME BAO_CLIENT_CERT BAO_CLIENT_KEY
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
unset SOPS_AGE_RECIPIENTS SOPS_KMS_ARN SOPS_PGP_FP SOPS_GCP_KMS_IDS SOPS_AZURE_KEYVAULT_URLS
export BAO_ADDR=https://127.0.0.1:18200 BAO_CACERT="$root/omni/secrets/openbao-ca.pem"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
base="kosmos-a-$stamp"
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
    echo "Backup incomplete: inspect $icloud/$base.* and $bucket/$base.*; existing copies were not removed. Never treat a partial pair as verified." >&2
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# Refuse even a partial local name collision; GCS writes are conditional too.
for kind in snap config; do
  [[ ! -e "$icloud/$base.$kind.sops.json" ]] || { echo 'Backup timestamp already exists locally' >&2; exit 1; }
done
for rootdir in tofu/gcp tofu/openbao; do
  prefix="${rootdir#tofu/}"
  mkdir -p "$work/state/$rootdir"
  gcloud storage cat --project="$project" "$state_bucket/$prefix/default.tfstate" \
    > "$work/state/$rootdir/default.tfstate"
  jq -e 'has("encrypted_data") and has("encryption_version") and (has("resources") | not)' \
    "$work/state/$rootdir/default.tfstate" >/dev/null || {
      echo "Remote state is not encrypted: $state_bucket/$prefix/default.tfstate" >&2; exit 1;
    }
done
export BAO_TOKEN
BAO_TOKEN=$(kubectl --context sebalabs-kosmos-a -n openbao-admin create token openbao-tofu --audience=openbao --duration=10m |
  bao write -format=json auth/kubernetes/login role=openbao-tofu jwt=- | jq -er '.auth.client_token | select(type == "string" and length > 0)')
token_acquired=1
bao operator raft snapshot save "$work/snapshot"
sops --config "$root/.sops.yaml" encrypt --filename-override openbao-snapshot.sops.json --input-type binary --output-type json \
  "$work/snapshot" > "$work/$base.snap.sops.json"
sops decrypt --input-type json --output-type binary "$work/$base.snap.sops.json" > "$work/snapshot.check"
cmp -s "$work/snapshot" "$work/snapshot.check" || { echo 'Snapshot decrypt comparison failed' >&2; exit 1; }
rm "$work/snapshot" "$work/snapshot.check"

# Include current configuration, including new files not yet committed.
# Explicit paths avoid collecting unrelated files or secret payloads.
mkdir -p "$work/config"
paths=(
  .sops.yaml omni/cluster.yaml omni/bootstrap-secrets.json omni/scripts/cluster.sh
  omni/secrets/README.md omni/secrets/eso-values.yaml
  omni/secrets/google-stores.yaml omni/secrets/bootstrap-external-secrets.yaml
  omni/secrets/openbao-values.yaml
  omni/secrets/openbao-network.yaml omni/secrets/openbao-identities.yaml
  omni/secrets/openbao-store.yaml omni/secrets/authentik-openbao-store.yaml
  omni/secrets/openbao-ca.pem
  omni/secrets/openbao-trust.yaml omni/secrets/openbao-cas.yaml
  omni/secrets/openbao-recover.py omni/secrets/openbao-backup.sh
  omni/secrets/cert-manager-values.yaml omni/secrets/google-cas-issuer-values.yaml
  omni/cilium/values.yaml omni/cilium/chart.lock omni/cilium/render.sh
  omni/local-path/storage.yaml
  omni/piraeus/cluster.yaml omni/piraeus/storage-interfaces.yaml
  omni/piraeus/storage-path.yaml omni/piraeus/storage-class.yaml
  omni/logging/README.md omni/logging/chart.lock omni/logging/namespace.yaml
  omni/logging/network-policy.yaml omni/logging/values.yaml
  omni/logging/vector.md omni/logging/vector-chart.lock omni/logging/vector-values.yaml
  omni/logging/vector-namespace.yaml omni/logging/vector-admission.yaml
  omni/logging/test-vector-admission.sh
  omni/monitoring/README.md omni/monitoring/values.yaml omni/monitoring/namespaces.yaml
  omni/monitoring/grafana-authentik-pilot-values.yaml omni/monitoring/grafana-oidc-secret.yaml
  omni/monitoring/grafana-victorialogs-values.yaml
  omni/monitoring/logging/README.md omni/monitoring/logging/kustomization.yaml
  omni/monitoring/logging/kubernetes-logs.json omni/monitoring/logging/logging-pipeline.json
  omni/monitoring/logging/scrapes.yaml omni/monitoring/logging/rules.yaml
  omni/monitoring/certificates/kustomization.yaml omni/monitoring/certificates/rules.yaml
  omni/monitoring/certificates/service-monitor.yaml
  omni/monitoring/cilium/kustomization.yaml omni/monitoring/cilium/rules.yaml
  omni/monitoring/cilium/pod-monitors.yaml omni/monitoring/cilium/cilium.json
  omni/monitoring/storage/kustomization.yaml omni/monitoring/storage/storage-rules.yaml
  omni/monitoring/storage/piraeus-scrapes.yaml omni/monitoring/storage/storage.json
  omni/workload-endpoints/README.md omni/workload-endpoints/namespaces.yaml
  omni/workload-endpoints/announce.yaml omni/workload-endpoints/gateway.yaml
  omni/workload-endpoints/pilot.yaml omni/workload-endpoints/vip.yaml
  omni/workload-endpoints/https/cert-manager-values.yaml
  omni/workload-endpoints/https/cloud-dns-wif.yaml
  omni/workload-endpoints/https/cloud-dns-policy.yaml
  omni/workload-endpoints/https/acme-accounts.yaml
  omni/workload-endpoints/https/issuers.yaml omni/workload-endpoints/https/certificate-staging.yaml
  omni/workload-endpoints/https/certificate.yaml omni/workload-endpoints/https/gateway-listener.yaml
  omni/workload-endpoints/https/route.yaml
  omni/workload-endpoints/dns/rbac.yaml omni/workload-endpoints/dns/wif.yaml
  omni/workload-endpoints/dns/deployment.yaml
  omni/workload-endpoints/monitoring/check.py omni/workload-endpoints/monitoring/cronjob.yaml
  omni/workload-endpoints/monitoring/kustomization.yaml
  omni/workload-endpoints/monitoring/external-dns-metrics.yaml
  omni/nautobot/README.md omni/nautobot/chart.lock omni/nautobot/namespaces.yaml
  omni/nautobot/secret-versions.json omni/nautobot/render.sh omni/nautobot/deploy.sh
  omni/nautobot/secret-store.yaml omni/nautobot/secret-key.yaml
  omni/nautobot/gar-pull-secret.yaml omni/nautobot/oidc-secret.yaml
  omni/nautobot/backup-credentials.yaml omni/nautobot/backup.yaml omni/nautobot/backup-smoke.yaml
  omni/nautobot/cnpg-backup-patch.yaml omni/nautobot/cnpg-restore-patch.yaml
  omni/nautobot/postgres.yaml omni/nautobot/postgres-network.yaml
  omni/nautobot/postgres-restore.yaml omni/nautobot/postgres-check.yaml
  omni/nautobot/redis.yaml omni/nautobot/network-policy.yaml omni/nautobot/values.yaml
  omni/nautobot/image/Dockerfile omni/nautobot/image/requirements.txt
  omni/nautobot/edge/issuers.yaml omni/nautobot/edge/certificate-staging.yaml
  omni/nautobot/edge/certificate.yaml omni/nautobot/edge/gateway-listener.yaml
  omni/nautobot/edge/route.yaml
  omni/nautobot/monitoring/kustomization.yaml omni/nautobot/monitoring/cnpg-metrics.yaml
  omni/nautobot/monitoring/https-check.yaml omni/nautobot/monitoring/check.py
  omni/nautobot/monitoring/rules.yaml
  omni/secrets/google-cas-issuer-post-render/plugin.yaml
  omni/secrets/google-cas-issuer-post-render/post-render.sh
  tofu/gcp/*.tf tofu/gcp/.terraform.lock.hcl
  tofu/openbao/*.tf tofu/openbao/.terraform.lock.hcl
)
for path in "${paths[@]}"; do
  [[ -f "$path" && ! -L "$path" ]] || { echo "Missing or symlinked input: $path" >&2; exit 1; }
  mkdir -p "$work/config/$(dirname "$path")"
  cp "$path" "$work/config/$path"
done
for rootdir in tofu/gcp tofu/openbao; do
  mkdir -p "$work/config/$rootdir"
  cp "$work/state/$rootdir/default.tfstate" "$work/config/$rootdir/default.tfstate"
done
jq -n --arg timestamp "$stamp" --arg project "$project" --arg commit "$(git rev-parse HEAD)" \
  --arg state_bucket "$state_bucket" \
  '{timestamp_utc:$timestamp, project:$project, git_commit:$commit, state_bucket:$state_bucket,
    openbao_cli:"2.7.3", openbao_chart:"0.30.8", openbao_app:"2.7.3",
    seal_key:("projects/"+$project+"/locations/global/keyRings/kosmos-a-secrets/cryptoKeys/openbao-seal"),
    state_keys:[("projects/"+$project+"/locations/global/keyRings/kosmos-a-tofu-state/cryptoKeys/google-secrets"),
                ("projects/"+$project+"/locations/global/keyRings/kosmos-a-tofu-state/cryptoKeys/openbao")]}' > "$work/config/backup-metadata.json"
tar -czf "$work/config.tar.gz" -C "$work/config" .
sops --config "$root/.sops.yaml" encrypt --filename-override openbao-config.sops.json --input-type binary --output-type json \
  "$work/config.tar.gz" > "$work/$base.config.sops.json"
sops decrypt --input-type json --output-type binary "$work/$base.config.sops.json" > "$work/config.check"
cmp -s "$work/config.tar.gz" "$work/config.check" || { echo 'Config decrypt comparison failed' >&2; exit 1; }
rm -rf "$work/config" "$work/config.tar.gz" "$work/config.check"

for kind in snap config; do
  name="$base.$kind.sops.json"
  # noclobber protects a concurrent invocation or an unexpected existing file.
  (set -C; cat "$work/$name" > "$icloud/$name")
  cmp -s "$work/$name" "$icloud/$name" || { echo "iCloud local copy mismatch: $name" >&2; exit 1; }
  gcloud storage cp --project="$project" --if-generation-match=0 "$work/$name" "$bucket/$name"
  gcloud storage cat --project="$project" "$bucket/$name" > "$work/readback"
  cmp -s "$work/$name" "$work/readback" || { echo "GCS read-back mismatch: $name" >&2; exit 1; }
done
echo "Encrypted backup pair verified locally and in $bucket: $base"
echo 'iCloud verification covers the local folder only, not cloud upload or sync.'
