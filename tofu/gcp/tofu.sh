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

if tofu_subcommand_needs_state "$subcommand"; then
  tofu_load_tfvars_sops "${GCP_TOFU_TFVARS_FILE:-"$module_directory/tfvars.sops.json"}"
fi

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
