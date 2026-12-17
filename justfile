set positional-arguments

# SOPS loads Secure Enclave identities from its standard age keys file on macOS.
# Keep the YubiKey identity available as a fallback on every platform.
export SOPS_AGE_KEY_CMD := "age-plugin-yubikey --identity"

export OMNICONTEXT := "sebalabs"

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

# Validate, preview (default), apply, or verify the Omni cluster configuration.
omni-cluster context=OMNICONTEXT action="preview":
    @bash omni/scripts/cluster.sh "$@"

# Compare the pinned clients to the running Omni instance and selected Talos nodes.
cli-versions-check omni-context talos-context +nodes:
    @bash omni/scripts/cli-versions-check.sh "$@"

# Idempotently create and harden the out-of-band GCS bucket for OpenTofu state.
tofu-bootstrap-state-bucket:
    @bash tofu/bootstrap-state-bucket.sh

# Manage Authentik configuration with OpenTofu.
tofu-authentik *args:
    @bash tofu/authentik/tofu.sh "$@"

# Manage OpenBao mounts, auth roles, and policies with OpenTofu.
tofu-openbao *args:
    @bash tofu/openbao/tofu.sh "$@"

# Validate, preview (default), or apply the Nautobot stack on kosmos-a.
nautobot action="preview":
    @bash omni/nautobot/deploy.sh "$@"

# Manage Google Cloud foundation and write-only secrets with OpenTofu.
tofu-gcp *args:
    @bash tofu/gcp/tofu.sh "$@"

# Encrypt or rotate the Argo CD GitHub App secret payload into tofu/gcp/argocd-repo-github-app.sops.json.
argocd-encrypt-repo-secret app-id installation-id pem-path:
    @bash omni/argocd/encrypt-repo-secret.sh "$@"

# Encrypt or rotate a foundation secret payload into tofu/gcp/*.sops.json.
gcp-encrypt-secret *args:
    @bash tofu/gcp/encrypt-secret.sh "$@"

# Refresh kubernetes_issuer and kubernetes_jwks_json in tofu/gcp/tfvars.sops.json from the live cluster.
gcp-refresh-jwks context="sebalabs-kosmos-a":
    @bash tofu/gcp/encrypt-secret.sh refresh-jwks "$@"

# Create or edit encrypted files with the same age identity command.
sops *args:
    @sops "$@"
