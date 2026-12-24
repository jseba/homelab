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

# Manage AWS foundation and write-only secrets with OpenTofu.
tofu-aws *args:
    @bash tofu/aws/tofu.sh "$@"

# Encrypt or rotate a foundation secret payload into tofu/aws/*.sops.json.
aws-encrypt-secret *args:
    @bash tofu/aws/encrypt-secret.sh "$@"

# Refresh kubernetes_jwks_json in tofu/aws/tfvars.sops.json from the live cluster.
aws-refresh-jwks context="k8s-admin":
    @bash tofu/aws/encrypt-secret.sh refresh-jwks "$@"

# Idempotently create and harden the out-of-band GCS bucket for OpenTofu state.
tofu-bootstrap-state-bucket:
    @bash tofu/bootstrap-state-bucket.sh

# Manage Authentik configuration with OpenTofu.
tofu-authentik *args:
    @bash tofu/authentik/tofu.sh "$@"

# Manage OpenBao mounts, auth roles, and policies with OpenTofu.
tofu-openbao *args:
    @bash tofu/openbao/tofu.sh "$@"

# Validate, preview (default), or apply the Nautobot stack.
nautobot action="preview":
    @bash k8s/apps/nautobot/deploy.sh "$@"

# Manage Google Cloud foundation and write-only secrets with OpenTofu.
tofu-gcp *args:
    @bash tofu/gcp/tofu.sh "$@"

# Encrypt or rotate the Argo CD GitHub App secret payload into tofu/gcp/argocd-repo-github-app.sops.json.
argocd-encrypt-repo-secret app-id installation-id pem-path:
    @bash k8s/bootstrap/argocd/encrypt-repo-secret.sh "$@"

# Encrypt or rotate a foundation secret payload into tofu/gcp/*.sops.json.
gcp-encrypt-secret *args:
    @bash tofu/gcp/encrypt-secret.sh "$@"

# Refresh kubernetes_issuer and kubernetes_jwks_json in tofu/gcp/tfvars.sops.json from the live cluster.
gcp-refresh-jwks context="sebalabs-kosmos-a":
    @bash tofu/gcp/encrypt-secret.sh refresh-jwks "$@"

# Create or edit encrypted files with the same age identity command.
sops *args:
    @sops "$@"
