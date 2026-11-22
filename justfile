set positional-arguments

# SOPS loads Secure Enclave identities from its standard age keys file on macOS.
# Keep the YubiKey identity available as a fallback on every platform.
export SOPS_AGE_KEY_CMD := "age-plugin-yubikey --identity"

# List available commands.
default:
    @just --list

# Run an ad-hoc Ansible command.
ansible *args:
    @cd ansible && ansible "$@"

# Run an Ansible playbook.
ansible-playbook *args:
    @cd ansible && ansible-playbook "$@"

# Inspect the Ansible inventory. Output can contain decrypted secrets.
ansible-inventory *args:
    @cd ansible && ansible-inventory "$@"

# Manage Ansible collections.
ansible-galaxy *args:
    @cd ansible && ansible-galaxy "$@"

# Manage Kanidm identities with OpenTofu.
tofu-kanidm *args:
    @bash tofu/kanidm/tofu.sh "$@"

# Manage Dell iDRAC settings with encrypted OpenTofu state.
tofu-idrac *args:
    @bash tofu/idrac/tofu.sh "$@"

# Create or edit encrypted files with the same age identity command.
sops *args:
    @sops "$@"
