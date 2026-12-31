#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

usage() {
  cat >&2 <<'EOF'
Usage:
  bash tofu/aws-admin/encrypt-secret.sh acme-staging <PEM_PATH>
  bash tofu/aws-admin/encrypt-secret.sh acme-prod <PEM_PATH>
  bash tofu/aws-admin/encrypt-secret.sh linstor-controller <CA_CRT> <TLS_CRT> <TLS_KEY>
  bash tofu/aws-admin/encrypt-secret.sh linstor-satellite <CA_CRT> <TLS_CRT> <TLS_KEY>
  bash tofu/aws-admin/encrypt-secret.sh authentik-signing-key <KEY_PATH>
  bash tofu/aws-admin/encrypt-secret.sh nautobot-secret-key <KEY_PATH>
  bash tofu/aws-admin/encrypt-secret.sh argocd-github-app <APP_ID> <INSTALLATION_ID> <PEM_PATH>
  bash tofu/aws-admin/encrypt-secret.sh init-tfvars <STATE_KMS_KEY_ID> [KUBE_CONTEXT]
  bash tofu/aws-admin/encrypt-secret.sh refresh-jwks [KUBE_CONTEXT]

Set SKIP_DECRYPT_VERIFY=1 to skip round-trip sops --decrypt verification
(for example when encrypting with public age recipients without a hardware key attached).
EOF
  exit 1
}

