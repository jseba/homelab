{ pkgs, ... }:

{
  packages = with pkgs; [
    # Kubernetes administration and Kanidm-backed OIDC login.
    kubectl
    kubernetes-helm
    kubelogin-oidc # int128/kubelogin, exposed as kubectl oidc-login.
    kubeseal

    # Infrastructure tools.
    ansible
    just
    opentofu
    talosctl
    omnictl

    # Development tools.
    bun
    python3
    shellcheck

    # Secret management; credentials are supplied separately at runtime.
    sops
    age
    age-plugin-yubikey
    passage

    # Runbook utilities.
    jq
    yq-go # Mike Farah's yq, not the jq-based Python implementation.
    curl
    openssl
    bind.dnsutils

    # Build the documentation with make -C docs.
    gnumake
    pandoc
  ];

  # Local smoke checks only: no cluster access or credentials required.
  tasks."kosmos:tools:check" = {
    description = "Check the local administration and documentation tools";
    before = [ "devenv:enterTest" ];
    exec = ''
      set -euo pipefail
      kubectl version --client
      helm version --short
      kubectl oidc-login --version
      kubeseal --version
      tofu version
      sops --disable-version-check --version
      age --version
      jq --version
      yq --version
      curl --version
      openssl version
      dig -v
      make --version
      pandoc --version
      python3 -m unittest discover -s tests
    '';
  };
}
