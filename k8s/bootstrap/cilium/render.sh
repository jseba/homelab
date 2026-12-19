#!/usr/bin/env bash
set -euo pipefail

# Render deterministic, non-secret Cilium and Gateway API bootstrap manifests
# from pinned upstream artifacts into a caller-provided output directory.

cilium_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

# shellcheck source=/dev/null
. "$cilium_dir/chart.lock"

chart_path=""
gateway_api_path=""
out_dir=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --chart) chart_path=${2:?}; shift 2 ;;
    --gateway-api) gateway_api_path=${2:?}; shift 2 ;;
    --output-dir) out_dir=${2:?}; shift 2 ;;
    *)
      echo "usage: $0 --output-dir DIR [--chart PATH] [--gateway-api PATH]" >&2
      exit 2
      ;;
  esac
done

if [[ -z "$out_dir" ]]; then
  echo "usage: $0 --output-dir DIR [--chart PATH] [--gateway-api PATH]" >&2
  exit 2
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/k8s-cilium-render.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

if [[ -z "$chart_path" ]]; then
  helm pull --repo https://helm.cilium.io cilium --version "$version" --destination "$work"
  chart_path="$work/cilium-${version}.tgz"
fi
printf '%s  %s\n' "$sha256" "$chart_path" | shasum -a 256 -c - >/dev/null

if [[ -z "$gateway_api_path" ]]; then
  gateway_api_path="$work/gateway-api-standard-install.yaml"
  curl --fail --silent --show-error --location \
    "https://github.com/kubernetes-sigs/gateway-api/releases/download/${gateway_api_version}/standard-install.yaml" \
    --output "$gateway_api_path"
fi
printf '%s  %s\n' "$gateway_api_sha256" "$gateway_api_path" | shasum -a 256 -c - >/dev/null

helm lint "$chart_path" -f "$cilium_dir/values.yaml" >/dev/null

helm template cilium "$chart_path" \
  --namespace kube-system \
  --kube-version "$kube_version" \
  --api-versions gateway.networking.k8s.io/v1/GatewayClass \
  -f "$cilium_dir/values.yaml" > "$work/cilium.yaml"

# Fail closed if any Secret or private key material ever enters the render.
if yq eval-all -e 'select(.kind == "Secret")' "$work/cilium.yaml" >/dev/null 2>&1; then
  echo "ERROR: rendered Cilium manifest contains a Secret; refusing to write output." >&2
  exit 1
fi
if grep -q "PRIVATE KEY" "$work/cilium.yaml"; then
  echo "ERROR: rendered Cilium manifest contains private key material; refusing to write output." >&2
  exit 1
fi

mkdir -p "$out_dir"
cp "$work/cilium.yaml" "$out_dir/cilium.yaml"
cp "$gateway_api_path" "$out_dir/gateway-api-standard-install.yaml"
echo "Rendered Cilium ${version} and Gateway API ${gateway_api_version} into $out_dir"
