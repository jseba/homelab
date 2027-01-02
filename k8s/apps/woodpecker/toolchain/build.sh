#!/usr/bin/env bash
# Local/break-glass build helper for git.apps.jseba.dev/sebalabs/homelab-ci.
# Steady-state builds and publishes run exclusively in Woodpecker CI on protected
# `main` via .woodpecker/publish-toolchain-oci.yaml (woodpecker-registry-publish).
# Do not manually push to git.apps.jseba.dev except during cold bootstrap or recovery.
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
APKO_IMAGE="cgr.dev/chainguard/apko@sha256:04091d503307c4218fe57975bf97db540494e9370a554d3df4695423cf1174e9"

IMAGE_REF="${1:-git.apps.jseba.dev/sebalabs/homelab-ci:local}"
PUSH_IMAGE="${PUSH_IMAGE:-false}"
SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1766707200}"
export SOURCE_DATE_EPOCH

TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

echo "=== 1. Build base Wolfi OCI tarball via apko ==="
if command -v apko >/dev/null 2>&1; then
  apko build --sbom=false "${SCRIPT_DIR}/apko.yaml" "${IMAGE_REF}" "${TMPD}/base.tar"
elif command -v docker >/dev/null 2>&1; then
  docker run --rm \
    -e "SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH}" \
    -v "${SCRIPT_DIR}:/work:ro" \
    -v "${TMPD}:/out" \
    "${APKO_IMAGE}" \
    build --sbom=false /work/apko.yaml "${IMAGE_REF}" /out/base.tar
else
  echo "error: neither apko nor docker is installed" >&2
  exit 1
fi

echo "=== 2. Build deterministic extra layer (shellcheck + community.general) ==="
bash "${SCRIPT_DIR}/build-extra-layer.sh" "${TMPD}/extra-layer.tar"

echo "=== 3. Assemble multi-layer OCI tarball offline ==="
python3 "${REPO_ROOT}/scripts/append-oci-layer.py" \
  "${TMPD}/base.tar" \
  "${TMPD}/extra-layer.tar" \
  "${TMPD}/image.tar" \
  "${IMAGE_REF}"

if command -v crane >/dev/null 2>&1; then
  crane validate --tarball "${TMPD}/image.tar"
elif [ "${PUSH_IMAGE}" = "true" ]; then
  echo "error: crane is required when PUSH_IMAGE=true" >&2
  exit 1
fi

if [ "${PUSH_IMAGE}" != "true" ]; then
  echo "Local dry-run complete (PUSH_IMAGE!=true). Steady-state publishes run from main in Woodpecker CI."
  ls -lh "${TMPD}/base.tar" "${TMPD}/extra-layer.tar" "${TMPD}/image.tar"
  exit 0
fi

echo "=== 4. Break-glass push via crane (PUSH_IMAGE=true) ==="
FINAL_REF="$(crane push "${TMPD}/image.tar" "${IMAGE_REF}")"

echo "Published immutable image: ${FINAL_REF}"
