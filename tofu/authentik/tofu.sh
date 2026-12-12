#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$module_directory/../.." && pwd -P)
key_file=${AUTHENTIK_TOFU_STATE_KEY_FILE:-"$module_directory/state-key.sops.yaml"}
kube_context=${AUTHENTIK_TOFU_KUBE_CONTEXT:-sebalabs-kosmos-a}
openbao_namespace=${AUTHENTIK_TOFU_OPENBAO_NAMESPACE:-openbao-admin}
openbao_role=${AUTHENTIK_TOFU_OPENBAO_ROLE:-authentik-tofu}
openbao_secret_path=${AUTHENTIK_TOFU_OPENBAO_SECRET_PATH:-services/authentik/tofu}
bao_addr=${BAO_ADDR:-https://127.0.0.1:18200}
bao_cacert="$repo_root/omni/secrets/openbao-ca.pem"
bootstrap_mode=${AUTHENTIK_TOFU_BOOTSTRAP:-0}

bao_token=""
bao_token_acquired=0

run_bao() {
  (
    unset VAULT_TOKEN BAO_TOKEN BAO_SKIP_VERIFY BAO_TLS_SERVER_NAME BAO_CLIENT_CERT BAO_CLIENT_KEY
    unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
    export BAO_ADDR="$bao_addr"
    export BAO_CACERT="$bao_cacert"
    if [[ -n $bao_token ]]; then
      export BAO_TOKEN="$bao_token"
    fi
    exec bao "$@"
  )
}

cleanup() {
  local status=$?
  trap - EXIT
  if [[ $bao_token_acquired == 1 ]]; then
    if ! run_bao token revoke -self >/dev/null; then
      echo 'ERROR: OpenBao token revocation failed; investigate the short-lived token.' >&2
      status=1
    fi
    bao_token_acquired=0
  fi
  unset bao_token TF_VAR_authentik_token TF_ENCRYPTION
  exit "$status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ -n ${TF_ENCRYPTION:-} ]]; then
  echo 'TF_ENCRYPTION is already set. Unset it before using this root.' >&2
  exit 1
fi
if [[ $key_file != /* || ! -f $key_file ]]; then
  echo 'Provide an existing absolute path for the encrypted Authentik state key.' >&2
  exit 1
fi

for cmd in sops jq tofu; do
  command -v "$cmd" >/dev/null || {
    echo "Missing required command: $cmd" >&2
    exit 1
  }
done

state_passphrase=$(sops --decrypt --extract '["passphrase"]' "$key_file")
export TF_ENCRYPTION
TF_ENCRYPTION=$(AUTHENTIK_STATE_PASSPHRASE="$state_passphrase" jq -cn \
  '{key_provider: {pbkdf2: {authentik: {passphrase: env.AUTHENTIK_STATE_PASSPHRASE}}}}')
unset state_passphrase

subcommand=${1:-}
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
      if [[ ! $bao_addr =~ ^https://127\.0\.0\.1:[0-9]+$ ]]; then
        echo 'Refusing BAO_ADDR other than an IPv4 loopback HTTPS OpenBao forward (e.g. https://127.0.0.1:18200).' >&2
        exit 1
      fi
      if [[ ! -f $bao_cacert || -L $bao_cacert ]]; then
        echo "OpenBao public CA missing or symlinked: $bao_cacert" >&2
        exit 1
      fi
      for cmd in kubectl bao; do
        command -v "$cmd" >/dev/null || {
          echo "Missing required command: $cmd" >&2
          exit 1
        }
      done

      bao_token=$(
        kubectl --context "$kube_context" -n "$openbao_namespace" \
          create token "$openbao_role" --audience=openbao --duration=10m |
          run_bao write -format=json auth/kubernetes/login "role=$openbao_role" jwt=- |
          jq -er '.auth.client_token | select(type == "string" and length > 0)'
      )
      bao_token_acquired=1

      TF_VAR_authentik_token=$(
        run_bao kv get -mount=kv -format=json "$openbao_secret_path" |
          jq -er '.data.data.token | select(type == "string" and length > 0)'
      )
      export TF_VAR_authentik_token
      ;;
    *)
      echo 'AUTHENTIK_TOFU_BOOTSTRAP must be 0 or 1.' >&2
      exit 1
      ;;
  esac
fi

set +e
tofu -chdir="$module_directory" "$@"
tofu_status=$?
set -e
exit "$tofu_status"
