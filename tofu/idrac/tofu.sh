#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
key_file=${IDRAC_TOFU_STATE_KEY_FILE:-"$module_directory/state-key.sops.yaml"}

if [[ -n ${TF_ENCRYPTION:-} ]]; then
  echo "TF_ENCRYPTION is already set; refusing to override it" >&2
  exit 1
fi
if [[ $key_file != /* ]]; then
  echo "IDRAC_TOFU_STATE_KEY_FILE must be an absolute path" >&2
  exit 1
fi
if [[ ! -f $key_file ]]; then
  echo "State key file not found: $key_file" >&2
  exit 1
fi

IDRAC_TOFU_PASSPHRASE=$(sops --decrypt --extract '["passphrase"]' "$key_file")
if (( ${#IDRAC_TOFU_PASSPHRASE} < 16 )); then
  echo "State passphrase must contain at least 16 characters" >&2
  exit 1
fi
export IDRAC_TOFU_PASSPHRASE
TF_ENCRYPTION=$(jq -cn '{key_provider: {pbkdf2: {idrac: {passphrase: env.IDRAC_TOFU_PASSPHRASE}}}}')
export TF_ENCRYPTION
unset IDRAC_TOFU_PASSPHRASE
exec tofu -chdir="$module_directory" "$@"
