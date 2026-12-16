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
    ;;
esac

