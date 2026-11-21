#!/usr/bin/env bash
# Creates persistent ciphertext once; never contacts or modifies an iDRAC.
set +x
set -euo pipefail
umask 077

script_dir=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd -- "$script_dir/.."
output=ansible/group_vars/idracs.sops.yaml
[[ ! -e "$output" && ! -L "$output" ]] || {
  printf '%s\n' 'Refusing to replace existing iDRAC credential ciphertext.' >&2
  exit 1
}
[[ -r /dev/tty && -w /dev/tty ]] || {
  printf '%s\n' 'A controlling terminal is required for hidden current-root-password input.' >&2
  exit 1
}
command -v sops >/dev/null
# The Ansible controller Python has PyYAML; do not assume system Python does.
if [[ -n "${IDRAC_PYTHON:-}" ]]; then
  python=$IDRAC_PYTHON
else
  ansible_playbook=$(command -v ansible-playbook)
  IFS= read -r shebang < "$ansible_playbook"
  python=${shebang#\#!}
  [[ "$python" = /* && "$python" != *' '* && -x "$python" ]] || {
    printf '%s\n' 'Set IDRAC_PYTHON to the absolute Ansible controller Python path (with PyYAML).' >&2
    exit 1
  }
fi
[[ "$python" = /* && -x "$python" ]] || {
  printf '%s\n' 'IDRAC_PYTHON must name an executable absolute path.' >&2
  exit 1
}

(
  set -o noclobber
  # Install cleanup only after successful exclusive creation. Never delete a
  # pre-existing file when noclobber refuses it, including a concurrent creator.
  exec 3> "$output"
  trap 'rm -f -- "$output"' EXIT
  "$python" - <<'PY' | sops --encrypt --input-type json --output-type yaml \
    --filename-override ansible/group_vars/idracs.sops.yaml /dev/stdin >&3
import getpass
import json
import re
import secrets
import string
import sys
import yaml

with open("ansible/idrac-inventory.yml", encoding="utf-8") as stream:
    group = yaml.safe_load(stream)["all"]["children"]["idracs"]
hosts = group["hosts"]
if not isinstance(hosts, dict) or not hosts or any(
    not isinstance(host, str) or not re.fullmatch(r"idrac-[A-Za-z0-9]{7}", host)
    for host in hosts
):
    raise SystemExit("Invalid iDRAC inventory host keys; no credentials generated.")
# Refuse getpass's echoing/nonterminal fallback, even if /dev/tty exists but the
# process has no controlling terminal.
with open("/dev/tty", "w", encoding="utf-8") as terminal:
    alphabet = string.ascii_letters + string.digits + "!@#%_-"
    generated = set()

    def password():
        while True:
            value = "".join(secrets.choice(alphabet) for _ in range(32))
            if (value not in generated and any(c.isupper() for c in value)
                    and any(c.islower() for c in value)
                    and any(c.isdigit() for c in value)
                    and any(c in "!@#%_-" for c in value)):
                generated.add(value)
                return value

    credentials = {}
    for host in hosts:
        current = getpass.getpass(f"{host}: CURRENT root password (not assumed factory default): ", stream=terminal)
        if not current:
            raise SystemExit("Current root password must not be empty; ciphertext creation cancelled.")
        confirm = getpass.getpass(f"{host}: confirm current root password: ", stream=terminal)
        if current != confirm:
            raise SystemExit("Root password confirmation did not match; ciphertext creation cancelled.")
        credentials[host] = {
            "bootstrap_password": current,
            "admin_password": password(),
            "root_recovery_password": password(),
            "user_passwords": {},
        }
json.dump({"idrac_credentials": credentials}, sys.stdout)
sys.stdout.write("\n")
PY
  exec 3>&-
  trap - EXIT
)
printf '%s\n' 'Saved encrypted iDRAC credentials; no device has been changed.'
