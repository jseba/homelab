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
[[ -f k8s/bootstrap/secrets/openbao-ca.pem ]] || { echo 'OpenBao public CA missing' >&2; exit 1; }
for rootdir in tofu/gcp tofu/openbao; do
  [[ -f "$rootdir/.terraform.lock.hcl" ]] || {
    echo "Missing lockfile in $rootdir" >&2; exit 1;
  }
done

# Never inherit an ambient token, TLS override or proxy for the local forward.
unset BAO_TOKEN VAULT_TOKEN BAO_SKIP_VERIFY BAO_TLS_SERVER_NAME BAO_CLIENT_CERT BAO_CLIENT_KEY
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
unset SOPS_AGE_RECIPIENTS SOPS_KMS_ARN SOPS_PGP_FP SOPS_GCP_KMS_IDS SOPS_AZURE_KEYVAULT_URLS
export BAO_ADDR=https://127.0.0.1:18200 BAO_CACERT="$root/k8s/bootstrap/secrets/openbao-ca.pem"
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
kube_context=${KUBE_CONTEXT:-sebalabs-kosmos-a}
BAO_TOKEN=$(kubectl --context "$kube_context" -n openbao-admin create token openbao-tofu --audience=openbao --duration=10m |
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
  .sops.yaml
  k8s/bootstrap/secrets/README.md k8s/bootstrap/secrets/eso-values.yaml
  k8s/bootstrap/secrets/google-stores.yaml k8s/bootstrap/secrets/bootstrap-external-secrets.yaml
  k8s/bootstrap/secrets/openbao-values.yaml
  k8s/bootstrap/secrets/openbao-network.yaml k8s/bootstrap/secrets/openbao-identities.yaml
  k8s/bootstrap/secrets/openbao-store.yaml k8s/bootstrap/secrets/authentik-openbao-store.yaml
  k8s/bootstrap/secrets/openbao-ca.pem
  k8s/bootstrap/secrets/operators/namespaces.yaml k8s/bootstrap/secrets/trust-manager-values.yaml
  k8s/bootstrap/secrets/operators/google-cas-issuer-wif.yaml k8s/bootstrap/secrets/openbao-gcp-wif.yaml
  k8s/bootstrap/secrets/openbao-trust.yaml k8s/bootstrap/secrets/openbao-cas.yaml
  k8s/bootstrap/secrets/openbao-recover.py k8s/bootstrap/secrets/openbao-backup.sh
  k8s/bootstrap/secrets/cert-manager-values.yaml k8s/bootstrap/secrets/google-cas-issuer-values.yaml
  k8s/bootstrap/cilium/values.yaml k8s/bootstrap/cilium/chart.lock k8s/bootstrap/cilium/render.sh
  k8s/bootstrap/piraeus/cluster.yaml k8s/bootstrap/piraeus/storage-interfaces.yaml
  k8s/bootstrap/piraeus/storage-path.yaml k8s/bootstrap/piraeus/storage-class.yaml
  k8s/apps/logging/README.md k8s/apps/logging/chart.lock k8s/apps/logging/namespace.yaml
  k8s/apps/logging/network-policy.yaml k8s/apps/logging/values.yaml
  k8s/apps/logging/vector.md k8s/apps/logging/vector-chart.lock k8s/apps/logging/vector-values.yaml
  k8s/apps/logging/vector-namespace.yaml k8s/apps/logging/vector-admission.yaml
  k8s/apps/logging/test-vector-admission.sh
  k8s/apps/monitoring/README.md k8s/apps/monitoring/values.yaml k8s/apps/monitoring/namespaces.yaml
  k8s/apps/monitoring/grafana-oidc-secret.yaml
  k8s/apps/monitoring/logging/README.md k8s/apps/monitoring/logging/kustomization.yaml
  k8s/apps/monitoring/logging/kubernetes-logs.json k8s/apps/monitoring/logging/logging-pipeline.json
  k8s/apps/monitoring/logging/scrapes.yaml k8s/apps/monitoring/logging/rules.yaml
  k8s/apps/monitoring/certificates/kustomization.yaml k8s/apps/monitoring/certificates/rules.yaml
  k8s/apps/monitoring/certificates/service-monitor.yaml
  k8s/apps/monitoring/cilium/kustomization.yaml k8s/apps/monitoring/cilium/rules.yaml
  k8s/apps/monitoring/cilium/pod-monitors.yaml k8s/apps/monitoring/cilium/cilium.json
  k8s/apps/monitoring/storage/kustomization.yaml k8s/apps/monitoring/storage/storage-rules.yaml
  k8s/apps/monitoring/storage/piraeus-scrapes.yaml k8s/apps/monitoring/storage/storage.json
  k8s/bootstrap/workload-endpoints/README.md k8s/bootstrap/workload-endpoints/namespaces.yaml
  k8s/bootstrap/workload-endpoints/announce.yaml k8s/bootstrap/workload-endpoints/gateway.yaml
  k8s/bootstrap/workload-endpoints/pilot.yaml k8s/bootstrap/workload-endpoints/vip.yaml
  k8s/bootstrap/workload-endpoints/https/cloud-dns-wif.yaml
  k8s/bootstrap/workload-endpoints/https/cloud-dns-policy.yaml
  k8s/bootstrap/workload-endpoints/https/acme-accounts.yaml
  k8s/bootstrap/workload-endpoints/https/issuers.yaml k8s/bootstrap/workload-endpoints/https/certificate-staging.yaml
  k8s/bootstrap/workload-endpoints/https/certificate.yaml
  k8s/bootstrap/workload-endpoints/https/route.yaml
  k8s/bootstrap/workload-endpoints/dns/rbac.yaml k8s/bootstrap/workload-endpoints/dns/wif.yaml
  k8s/bootstrap/workload-endpoints/dns/deployment.yaml
  k8s/bootstrap/workload-endpoints/monitoring/check.py k8s/bootstrap/workload-endpoints/monitoring/cronjob.yaml
  k8s/bootstrap/workload-endpoints/monitoring/kustomization.yaml
  k8s/bootstrap/workload-endpoints/monitoring/external-dns-metrics.yaml
  k8s/apps/nautobot/README.md k8s/apps/nautobot/chart.lock k8s/apps/nautobot/namespaces.yaml
  k8s/apps/nautobot/kustomization.yaml k8s/apps/nautobot/nautobot-redis-secret.yaml
  k8s/apps/nautobot/secret-versions.json k8s/apps/nautobot/render.sh k8s/apps/nautobot/deploy.sh
  k8s/apps/nautobot/secret-store.yaml k8s/apps/nautobot/secret-key.yaml
  k8s/apps/nautobot/gar-pull-secret.yaml k8s/apps/nautobot/oidc-secret.yaml
  k8s/apps/nautobot/backup-credentials.yaml k8s/apps/nautobot/backup.yaml k8s/apps/nautobot/backup-smoke.yaml
  k8s/apps/nautobot/cnpg-backup-patch.yaml k8s/apps/nautobot/cnpg-restore-patch.yaml
  k8s/apps/nautobot/postgres.yaml k8s/apps/nautobot/postgres-network.yaml
  k8s/apps/nautobot/postgres-restore.yaml k8s/apps/nautobot/postgres-check.yaml
  k8s/apps/nautobot/redis.yaml k8s/apps/nautobot/network-policy.yaml k8s/apps/nautobot/values.yaml
  k8s/apps/nautobot/rendered/nautobot.yaml
  k8s/apps/nautobot/rendered-config/kustomization.yaml
  k8s/apps/nautobot/rendered-config/secret-store.yaml k8s/apps/nautobot/rendered-config/gar-pull-secret.yaml
  k8s/apps/nautobot/rendered-config/secret-key.yaml k8s/apps/nautobot/rendered-config/oidc-secret.yaml
  k8s/apps/nautobot/rendered-config/backup-adc.yaml k8s/apps/nautobot/rendered-config/restore-adc.yaml
  k8s/apps/nautobot/rendered-config/object-store.yaml k8s/apps/nautobot/rendered-config/restore-object-store.yaml
  k8s/apps/nautobot/rendered-config/postgres.yaml k8s/apps/nautobot/rendered-config/scheduled-backup.yaml
  k8s/apps/nautobot/image/Dockerfile k8s/apps/nautobot/image/requirements.txt
  k8s/apps/nautobot/edge/kustomization.yaml
  k8s/apps/nautobot/edge/issuers.yaml k8s/apps/nautobot/edge/certificate-staging.yaml
  k8s/apps/nautobot/edge/certificate.yaml
  k8s/apps/nautobot/edge/route.yaml
  k8s/apps/nautobot/monitoring/kustomization.yaml k8s/apps/nautobot/monitoring/cnpg-metrics.yaml
  k8s/apps/nautobot/monitoring/https-check.yaml k8s/apps/nautobot/monitoring/check.py
  k8s/apps/nautobot/monitoring/rules.yaml
  k8s/bootstrap/secrets/google-cas-issuer-post-render/plugin.yaml
  k8s/bootstrap/secrets/google-cas-issuer-post-render/post-render.sh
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
