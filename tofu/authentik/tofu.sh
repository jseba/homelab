#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
key_file=${AUTHENTIK_TOFU_STATE_KEY_FILE:-"$module_directory/state-key.sops.yaml"}

if [[ -n ${TF_ENCRYPTION:-} ]]; then
  echo 'TF_ENCRYPTION is already set. Unset it before using this root.' >&2
  exit 1
fi
if [[ $key_file != /* || ! -f $key_file ]]; then
  echo 'Provide an existing absolute path for the encrypted Authentik state key.' >&2
  exit 1
fi

state_passphrase=$(sops --decrypt --extract '["passphrase"]' "$key_file")
export TF_ENCRYPTION
TF_ENCRYPTION=$(AUTHENTIK_STATE_PASSPHRASE="$state_passphrase" jq -cn \
  '{key_provider: {pbkdf2: {authentik: {passphrase: env.AUTHENTIK_STATE_PASSPHRASE}}}}')
unset state_passphrase
exec tofu -chdir="$module_directory" "$@"