[[ $# -ge 1 ]] || usage
kind=$1
shift

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$script_dir/../.." && pwd -P)

work=$(mktemp -d "${TMPDIR:-/tmp}/aws-secret.XXXXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

encrypt_json_file() {
  local payload_file=$1
  local target_name=$2
  local target="$script_dir/$target_name"

  unset SOPS_AGE_RECIPIENTS SOPS_KMS_ARN SOPS_PGP_FP SOPS_GCP_KMS_IDS SOPS_AZURE_KEYVAULT_URLS
  sops --config "$repo_root/.sops.yaml" encrypt \
    --filename-override "$target_name" \
    --input-type json --output-type json \
    "$payload_file" > "$work/$target_name"

  if [[ "${SKIP_DECRYPT_VERIFY:-0}" != "1" ]]; then
    sops --decrypt --input-type json --output-type json \
      "$work/$target_name" > "$work/$target_name.readback"
    cmp -s <(jq -S . "$payload_file") <(jq -S . "$work/$target_name.readback")
  fi

  mv "$work/$target_name" "$target"
  if [[ "${SKIP_DECRYPT_VERIFY:-0}" == "1" ]]; then
    echo "Encrypted $target (skipped decrypt readback; verify with sops --decrypt before apply)"
  else
    echo "Encrypted and verified $target"
  fi
}

validate_acme_rsa_3072() {
  local pem_path=$1
  [[ -f "$pem_path" && -r "$pem_path" ]] || { echo "Readable PEM file not found: $pem_path" >&2; exit 1; }
  openssl rsa -in "$pem_path" -check -noout >/dev/null
  openssl rsa -in "$pem_path" -pubout 2>/dev/null | openssl pkey -pubin -text -noout | awk '
    /^Public-Key: \(3072 bit\)/ { valid = 1 }
    END { exit !valid }
  ' || { echo "Expected a 3072-bit RSA private key: $pem_path" >&2; exit 1; }
}

validate_tls_bundle() {
  local ca_path=$1
  local cert_path=$2
  local key_path=$3
  for f in "$ca_path" "$cert_path" "$key_path"; do
    [[ -f "$f" && -r "$f" ]] || { echo "Readable TLS file not found: $f" >&2; exit 1; }
  done
  openssl verify -CAfile "$ca_path" "$cert_path" >/dev/null
  openssl x509 -in "$cert_path" -pubkey -noout > "$work/cert.pub"
  openssl pkey -in "$key_path" -pubout > "$work/key.pub"
  cmp -s "$work/cert.pub" "$work/key.pub" || { echo "Certificate and private key do not match" >&2; exit 1; }
}

validate_hex_key_128() {
  local key_path=$1
  [[ -f "$key_path" && -r "$key_path" ]] || { echo "Readable key file not found: $key_path" >&2; exit 1; }
  local val
  val=$(cat "$key_path")
  [[ "$val" =~ ^[0-9a-f]{128}$ ]] || { echo "Expected a 128-character lowercase hex key without trailing newline: $key_path" >&2; exit 1; }
  [[ "$(wc -c < "$key_path" | tr -d ' ')" -eq 128 ]] || { echo "Key file must be exactly 128 bytes (no trailing newline): $key_path" >&2; exit 1; }
}

fetch_live_jwks() {
  local kube_context=$1
  local kubectl_args=(--context "$kube_context")
  if [[ -n "${KUBE_API_SERVER:-}" ]]; then
    kubectl_args+=(--server "$KUBE_API_SERVER")
  fi
  if [[ -n "${KUBE_TLS_SERVER_NAME:-}" ]]; then
    kubectl_args+=(--tls-server-name "$KUBE_TLS_SERVER_NAME")
  fi

  kubectl "${kubectl_args[@]}" get --raw /openid/v1/jwks |
    jq -ec 'select((.keys | type == "array") and (.keys | length > 0) and all(.keys[]; type == "object" and (.kty | type == "string" and length > 0) and (.kid | type == "string" and length > 0)))'
}

encrypt_acme() {
  local env_name=$1
  local pem_path=$2
  validate_acme_rsa_3072 "$pem_path"
  jq -n --rawfile key "$pem_path" '{"tls.key": $key}' > "$work/acme-${env_name}.json"
  encrypt_json_file "$work/acme-${env_name}.json" "acme-account-${env_name}.sops.json"
}

encrypt_linstor_tls() {
  local role=$1
  local ca_path=$2
  local cert_path=$3
  local key_path=$4
  validate_tls_bundle "$ca_path" "$cert_path" "$key_path"
  jq -n \
    --rawfile ca "$ca_path" \
    --rawfile cert "$cert_path" \
    --rawfile key "$key_path" \
    '{"ca.crt": $ca, "tls.crt": $cert, "tls.key": $key}' > "$work/linstor-${role}.json"
  encrypt_json_file "$work/linstor-${role}.json" "linstor-${role}-internal-tls.sops.json"
}

encrypt_hex_secret() {
  local json_key=$1
  local target_name=$2
  local key_path=$3
  validate_hex_key_128 "$key_path"
  jq -n --arg k "$json_key" --rawfile v "$key_path" '{($k): $v}' > "$work/$target_name.plain.json"
  encrypt_json_file "$work/$target_name.plain.json" "$target_name"
}

encrypt_argocd_github_app() {
  local app_id=$1
  local installation_id=$2
  local pem_path=$3
  [[ "$app_id" =~ ^[0-9]+$ ]] || { echo "Invalid GitHub App ID: $app_id" >&2; exit 1; }
  [[ "$installation_id" =~ ^[0-9]+$ ]] || { echo "Invalid GitHub App Installation ID: $installation_id" >&2; exit 1; }
  [[ -f "$pem_path" && -r "$pem_path" ]] || { echo "Readable PEM file not found: $pem_path" >&2; exit 1; }
  openssl pkey -in "$pem_path" -noout >/dev/null
  jq -n \
    --arg app_id "$app_id" \
    --arg installation_id "$installation_id" \
    --rawfile key "$pem_path" \
    '{githubAppID: $app_id, githubAppInstallationID: $installation_id, githubAppPrivateKey: $key}' \
    > "$work/argocd-repo-github-app.json"
  encrypt_json_file "$work/argocd-repo-github-app.json" "argocd-repo-github-app.sops.json"
}

init_tfvars() {
  local kms_key_id=$1
  local kube_context=${2:-k8s-admin}
  local live_jwks
  live_jwks=$(fetch_live_jwks "$kube_context")

  jq -n \
    --arg state_kms_key_id "$kms_key_id" \
    --arg kubernetes_jwks_json "$live_jwks" \
    '{
      state_kms_key_id: $state_kms_key_id,
      kubernetes_jwks_json: $kubernetes_jwks_json
    }' > "$work/tfvars.json"
  encrypt_json_file "$work/tfvars.json" "tfvars.sops.json"
}

refresh_jwks() {
  local kube_context=${1:-k8s-admin}
  local tfvars_path="$script_dir/tfvars.sops.json"
  [[ -f "$tfvars_path" ]] || { echo "Missing $tfvars_path; run init-tfvars first." >&2; exit 1; }

  local current live_jwks jwks_canon_filter current_canon live_canon
  current=$(sops --decrypt --input-type json --output-type json "$tfvars_path")
  live_jwks=$(fetch_live_jwks "$kube_context")

  jwks_canon_filter='{keys: (.keys | sort_by(.kid, .kty, .n, .x))}'
  current_canon=$(printf '%s' "$current" | jq -r '.kubernetes_jwks_json // ""' | jq -Sc "$jwks_canon_filter" 2>/dev/null || true)
  live_canon=$(printf '%s' "$live_jwks" | jq -Sc "$jwks_canon_filter")

  if [[ "$current_canon" == "$live_canon" ]]; then
    echo "tofu/aws-admin/tfvars.sops.json already matches live cluster '$kube_context'."
    return 0
  fi

  printf '%s' "$current" | jq --arg jwks "$live_jwks" '.kubernetes_jwks_json = $jwks' > "$work/tfvars.json"
  encrypt_json_file "$work/tfvars.json" "tfvars.sops.json"
  echo "Updated kubernetes_jwks_json (kids: $(printf '%s' "$live_canon" | jq -rc '[.keys[].kid]'))"
}

case "$kind" in
  acme-staging)
    [[ $# -eq 1 ]] || usage
    encrypt_acme staging "$1"
    ;;
  acme-prod)
    [[ $# -eq 1 ]] || usage
    encrypt_acme prod "$1"
    ;;
  linstor-controller)
    [[ $# -eq 3 ]] || usage
    encrypt_linstor_tls controller "$1" "$2" "$3"
    ;;
  linstor-satellite)
    [[ $# -eq 3 ]] || usage
    encrypt_linstor_tls satellite "$1" "$2" "$3"
    ;;
  authentik-signing-key)
    [[ $# -eq 1 ]] || usage
    encrypt_hex_secret AUTHENTIK_SECRET_KEY authentik-signing-key.sops.json "$1"
    ;;
  nautobot-secret-key)
    [[ $# -eq 1 ]] || usage
    encrypt_hex_secret NAUTOBOT_SECRET_KEY nautobot-secret-key.sops.json "$1"
    ;;
  argocd-github-app)
    [[ $# -eq 3 ]] || usage
    encrypt_argocd_github_app "$1" "$2" "$3"
    ;;
  init-tfvars)
    [[ $# -ge 1 && $# -le 2 ]] || usage
    init_tfvars "$1" "${2:-k8s-admin}"
    ;;
  refresh-jwks)
    [[ $# -le 1 ]] || usage
    refresh_jwks "${1:-k8s-admin}"
    ;;
  *)
    usage
    ;;
esac
