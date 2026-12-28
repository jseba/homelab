#!/usr/bin/env bash
# Shared lifecycle library for tofu/{aws,openbao,authentik}/tofu.sh wrappers.
# Provides SOPS in-memory variable/secret loading, managed loopback
# kubectl port-forwards, and short-lived OpenBao Kubernetes auth login/revoke.

TOFU_COMMON_WORKDIR=""
TOFU_COMMON_PF_PIDS=()
TOFU_BAO_ADDR=""
TOFU_BAO_CACERT=""
TOFU_BAO_TOKEN=""
TOFU_BAO_TOKEN_ACQUIRED=0

tofu_require_cmds() {
  local cmd
  for cmd in "$@"; do
    command -v "$cmd" >/dev/null 2>&1 || {
      echo "Missing required command: $cmd" >&2
      exit 1
    }
  done
}

tofu_subcommand_needs_state() {
  case "${1:-}" in
    "" | fmt | validate | version | -h | --help | -help | -version | --version)
      return 1
      ;;
    *)
      return 0
      ;;
  esac
}

tofu_kubectl() {
  local kube_context=$1
  shift
  local args=(--context "$kube_context")
  if [[ -n "${KUBE_API_SERVER:-}" ]]; then
    args+=(--server "$KUBE_API_SERVER")
  fi
  if [[ -n "${KUBE_TLS_SERVER_NAME:-}" ]]; then
    args+=(--tls-server-name "$KUBE_TLS_SERVER_NAME")
  fi
  kubectl "${args[@]}" "$@"
}

tofu_run_bao() {
  (
    unset VAULT_TOKEN BAO_TOKEN BAO_SKIP_VERIFY BAO_TLS_SERVER_NAME BAO_CLIENT_CERT BAO_CLIENT_KEY BAO_CACERT
    unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
    export BAO_ADDR="$TOFU_BAO_ADDR"
    if [[ -n "$TOFU_BAO_CACERT" ]]; then
      export BAO_CACERT="$TOFU_BAO_CACERT"
    fi
    if [[ -n "$TOFU_BAO_TOKEN" ]]; then
      export BAO_TOKEN="$TOFU_BAO_TOKEN"
    fi
    exec bao "$@"
  )
}

tofu_common_cleanup() {
  local status=$?
  trap - EXIT
  if [[ "$TOFU_BAO_TOKEN_ACQUIRED" == "1" ]]; then
    if ! tofu_run_bao token revoke -self >/dev/null 2>&1; then
      echo 'ERROR: OpenBao token revocation failed; investigate the short-lived token.' >&2
      status=1
    fi
    TOFU_BAO_TOKEN_ACQUIRED=0
  fi

  local pid
  for pid in "${TOFU_COMMON_PF_PIDS[@]+"${TOFU_COMMON_PF_PIDS[@]}"}"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
  TOFU_COMMON_PF_PIDS=()

  if [[ -n "$TOFU_COMMON_WORKDIR" && -d "$TOFU_COMMON_WORKDIR" ]]; then
    rm -rf -- "$TOFU_COMMON_WORKDIR"
  fi

  unset TOFU_BAO_TOKEN VAULT_TOKEN VAULT_ADDR VAULT_CACERT TF_VAR_authentik_token TF_VAR_forgejo_api_token TF_ENCRYPTION
  exit "$status"
}

tofu_common_init() {
  set +x
  set -euo pipefail
  umask 077
  TOFU_COMMON_WORKDIR=$(mktemp -d "${TMPDIR:-/tmp}/tofu-wrapper.XXXXXXXXXX")
  trap tofu_common_cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

tofu_load_tfvars_sops() {
  local tfvars_file=$1
  [[ -f "$tfvars_file" ]] || return 0
  tofu_require_cmds sops jq

  local payload key val_type val tf_var
  payload=$(sops --decrypt --input-type json --output-type json "$tfvars_file")
  printf '%s' "$payload" | jq -e 'type == "object"' >/dev/null || {
    echo "ERROR: decrypted tfvars payload must be a JSON object: $tfvars_file" >&2
    exit 1
  }

  while IFS= read -r key; do
    [[ "$key" =~ ^[a-z][a-z0-9_]*$ ]] || {
      echo "ERROR: invalid variable name in $tfvars_file: $key" >&2
      exit 1
    }
    tf_var="TF_VAR_${key}"
    # Allow explicit caller TF_VAR_* overrides to take precedence.
    [[ -z "${!tf_var+x}" ]] || continue

    val_type=$(printf '%s' "$payload" | jq -r --arg k "$key" '.[$k] | type')
    case "$val_type" in
      null)
        continue
        ;;
      string)
        val=$(printf '%s' "$payload" | jq -ej --arg k "$key" '.[$k]')
        ;;
      *)
        val=$(printf '%s' "$payload" | jq -ec --arg k "$key" '.[$k]')
        ;;
    esac
    export "$tf_var=$val"
    unset val
  done < <(printf '%s' "$payload" | jq -r 'keys[]')

  unset payload
}

