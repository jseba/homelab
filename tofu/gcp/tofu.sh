#!/usr/bin/env bash
set +x
set -euo pipefail

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$module_directory/../.." && pwd -P)

# shellcheck source=../lib/tofu-common.sh
source "$repo_root/tofu/lib/tofu-common.sh"
tofu_common_init

subcommand=${1:-}
tofu_require_cmds tofu

verify_live_kubernetes_jwks() {
  if [[ "${GCP_TOFU_SKIP_LIVE_JWKS_CHECK:-0}" == "1" ]]; then
    echo "WARNING: skipping live Kubernetes OIDC issuer/JWKS verification (GCP_TOFU_SKIP_LIVE_JWKS_CHECK=1)." >&2
    return 0
  fi

  local kube_context=${KUBE_CONTEXT:-sebalabs-kosmos-a}
  tofu_require_cmds kubectl jq

  if [[ -z "${TF_VAR_kubernetes_issuer:-}" || -z "${TF_VAR_kubernetes_jwks_json:-}" ]]; then
    echo "ERROR: TF_VAR_kubernetes_issuer and TF_VAR_kubernetes_jwks_json must be set before running tofu-gcp $subcommand. Run 'just gcp-refresh-jwks' or check tofu/gcp/tfvars.sops.json." >&2
    exit 1
  fi

  local live_issuer live_jwks
  if ! live_issuer=$(kubectl --context "$kube_context" get --raw /.well-known/openid-configuration 2>/dev/null |
      jq -er '.issuer | select(type == "string" and length > 0)'); then
    echo "ERROR: failed to fetch live Kubernetes OIDC issuer from context '$kube_context'. Refusing to proceed (fail-closed) to avoid pushing stale WIF keys; verify kubeconfig connectivity or set GCP_TOFU_SKIP_LIVE_JWKS_CHECK=1 only if intentionally running offline." >&2
    exit 1
  fi
  if ! live_jwks=$(kubectl --context "$kube_context" get --raw /openid/v1/jwks 2>/dev/null |
      jq -ec 'select((.keys | type == "array") and (.keys | length > 0) and all(.keys[]; type == "object" and (.kty | type == "string" and length > 0) and (.kid | type == "string" and length > 0)))'); then
    echo "ERROR: failed to fetch valid live Kubernetes JWKS from context '$kube_context'. Refusing to proceed (fail-closed) to avoid pushing stale WIF keys; set GCP_TOFU_SKIP_LIVE_JWKS_CHECK=1 only if intentionally running offline." >&2
    exit 1
  fi

  local jwks_canon_filter='{keys: (.keys | sort_by(.kid, .kty, .n, .x))}'
  local configured_jwks_canon live_jwks_canon
  if ! configured_jwks_canon=$(printf '%s' "$TF_VAR_kubernetes_jwks_json" | jq -Sc "$jwks_canon_filter" 2>/dev/null); then
    echo "ERROR: configured TF_VAR_kubernetes_jwks_json is not valid JWKS JSON. Run 'just gcp-refresh-jwks'." >&2
    exit 1
  fi
  live_jwks_canon=$(printf '%s' "$live_jwks" | jq -Sc "$jwks_canon_filter")

  if [[ "$TF_VAR_kubernetes_issuer" != "$live_issuer" ]]; then
    echo "ERROR: kubernetes_issuer mismatch against live cluster '$kube_context' (configured: '$TF_VAR_kubernetes_issuer', live: '$live_issuer'). Run 'just gcp-refresh-jwks' before 'just tofu-gcp $subcommand'." >&2
    exit 1
  fi

  if [[ "$configured_jwks_canon" != "$live_jwks_canon" ]]; then
    local configured_kids live_kids
    configured_kids=$(printf '%s' "$configured_jwks_canon" | jq -rc '[.keys[].kid]')
    live_kids=$(printf '%s' "$live_jwks_canon" | jq -rc '[.keys[].kid]')
    echo "ERROR: kubernetes_jwks_json mismatch against live cluster '$kube_context' (configured kids: $configured_kids, live kids: $live_kids). Run 'just gcp-refresh-jwks' before 'just tofu-gcp $subcommand' to avoid breaking GCP Workload Identity Federation." >&2
    exit 1
  fi
}

if tofu_subcommand_needs_state "$subcommand"; then
  tofu_load_tfvars_sops "${GCP_TOFU_TFVARS_FILE:-"$module_directory/tfvars.sops.json"}"
fi

case "$subcommand" in
  plan | apply | refresh)
    verify_live_kubernetes_jwks
    ;;
esac

case "$subcommand" in
  plan | apply | refresh | destroy)
    tofu_decrypt_json_secret \
      "${ARGOCD_REPO_SECRET_FILE:-"$module_directory/argocd-repo-github-app.sops.json"}" \
      'keys == ["githubAppID", "githubAppInstallationID", "githubAppPrivateKey"] and all(.[]; type == "string" and length > 0)' \
      TF_VAR_argocd_repo_github_app_json

    tofu_decrypt_json_secret \
      "${ACME_ACCOUNT_STAGING_SECRET_FILE:-"$module_directory/acme-account-staging.sops.json"}" \
      'keys == ["tls.key"] and all(.[]; type == "string" and length > 0)' \
      TF_VAR_acme_account_staging_json

    tofu_decrypt_json_secret \
      "${ACME_ACCOUNT_PROD_SECRET_FILE:-"$module_directory/acme-account-prod.sops.json"}" \
      'keys == ["tls.key"] and all(.[]; type == "string" and length > 0)' \
      TF_VAR_acme_account_prod_json

    tofu_decrypt_json_secret \
      "${LINSTOR_CONTROLLER_TLS_SECRET_FILE:-"$module_directory/linstor-controller-internal-tls.sops.json"}" \
      'keys == ["ca.crt", "tls.crt", "tls.key"] and all(.[]; type == "string" and length > 0)' \
      TF_VAR_linstor_controller_internal_tls_json

    tofu_decrypt_json_secret \
      "${LINSTOR_SATELLITE_TLS_SECRET_FILE:-"$module_directory/linstor-satellite-internal-tls.sops.json"}" \
      'keys == ["ca.crt", "tls.crt", "tls.key"] and all(.[]; type == "string" and length > 0)' \
      TF_VAR_linstor_satellite_internal_tls_json

    tofu_decrypt_json_secret \
      "${AUTHENTIK_SIGNING_KEY_SECRET_FILE:-"$module_directory/authentik-signing-key.sops.json"}" \
      'keys == ["AUTHENTIK_SECRET_KEY"] and (.AUTHENTIK_SECRET_KEY | type == "string" and test("^[0-9a-f]{128}$"))' \
      TF_VAR_authentik_signing_key \
      AUTHENTIK_SECRET_KEY

    tofu_decrypt_json_secret \
      "${NAUTOBOT_SECRET_KEY_SECRET_FILE:-"$module_directory/nautobot-secret-key.sops.json"}" \
      'keys == ["NAUTOBOT_SECRET_KEY"] and (.NAUTOBOT_SECRET_KEY | type == "string" and test("^[0-9a-f]{128}$"))' \
      TF_VAR_nautobot_secret_key \
      NAUTOBOT_SECRET_KEY
    ;;
esac

tofu_exec "$module_directory" "$@"
