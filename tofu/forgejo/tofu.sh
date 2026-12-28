#!/usr/bin/env bash
set +x
set -euo pipefail

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$module_directory/../.." && pwd -P)

# shellcheck source=../lib/tofu-common.sh
source "$repo_root/tofu/lib/tofu-common.sh"
tofu_common_init

kube_context=${FORGEJO_TOFU_KUBE_CONTEXT:-k8s-admin}
openbao_namespace=${FORGEJO_TOFU_OPENBAO_NAMESPACE:-openbao-admin}
openbao_role=${FORGEJO_TOFU_OPENBAO_ROLE:-forgejo-tofu}
openbao_secret_path=${FORGEJO_TOFU_OPENBAO_SECRET_PATH:-services/forgejo/tofu}
bootstrap_mode=${FORGEJO_TOFU_BOOTSTRAP:-0}
forgejo_port_forward=${FORGEJO_TOFU_PORT_FORWARD:-0}
subcommand=${1:-}

export AWS_PROFILE="${AWS_PROFILE:-sebalabs-admin}"
tofu_require_cmds tofu

needs_forgejo_token=1
case "$subcommand" in
  "" | init | validate | fmt | show | output | state | providers | version | graph | metadata | -h | --help | -help | -version | --version)
    needs_forgejo_token=0
    ;;
esac

if [[ $needs_forgejo_token == 1 ]]; then
  case "$bootstrap_mode" in
    1)
      if [[ -z ${TF_VAR_forgejo_api_token:-} ]]; then
        echo 'FORGEJO_TOFU_BOOTSTRAP=1 requires TF_VAR_forgejo_api_token to be set.' >&2
        exit 1
      fi
      ;;
    0)
      if [[ -n ${TF_VAR_forgejo_api_token:-} ]]; then
        echo 'TF_VAR_forgejo_api_token is already set. Unset it to fetch from OpenBao, or set FORGEJO_TOFU_BOOTSTRAP=1 for one-time bootstrap.' >&2
        exit 1
      fi
      if [[ -n ${VAULT_TOKEN:-} ]]; then
        echo 'VAULT_TOKEN is already set. Unset it so tofu.sh mints a short-lived OpenBao token.' >&2
        exit 1
      fi

      tofu_openbao_ensure_addr "$kube_context"
      tofu_openbao_login_k8s "$kube_context" "$openbao_namespace" "$openbao_role"

      TF_VAR_forgejo_api_token=$(
        tofu_run_bao kv get -mount=kv -format=json "$openbao_secret_path" |
          jq -er '.data.data.token | select(type == "string" and length > 0)'
      )
      export TF_VAR_forgejo_api_token

      # tofu/forgejo does not use the Vault provider; avoid passing VAULT_TOKEN to tofu.
      unset VAULT_TOKEN
      ;;
    *)
      echo 'FORGEJO_TOFU_BOOTSTRAP must be 0 or 1.' >&2
      exit 1
      ;;
  esac

  if [[ "$forgejo_port_forward" == "1" && -z "${TF_VAR_forgejo_host:-}" ]]; then
    forgejo_pf_port=""
    tofu_start_port_forward "$kube_context" forgejo svc/forgejo-http 3000 forgejo_pf_port
    export TF_VAR_forgejo_host="http://127.0.0.1:${forgejo_pf_port}"
  fi
fi

tofu_exec "$module_directory" "$@"