tofu_decrypt_json_secret() {
  local secret_file=$1
  local jq_check=$2
  local tf_var=$3
  local extract_key=${4:-}

  [[ -f "$secret_file" ]] || return 0
  tofu_require_cmds sops jq

  local payload value
  payload=$(sops --decrypt --input-type json --output-type json "$secret_file")
  printf '%s' "$payload" | jq -e "$jq_check" >/dev/null || {
    echo "ERROR: decrypted payload failed schema validation: $secret_file" >&2
    exit 1
  }

  if [[ -n "$extract_key" ]]; then
    value=$(printf '%s' "$payload" | jq -ej --arg k "$extract_key" '.[$k]')
    export "$tf_var=$value"
    unset value
  else
    export "$tf_var=$payload"
  fi
  unset payload
}

tofu_start_port_forward() {
  local kube_context=$1
  local namespace=$2
  local target=$3
  local remote_port=$4
  local out_var=$5
  local timeout_secs=${TOFU_PORT_FORWARD_TIMEOUT:-15}

  tofu_require_cmds kubectl

  local pf_log="$TOFU_COMMON_WORKDIR/pf-${namespace}-${remote_port}-$$-${#TOFU_COMMON_PF_PIDS[@]}.log"
  tofu_kubectl "$kube_context" -n "$namespace" port-forward \
    --address 127.0.0.1 "$target" "0:${remote_port}" >"$pf_log" 2>&1 &
  local pf_pid=$!
  TOFU_COMMON_PF_PIDS+=("$pf_pid")

  local deadline=$(( $(date +%s) + timeout_secs ))
  local local_port=""
  while :; do
    if [[ -f "$pf_log" ]]; then
      local_port=$(sed -nE 's/^Forwarding from 127\.0\.0\.1:([0-9]+) ->.*/\1/p' "$pf_log" | head -n 1 || true)
      if [[ -n "$local_port" ]]; then
        break
      fi
    fi
    if ! kill -0 "$pf_pid" 2>/dev/null; then
      echo "ERROR: kubectl port-forward to ${namespace}/${target}:${remote_port} exited unexpectedly:" >&2
      cat "$pf_log" >&2 || true
      exit 1
    fi
    if (( $(date +%s) >= deadline )); then
      echo "ERROR: timed out waiting for kubectl port-forward to ${namespace}/${target}:${remote_port}:" >&2
      cat "$pf_log" >&2 || true
      exit 1
    fi
    sleep 0.1
  done

  printf -v "$out_var" '%s' "$local_port"
}

tofu_openbao_ensure_addr() {
  local kube_context=$1
  local cacert=${2:-}

  if [[ -n "$cacert" ]]; then
    if [[ ! -f "$cacert" || -L "$cacert" ]]; then
      echo "OpenBao CA file missing or symlinked: $cacert" >&2
      exit 1
    fi
    TOFU_BAO_CACERT="$cacert"
  else
    TOFU_BAO_CACERT=""
  fi

  local addr="${BAO_ADDR:-https://openbao.apps.jseba.dev}"
  if [[ "$addr" == "https://openbao.apps.jseba.dev" || "$addr" =~ ^https://127\.0\.0\.1:[0-9]+$ ]]; then
    TOFU_BAO_ADDR="$addr"
    return 0
  fi

  echo 'Refusing BAO_ADDR other than https://openbao.apps.jseba.dev or an IPv4 loopback HTTPS forward.' >&2
  exit 1
}

tofu_openbao_login_k8s() {
  local kube_context=$1
  local namespace=$2
  local role=$3
  local duration=${4:-10m}

  tofu_require_cmds kubectl bao jq

  TOFU_BAO_TOKEN=$(
    tofu_kubectl "$kube_context" -n "$namespace" \
      create token "$role" --audience=openbao --duration="$duration" |
      tofu_run_bao write -format=json auth/kubernetes/login "role=$role" jwt=- |
      jq -er '.auth.client_token | select(type == "string" and length > 0)'
  )
  TOFU_BAO_TOKEN_ACQUIRED=1

  export VAULT_ADDR="$TOFU_BAO_ADDR"
  if [[ -n "$TOFU_BAO_CACERT" ]]; then
    export VAULT_CACERT="$TOFU_BAO_CACERT"
  else
    unset VAULT_CACERT
  fi
  export VAULT_TOKEN="$TOFU_BAO_TOKEN"
}

tofu_exec() {
  local module_directory=$1
  shift
  local status=0
  set +e
  tofu -chdir="$module_directory" "$@"
  status=$?
  set -e
  exit "$status"
}
