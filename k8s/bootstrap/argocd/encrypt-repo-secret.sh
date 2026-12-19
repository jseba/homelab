#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

if [[ $# -ne 3 ]]; then
  echo "Usage: bash k8s/bootstrap/argocd/encrypt-repo-secret.sh <GITHUB_APP_ID> <GITHUB_APP_INSTALLATION_ID> <PEM_PATH>" >&2
  exit 1
fi

app_id=$1
installation_id=$2
pem_path=$3

[[ "$app_id" =~ ^[1-9][0-9]*$ ]] || { echo "Expected a numeric GitHub App ID" >&2; exit 1; }
[[ "$installation_id" =~ ^[1-9][0-9]*$ ]] || { echo "Expected a numeric GitHub App Installation ID" >&2; exit 1; }
[[ -f "$pem_path" && -r "$pem_path" ]] || { echo "Readable PEM file not found: $pem_path" >&2; exit 1; }
openssl pkey -in "$pem_path" -check -noout >/dev/null

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$script_dir/../../.." && pwd -P)
target="$repo_root/tofu/gcp/argocd-repo-github-app.sops.json"

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

jq -n \
  --arg app_id "$app_id" \
  --arg inst_id "$installation_id" \
  --rawfile key "$pem_path" \
  '{githubAppID: $app_id, githubAppInstallationID: $inst_id, githubAppPrivateKey: $key}' \
  > "$work/payload.json"

unset SOPS_AGE_RECIPIENTS SOPS_KMS_ARN SOPS_PGP_FP SOPS_GCP_KMS_IDS SOPS_AZURE_KEYVAULT_URLS
sops --config "$repo_root/.sops.yaml" encrypt \
  --filename-override argocd-repo-github-app.sops.json \
  --input-type json --output-type json \
  "$work/payload.json" > "$work/encrypted.sops.json"

sops --decrypt --input-type json --output-type json \
  "$work/encrypted.sops.json" > "$work/readback.json"
cmp -s <(jq -S . "$work/payload.json") <(jq -S . "$work/readback.json")

mv "$work/encrypted.sops.json" "$target"
echo "Encrypted and verified $target"
echo "Next: review and run 'just tofu-gcp plan' / 'just tofu-gcp apply' (then remove the plaintext .pem download)."
