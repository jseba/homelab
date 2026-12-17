#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

usage() {
  cat >&2 <<'EOF'
Usage:
  bash tofu/gcp/encrypt-secret.sh acme-staging <PEM_PATH>
  bash tofu/gcp/encrypt-secret.sh acme-prod <PEM_PATH>
  bash tofu/gcp/encrypt-secret.sh linstor-controller <CA_CRT> <TLS_CRT> <TLS_KEY>
  bash tofu/gcp/encrypt-secret.sh linstor-satellite <CA_CRT> <TLS_CRT> <TLS_KEY>
  bash tofu/gcp/encrypt-secret.sh authentik-signing-key <KEY_PATH>
  bash tofu/gcp/encrypt-secret.sh nautobot-secret-key <KEY_PATH>
  bash tofu/gcp/encrypt-secret.sh export-live [KUBE_CONTEXT] [GCP_PROJECT]
  bash tofu/gcp/encrypt-secret.sh export-tfvars [GCP_PROJECT] [KUBE_CONTEXT]
  bash tofu/gcp/encrypt-secret.sh refresh-jwks [KUBE_CONTEXT]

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

work=$(mktemp -d "${TMPDIR:-/tmp}/gcp-secret.XXXXXXXXXX")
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
  export-live)
    kube_context=${1:-sebalabs-kosmos-a}
    gcp_project=${2:-project-1ddac4e9-eb29-4bf1-b5b}

    # 1. ACME account keys from workload-gateway Secrets
    kubectl --context "$kube_context" -n workload-gateway get secret pilot-lets-encrypt-staging-account \
      -o jsonpath='{.data.tls\.key}' | openssl base64 -d -A > "$work/acme-staging.key"
    encrypt_acme staging "$work/acme-staging.key"

    kubectl --context "$kube_context" -n workload-gateway get secret pilot-lets-encrypt-account \
      -o jsonpath='{.data.tls\.key}' | openssl base64 -d -A > "$work/acme-prod.key"
    encrypt_acme prod "$work/acme-prod.key"

    # 2. Piraeus internal TLS bundles from live Secret Manager version 1
    for role in controller satellite; do
      gcloud secrets versions access 1 --project="$gcp_project" \
        --secret="kosmos-a-linstor-${role}-internal-tls" \
        --out-file="$work/linstor-${role}.src.json"
      jq -e 'keys == ["ca.crt", "tls.crt", "tls.key"] and all(.[]; type == "string" and length > 0)' \
        "$work/linstor-${role}.src.json" >/dev/null
      for field in ca.crt tls.crt tls.key; do
        jq -ej --arg f "$field" '.[$f]' "$work/linstor-${role}.src.json" > "$work/linstor-${role}.${field}"
      done
      encrypt_linstor_tls "$role" \
        "$work/linstor-${role}.ca.crt" \
        "$work/linstor-${role}.tls.crt" \
        "$work/linstor-${role}.tls.key"
    done

    # 3. AUTHENTIK_SECRET_KEY from live Secret Manager version 1
    gcloud secrets versions access 1 --project="$gcp_project" \
      --secret="kosmos-a-authentik-signing-key" \
      --out-file="$work/authentik.key"
    encrypt_hex_secret AUTHENTIK_SECRET_KEY authentik-signing-key.sops.json "$work/authentik.key"

    # 4. NAUTOBOT_SECRET_KEY from live Secret Manager version 1
    gcloud secrets versions access 1 --project="$gcp_project" \
      --secret="kosmos-a-nautobot-secret-key" \
      --out-file="$work/nautobot.key"
    encrypt_hex_secret NAUTOBOT_SECRET_KEY nautobot-secret-key.sops.json "$work/nautobot.key"
    ;;
  export-tfvars)
    gcp_project=${1:-project-1ddac4e9-eb29-4bf1-b5b}
    kube_context=${2:-}
    state_kms_key="projects/${gcp_project}/locations/global/keyRings/kosmos-a-tofu-state/cryptoKeys/google-secrets"

    if [[ -n "$kube_context" ]]; then
      k_issuer=$(kubectl --context "$kube_context" get --raw /.well-known/openid-configuration | jq -er '.issuer')
      k_jwks=$(kubectl --context "$kube_context" get --raw /openid/v1/jwks | jq -ec .)
    else
      gcloud iam workload-identity-pools providers describe kubernetes \
        --workload-identity-pool=kosmos-a --location=global --project="$gcp_project" \
        --format=json > "$work/wif.json"
      k_issuer=$(jq -er '.oidc.issuerUri' "$work/wif.json")
      k_jwks=$(jq -er '.oidc.jwksJson' "$work/wif.json")
    fi

    extract_member() {
      local secret_id=$1
      gcloud secrets get-iam-policy "$secret_id" --project="$gcp_project" --format=json | \
        jq -er '[.bindings[] | select(.role == "roles/secretmanager.secretVersionAdder") | .members[] | select(startswith("user:") or startswith("group:"))] | unique | if length == 1 then .[0] else error("expected single custodian/operator member") end'
    }

    omni_op=$(extract_member kosmos-a-argocd-repo-github-app)
    auth_cust=$(extract_member kosmos-a-authentik-signing-key)
    naut_cust=$(extract_member kosmos-a-nautobot-secret-key)

    artifacts=()
    for candidate in kosmos-a-omni-template kosmos-a-cilium-render; do
      if gcloud secrets describe "$candidate" --project="$gcp_project" >/dev/null 2>&1; then
        artifacts+=("$candidate")
      fi
    done
    if (( ${#artifacts[@]} > 0 )); then
      artifacts_json=$(printf '%s\n' "${artifacts[@]}" | jq -R . | jq -s .)
    else
      artifacts_json='[]'
    fi

    jq -n \
      --arg state_kms_key "$state_kms_key" \
      --arg project_id "$gcp_project" \
      --arg kubernetes_issuer "$k_issuer" \
      --arg kubernetes_jwks_json "$k_jwks" \
      --arg omni_operator_member "$omni_op" \
      --arg authentik_custodian_member "$auth_cust" \
      --arg nautobot_custodian_member "$naut_cust" \
      --argjson artifact_secrets "$artifacts_json" \
      '{
        state_kms_key: $state_kms_key,
        project_id: $project_id,
        kubernetes_issuer: $kubernetes_issuer,
        kubernetes_jwks_json: $kubernetes_jwks_json,
        omni_operator_member: $omni_operator_member,
        authentik_custodian_member: $authentik_custodian_member,
        nautobot_custodian_member: $nautobot_custodian_member,
        artifact_secrets: $artifact_secrets
      }' > "$work/tfvars.plain.json"

    encrypt_json_file "$work/tfvars.plain.json" "tfvars.sops.json"
    ;;
  refresh-jwks)
    [[ $# -le 1 ]] || usage
    kube_context=${1:-${KUBE_CONTEXT:-sebalabs-kosmos-a}}
    tfvars_file=${GCP_TOFU_TFVARS_FILE:-"$script_dir/tfvars.sops.json"}
    [[ -f "$tfvars_file" ]] || { echo "Missing tfvars SOPS file: $tfvars_file" >&2; exit 1; }

    live_issuer=$(kubectl --context "$kube_context" get --raw /.well-known/openid-configuration |
      jq -er '.issuer | select(type == "string" and length > 0)')
    live_jwks=$(kubectl --context "$kube_context" get --raw /openid/v1/jwks |
      jq -ec 'select((.keys | type == "array") and (.keys | length > 0) and all(.keys[]; type == "object" and (.kty | type == "string" and length > 0) and (.kid | type == "string" and length > 0)))')

    sops --decrypt --input-type json --output-type json "$tfvars_file" > "$work/tfvars.current.json"
    jq -e 'type == "object"' "$work/tfvars.current.json" >/dev/null || {
      echo "ERROR: decrypted tfvars payload must be a JSON object: $tfvars_file" >&2
      exit 1
    }

    current_issuer=$(jq -r '.kubernetes_issuer // ""' "$work/tfvars.current.json")
    current_jwks=$(jq -r '.kubernetes_jwks_json // ""' "$work/tfvars.current.json")

    jwks_canon_filter='{keys: (.keys | sort_by(.kid, .kty, .n, .x))}'
    live_jwks_canon=$(printf '%s' "$live_jwks" | jq -Sc "$jwks_canon_filter")
    current_jwks_canon=""
    if [[ -n "$current_jwks" ]]; then
      current_jwks_canon=$(printf '%s' "$current_jwks" | jq -Sc "$jwks_canon_filter" 2>/dev/null || true)
    fi

    if [[ "$current_issuer" == "$live_issuer" && "$current_jwks_canon" == "$live_jwks_canon" ]]; then
      live_kids=$(printf '%s' "$live_jwks" | jq -rc '[.keys[].kid] | sort')
      echo "tfvars.sops.json already matches live cluster OIDC issuer ($live_issuer) and JWKS kids $live_kids on $kube_context; no changes made."
      exit 0
    fi

    old_kids="[]"
    if [[ -n "$current_jwks_canon" ]]; then
      old_kids=$(printf '%s' "$current_jwks_canon" | jq -rc '[.keys[].kid]')
    fi
    new_kids=$(printf '%s' "$live_jwks_canon" | jq -rc '[.keys[].kid]')

    jq --arg issuer "$live_issuer" --arg jwks "$live_jwks" \
      '.kubernetes_issuer = $issuer | .kubernetes_jwks_json = $jwks' \
      "$work/tfvars.current.json" > "$work/tfvars.updated.json"

    encrypt_json_file "$work/tfvars.updated.json" "$(basename -- "$tfvars_file")"
    echo "Updated OIDC issuer/JWKS from $kube_context: issuer '${current_issuer:-<unset>}' -> '$live_issuer', JWKS kids $old_kids -> $new_kids"
    ;;
  *)
    usage
    ;;
esac

echo "Next: review and run 'just tofu-gcp plan' / 'just tofu-gcp apply'."
