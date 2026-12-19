#!/usr/bin/env bash
set +x
set -euo pipefail

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$module_directory/../.." && pwd -P)

# shellcheck source=../lib/tofu-common.sh
source "$repo_root/tofu/lib/tofu-common.sh"
tofu_common_init

kube_context=${OPENBAO_TOFU_KUBE_CONTEXT:-sebalabs-kosmos-a}
openbao_namespace=${OPENBAO_TOFU_NAMESPACE:-openbao-admin}
bao_cacert="$repo_root/k8s/bootstrap/secrets/openbao-ca.pem"
bootstrap_mode=${OPENBAO_TOFU_BOOTSTRAP:-0}
subcommand=${1:-}

tofu_require_cmds tofu

if tofu_subcommand_needs_state "$subcommand"; then
  tofu_load_tfvars_sops "${OPENBAO_TOFU_TFVARS_FILE:-"$module_directory/tfvars.sops.json"}"
fi

needs_openbao_api=0
default_role="openbao-tofu"
case "$subcommand" in
  plan | refresh)
    needs_openbao_api=1
    default_role="openbao-tofu"
    ;;
  apply | destroy | import)
    needs_openbao_api=1
    default_role="openbao-tofu-apply"
    ;;
esac

if [[ "$needs_openbao_api" == "1" ]]; then
  openbao_role=${OPENBAO_TOFU_ROLE:-$default_role}
  case "$bootstrap_mode" in
    1)
      if [[ -z "${VAULT_TOKEN:-}" ]]; then
        echo 'OPENBAO_TOFU_BOOTSTRAP=1 requires VAULT_TOKEN to be set.' >&2
        exit 1
      fi
      tofu_openbao_ensure_addr "$kube_context" "$bao_cacert"
      export VAULT_ADDR="$TOFU_BAO_ADDR"
      export VAULT_CACERT="$TOFU_BAO_CACERT"
      ;;
    0)
      if [[ -n "${VAULT_TOKEN:-}" ]]; then
        echo 'VAULT_TOKEN is already set. Unset it so tofu.sh mints a short-lived OpenBao token, or set OPENBAO_TOFU_BOOTSTRAP=1.' >&2
        exit 1
      fi
      tofu_openbao_ensure_addr "$kube_context" "$bao_cacert"
      tofu_openbao_login_k8s "$kube_context" "$openbao_namespace" "$openbao_role"
      ;;
    *)
      echo 'OPENBAO_TOFU_BOOTSTRAP must be 0 or 1.' >&2
      exit 1
      ;;
  esac
fi

tofu_exec "$module_directory" "$@"
