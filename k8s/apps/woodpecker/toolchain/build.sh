#!/usr/bin/env bash
# Reproducible, rootless build and publish script for git.apps.jseba.dev/sebalabs/homelab-ci.
# Uses Chainguard apko (Wolfi OS) + crane append for the SHA-256-verified static
# koalaman/shellcheck binary. Works identically on developer workstations (via
# apko or docker-wrapped apko) and inside PSA restricted Woodpecker CI pods.
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APKO_IMAGE="cgr.dev/chainguard/apko@sha256:04091d503307c4218fe57975bf97db540494e9370a554d3df4695423cf1174e9"
SHELLCHECK_VERSION="v0.11.0"
SHELLCHECK_URL="https://github.com/koalaman/shellcheck/releases/download/${SHELLCHECK_VERSION}/shellcheck-${SHELLCHECK_VERSION}.linux.x86_64.tar.xz"
SHELLCHECK_SHA256="8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198"
COMMUNITY_GENERAL_VERSION="10.7.0"
COMMUNITY_GENERAL_URL="https://github.com/ansible-collections/community.general/archive/refs/tags/${COMMUNITY_GENERAL_VERSION}.tar.gz"
COMMUNITY_GENERAL_SHA256="307ad37e0e2d79cd406dafdb7ac970f03cdbadf1753f24e7cf237c88bee364bc"

IMAGE_REF="${1:-git.apps.jseba.dev/sebalabs/homelab-ci:v2}"
BASE_REF="${IMAGE_REF}-wolfi-base"
SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1766707200}"
export SOURCE_DATE_EPOCH

TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

echo "=== 1. Build base Wolfi OCI tarball via apko ==="
if command -v apko >/dev/null 2>&1; then
  apko build --sbom=false "${SCRIPT_DIR}/apko.yaml" "${BASE_REF}" "${TMPD}/base.tar"
elif command -v docker >/dev/null 2>&1; then
  docker run --rm \
    -e "SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH}" \
    -v "${SCRIPT_DIR}:/work:ro" \
    -v "${TMPD}:/out" \
    "${APKO_IMAGE}" \
    build --sbom=false /work/apko.yaml "${BASE_REF}" /out/base.tar
else
  echo "error: neither apko nor docker is installed" >&2
  exit 1
fi

echo "=== 2. Fetch and verify static shellcheck ${SHELLCHECK_VERSION} ==="
curl -fsSL "${SHELLCHECK_URL}" -o "${TMPD}/shellcheck.tar.xz"
if command -v sha256sum >/dev/null 2>&1; then
  ACTUAL_SHA="$(sha256sum "${TMPD}/shellcheck.tar.xz" | awk '{print $1}')"
else
  ACTUAL_SHA="$(shasum -a 256 "${TMPD}/shellcheck.tar.xz" | awk '{print $1}')"
fi
if [ "${ACTUAL_SHA}" != "${SHELLCHECK_SHA256}" ]; then
  echo "error: shellcheck sha256 mismatch: got ${ACTUAL_SHA}, want ${SHELLCHECK_SHA256}" >&2
  exit 1
fi

mkdir -p "${TMPD}/layer/usr/local/bin" \
  "${TMPD}/layer/usr/share/ansible/collections/ansible_collections/community/general"
tar -xJf "${TMPD}/shellcheck.tar.xz" -C "${TMPD}"
cp "${TMPD}/shellcheck-${SHELLCHECK_VERSION}/shellcheck" "${TMPD}/layer/usr/local/bin/shellcheck"

echo "=== 2b. Fetch and verify Ansible community.general ${COMMUNITY_GENERAL_VERSION} collection ==="
curl -fsSL "${COMMUNITY_GENERAL_URL}" -o "${TMPD}/community-general.tar.gz"
if command -v sha256sum >/dev/null 2>&1; then
  ACTUAL_CG_SHA="$(sha256sum "${TMPD}/community-general.tar.gz" | awk '{print $1}')"
else
  ACTUAL_CG_SHA="$(shasum -a 256 "${TMPD}/community-general.tar.gz" | awk '{print $1}')"
fi
if [ "${ACTUAL_CG_SHA}" != "${COMMUNITY_GENERAL_SHA256}" ]; then
  echo "error: community.general sha256 mismatch: got ${ACTUAL_CG_SHA}, want ${COMMUNITY_GENERAL_SHA256}" >&2
  exit 1
fi
tar -xzf "${TMPD}/community-general.tar.gz" --strip-components=1 \
  -C "${TMPD}/layer/usr/share/ansible/collections/ansible_collections/community/general"

chmod -R a+rX "${TMPD}/layer/usr"
chmod 0755 "${TMPD}/layer/usr/local/bin/shellcheck"

if tar --version 2>/dev/null | grep -qi gnu; then
  tar --sort=name --mtime='@0' --owner=0 --group=0 --numeric-owner \
    -cf "${TMPD}/extra-layer.tar" -C "${TMPD}/layer" usr
else
  COPYFILE_DISABLE=1 tar --uid 0 --gid 0 --numeric-owner \
    -cf "${TMPD}/extra-layer.tar" -C "${TMPD}/layer" usr
fi

echo "=== 3. Push base tarball and append shellcheck + Ansible collection layer via crane ==="
crane push "${TMPD}/base.tar" "${BASE_REF}"
FINAL_REF="$(crane append \
  --base "${BASE_REF}" \
  --new_layer "${TMPD}/extra-layer.tar" \
  --new_tag "${IMAGE_REF}")"

echo "Published immutable image: ${FINAL_REF}"
