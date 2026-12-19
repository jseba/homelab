#!/usr/bin/env bash
set +x
set -euo pipefail

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$module_directory/../.." && pwd -P)

# shellcheck source=../lib/tofu-common.sh
source "$repo_root/tofu/lib/tofu-common.sh"
tofu_common_init

key_file=${AUTHENTIK_TOFU_STATE_KEY_FILE:-"$module_directory/state-key.sops.yaml"}
kube_context=${AUTHENTIK_TOFU_KUBE_CONTEXT:-sebalabs-kosmos-a}
openbao_namespace=${AUTHENTIK_TOFU_OPENBAO_NAMESPACE:-openbao-admin}
openbao_role=${AUTHENTIK_TOFU_OPENBAO_ROLE:-authentik-tofu}
openbao_secret_path=${AUTHENTIK_TOFU_OPENBAO_SECRET_PATH:-services/authentik/tofu}
bao_cacert="$repo_root/k8s/bootstrap/secrets/openbao-ca.pem"
bootstrap_mode=${AUTHENTIK_TOFU_BOOTSTRAP:-0}
authentik_port_forward=${AUTHENTIK_TOFU_PORT_FORWARD:-0}
subcommand=${1:-}

tofu_require_cmds tofu

if tofu_subcommand_needs_state "$subcommand"; then
  if [[ -n ${TF_ENCRYPTION:-} ]]; then
    echo 'TF_ENCRYPTION is already set. Unset it before using this root.' >&2
    exit 1
  fi
  if [[ $key_file != /* || ! -f $key_file ]]; then
    echo 'Provide an existing absolute path for the encrypted Authentik state key.' >&2
    exit 1
  fi
  tofu_require_cmds sops jq

  state_passphrase=$(sops --decrypt --extract '["passphrase"]' "$key_file")
  export TF_ENCRYPTION
  TF_ENCRYPTION=$(AUTHENTIK_STATE_PASSPHRASE="$state_passphrase" jq -cn \
    '{key_provider: {pbkdf2: {authentik: {passphrase: env.AUTHENTIK_STATE_PASSPHRASE}}}}')
  unset state_passphrase
fi

needs_authentik_token=1
case "$subcommand" in
  "" | init | validate | fmt | show | output | state | providers | version | graph | metadata | -h | --help | -help | -version | --version)
    needs_authentik_token=0
    ;;
esac

if [[ $needs_authentik_token == 1 ]]; then
  case "$bootstrap_mode" in
    1)
      if [[ -z ${TF_VAR_authentik_token:-} ]]; then
        echo 'AUTHENTIK_TOFU_BOOTSTRAP=1 requires TF_VAR_authentik_token to be set.' >&2
        exit 1
      fi
      ;;
    0)
      if [[ -n ${TF_VAR_authentik_token:-} ]]; then
        echo 'TF_VAR_authentik_token is already set. Unset it to fetch from OpenBao, or set AUTHENTIK_TOFU_BOOTSTRAP=1 for one-time bootstrap.' >&2
        exit 1
      fi
      if [[ -n ${VAULT_TOKEN:-} ]]; then
        echo 'VAULT_TOKEN is already set. Unset it so tofu.sh mints a short-lived OpenBao token.' >&2
        exit 1
      fi

      tofu_openbao_ensure_addr "$kube_context" "$bao_cacert"
      tofu_openbao_login_k8s "$kube_context" "$openbao_namespace" "$openbao_role"

      TF_VAR_authentik_token=$(
        tofu_run_bao kv get -mount=kv -format=json "$openbao_secret_path" |
          jq -er '.data.data.token | select(type == "string" and length > 0)'
      )
      export TF_VAR_authentik_token
      ;;
    *)
      echo 'AUTHENTIK_TOFU_BOOTSTRAP must be 0 or 1.' >&2
      exit 1
      ;;
  esac

  if [[ "$authentik_port_forward" == "1" && -z "${TF_VAR_authentik_url:-}" ]]; then
    authentik_pf_port=""
    tofu_start_port_forward "$kube_context" authentik svc/authentik-server 80 authentik_pf_port
    export TF_VAR_authentik_url="http://127.0.0.1:${authentik_pf_port}"
  fi
fi

tofu_exec "$module_directory" "$@"
