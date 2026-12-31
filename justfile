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

# Idempotently create and harden the out-of-band AWS S3 bucket and shared KMS key for OpenTofu state.
tofu-bootstrap-aws-state:
    @bash tofu/bootstrap-aws-state.sh

# Manage Tier-0 AWS foundation, OIDC, KMS, CloudTrail, and write-only secrets out-of-cluster.
tofu-aws-admin *args:
    @bash tofu/aws-admin/tofu.sh "$@"

# Manage Tier-1 AWS workload resources (app backups, ECR, ESO roles) with OpenTofu.
tofu-aws *args:
    @bash tofu/aws/tofu.sh "$@"

# Encrypt or rotate a Tier-0 foundation secret payload into tofu/aws-admin/*.sops.json.
aws-encrypt-secret *args:
    @bash tofu/aws-admin/encrypt-secret.sh "$@"

# Refresh kubernetes_jwks_json in tofu/aws-admin/tfvars.sops.json from the live cluster.
aws-refresh-jwks context="k8s-admin":
    @bash tofu/aws-admin/encrypt-secret.sh refresh-jwks "$@"

# Manage Authentik configuration with OpenTofu.
tofu-authentik *args:
    @bash tofu/authentik/tofu.sh "$@"

# Manage Forgejo configuration with OpenTofu.
tofu-forgejo *args:
    @bash tofu/forgejo/tofu.sh "$@"

# Manage OpenBao mounts, auth roles, and policies with OpenTofu.
tofu-openbao *args:
    @bash tofu/openbao/tofu.sh "$@"

# Create or edit encrypted files with the same age identity command.
sops *args:
    @sops "$@"
