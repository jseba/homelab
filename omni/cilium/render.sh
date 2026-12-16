#!/usr/bin/env bash
set -euo pipefail

# Render deterministic, non-secret Cilium and Gateway API bootstrap manifests
# directly into omni/patches/cilium/ from pinned upstream artifacts.

cilium_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
omni_dir=$(cd -- "$cilium_dir/.." && pwd -P)
out_dir="$omni_dir/patches/cilium"

# shellcheck source=/dev/null
. "$cilium_dir/chart.lock"

chart_path=""
gateway_api_path=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --chart) chart_path=${2:?}; shift 2 ;;
    --gateway-api) gateway_api_path=${2:?}; shift 2 ;;
    *)
      echo "usage: $0 [--chart PATH] [--gateway-api PATH]" >&2
      exit 2
      ;;
  esac
done

work=$(mktemp -d "${TMPDIR:-/tmp}/kosmos-cilium-render.XXXXXXXX")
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
  -f "$cilium_dir/values.yaml" > "$work/rendered.yaml"

# Fail closed if any Secret or private key material ever enters the git-tracked render.
if yq eval-all -e 'select(.kind == "Secret")' "$work/rendered.yaml" >/dev/null 2>&1; then
  echo "ERROR: rendered Cilium manifest contains a Secret; refusing to write in-tree." >&2
  exit 1
fi
if grep -q "PRIVATE KEY" "$work/rendered.yaml"; then
  echo "ERROR: rendered Cilium manifest contains private key material; refusing to write in-tree." >&2
  exit 1
fi

# Split upstream Gateway API CRDs into two Omni KubernetesManifestGroups so each
# stays well below etcd's 1.5 MiB request ceiling while preserving verbatim CRDs.
python3 - "$gateway_api_path" "$work/gateway-api-crds-core.yaml" "$work/gateway-api-crds-extra.yaml" <<'PY'
import sys

src, core_out, extra_out = sys.argv[1:4]
text = open(src, encoding="utf-8").read()
raw_docs = text.split("\n---\n")

core_names = {
    "gatewayclasses.gateway.networking.k8s.io",
    "gateways.gateway.networking.k8s.io",
    "httproutes.gateway.networking.k8s.io",
    "referencegrants.gateway.networking.k8s.io",
    "safe-upgrades.gateway.networking.k8s.io",
    '"safe-upgrades.gateway.networking.k8s.io"',
}

header = ""
core_docs = []
extra_docs = []
for doc in raw_docs:
    stripped = doc.strip()
    if not stripped:
        continue
    if "apiVersion:" not in stripped:
        header = stripped
        continue
    name = None
    for line in stripped.splitlines():
        if line.startswith("  name: "):
            name = line.split("  name: ", 1)[1].strip()
            break
    if name in core_names:
        core_docs.append(stripped)
    else:
        extra_docs.append(stripped)

assert len(core_docs) == 6, f"expected 6 core Gateway API docs, got {len(core_docs)}"
assert len(extra_docs) == 6, f"expected 6 extra Gateway API docs, got {len(extra_docs)}"

prefix = (header + "\n---\n") if header else ""
with open(core_out, "w", encoding="utf-8") as f:
    f.write(prefix + "\n---\n".join(core_docs) + "\n")
with open(extra_out, "w", encoding="utf-8") as f:
    f.write(prefix + "\n---\n".join(extra_docs) + "\n")
PY

cp "$work/rendered.yaml" "$out_dir/rendered.yaml"
cp "$work/gateway-api-crds-core.yaml" "$out_dir/gateway-api-crds-core.yaml"
cp "$work/gateway-api-crds-extra.yaml" "$out_dir/gateway-api-crds-extra.yaml"
echo "Rendered Cilium ${version} and Gateway API ${gateway_api_version} into $out_dir"
