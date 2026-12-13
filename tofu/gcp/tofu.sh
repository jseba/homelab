#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
secret_file=${ARGOCD_REPO_SECRET_FILE:-"$module_directory/argocd-repo-github-app.sops.json"}

case "${1:-}" in
  plan|apply|refresh|destroy)
    if [[ -f "$secret_file" ]]; then
      payload=$(sops --decrypt --input-type json --output-type json "$secret_file")
      printf '%s' "$payload" | jq -e '
        keys == ["githubAppID", "githubAppInstallationID", "githubAppPrivateKey"] and
        all(.[]; type == "string" and length > 0)
      ' >/dev/null
      export TF_VAR_argocd_repo_github_app_json="$payload"
      unset payload
    fi
    ;;
esac

exec tofu -chdir="$module_directory" "$@"
