{ pkgs, ... }:

let
  omniVersion = "v1.13.3";
  talosVersion = "v1.14.5";
  system = pkgs.stdenv.hostPlatform.system;
  platforms = {
    x86_64-darwin = "darwin-amd64";
    aarch64-darwin = "darwin-arm64";
    x86_64-linux = "linux-amd64";
    aarch64-linux = "linux-arm64";
  };
  releaseBinary = { pname, repo, version, hashes, license }:
    let
      platform = platforms.${system} or (throw "Unsupported platform for ${pname}: ${system}");
    in
    pkgs.stdenvNoCC.mkDerivation {
      inherit pname;
      version = pkgs.lib.removePrefix "v" version;
      src = pkgs.fetchurl {
        url = "https://github.com/siderolabs/${repo}/releases/download/${version}/${pname}-${platform}";
        sha256 = hashes.${system};
      };
      dontUnpack = true;
      dontStrip = true; # Keep the upstream executable and its signature intact.
      nativeBuildInputs = [ pkgs.installShellFiles ];
      installPhase = ''
        runHook preInstall
        install -Dm755 "$src" "$out/bin/${pname}"
        ${pkgs.lib.optionalString (pkgs.stdenv.buildPlatform.canExecute pkgs.stdenv.hostPlatform) ''
          installShellCompletion --cmd ${pname} \
            --bash <("$out/bin/${pname}" completion bash) \
            --fish <("$out/bin/${pname}" completion fish) \
            --zsh <("$out/bin/${pname}" completion zsh)
        ''}
        runHook postInstall
      '';
      meta = {
        inherit license;
        mainProgram = pname;
        platforms = builtins.attrNames platforms;
      };
    };
  omnictl = releaseBinary {
    pname = "omnictl";
    repo = "omni";
    version = omniVersion;
    license = pkgs.lib.licenses.bsl11;
    hashes = {
      x86_64-darwin = "76fcaa3ae24e3a1978d5462895a45d25794b51408252d69726e490e3e6534336";
      aarch64-darwin = "12046420b5e9cf7ed54b76f6f940116b0d52e00fe9986552a6a017b5affafec6";
      x86_64-linux = "d37010a1ce14bce0f7c9e7d14cbc19023dc3db03050e480730cb2b17c51c029e";
      aarch64-linux = "457ddf346fef8a403a0a606b21d7c1a5e1fef04d241d59e5ce08ef4fabd7edd9";
    };
  };
  talosctl = releaseBinary {
    pname = "talosctl";
    repo = "talos";
    version = talosVersion;
    license = pkgs.lib.licenses.mpl20;
    hashes = {
      x86_64-darwin = "cf994f2f9b3b24941f331124bade278eb6bd84e9f2c2b1bb0cfb5f7cb49db13c";
      aarch64-darwin = "c865077bdfc99c38d70b377708682eec1a8febab987f0623206e7139d9013096";
      x86_64-linux = "ff432b68986709e6b69c563a08a2ced4232d5196b0dccd6d2e783e9d714d7d7d";
      aarch64-linux = "dfd3aa33c3159810e216fc39afb685d4d120c8f2728e017d8c7f7635d3139382";
    };
  };
in {
  env.KOSMOS_OMNI_VERSION = omniVersion;
  env.KOSMOS_TALOS_VERSION = talosVersion;

  packages = with pkgs; [
    # Kubernetes administration and Omni OIDC login.
    kubectl
    kubernetes-helm
    kubelogin-oidc # int128/kubelogin, exposed as kubectl oidc-login.
    kubeseal

    # Infrastructure tools.
    ansible
    awscli2
    just
    opentofu
    # Official upstream releases rather than the nixpkgs versions.
    (talosctl)
    (omnictl)

    # Development tools.
    bun
    python3
    shellcheck
    woodpecker-cli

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

  tasks."kosmos:cli-versions:check" = {
    description = "Check the pinned Omni and Talos client versions";
    exec = ''
      set -euo pipefail
      omni_output="$(omnictl --version)"
      talos_output="$(talosctl version --client --short)"
      printf '%s\n' "$omni_output" | grep -E '(^|[^[:alnum:].-])${pkgs.lib.replaceStrings [ "." ] [ "[.]" ] omniVersion}($|[^[:alnum:].-])'
      printf '%s\n' "$talos_output" | grep -E '(^|[^[:alnum:].-])${pkgs.lib.replaceStrings [ "." ] [ "[.]" ] talosVersion}($|[^[:alnum:].-])'
    '';
  };

  # Local smoke checks only: no cluster access or credentials required.
  tasks."kosmos:tools:check" = {
    description = "Check the local administration and documentation tools";
    before = [ "devenv:enterTest" ];
    after = [ "kosmos:cli-versions:check" ];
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
      woodpecker-cli --version
      python3 -m unittest discover -s tests
    '';
  };
}
