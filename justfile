set working-directory := "ansible"
set positional-arguments

# SOPS loads Secure Enclave identities from its standard age keys file on macOS.
# Keep the YubiKey identity available as a fallback on every platform.
export SOPS_AGE_KEY_CMD := "age-plugin-yubikey --identity"

# List available commands.
default:
    @just --list

# Run an ad-hoc Ansible command.
ansible *args:
    @ansible "$@"

# Run an Ansible playbook.
ansible-playbook *args:
    @ansible-playbook "$@"

# Inspect the Ansible inventory. Output can contain decrypted secrets.
ansible-inventory *args:
    @ansible-inventory "$@"

# Manage Ansible collections.
ansible-galaxy *args:
    @ansible-galaxy "$@"

# Manage Kanidm identities with OpenTofu.
kanidm-tofu *args:
    @bash ../tofu/kanidm/tofu.sh "$@"

# Create or edit encrypted files with the same age identity command.
sops *args:
    @sops "$@"
