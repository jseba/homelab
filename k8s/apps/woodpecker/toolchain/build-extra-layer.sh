#!/usr/bin/env bash
# Build the deterministic extra OCI layer for git.apps.jseba.dev/sebalabs/homelab-ci:
#   - SHA-256-verified static koalaman/shellcheck v0.11.0 (/usr/local/bin/shellcheck)
#   - SHA-256-verified Ansible community.general 10.7.0 (/usr/share/ansible/collections)
# Used by both local debugging (build.sh) and Woodpecker CI pipelines so versions
# and checksums have a single source of truth.
set -euo pipefail
umask 077

OUT_TAR="${1:?usage: build-extra-layer.sh <output-tar-path>}"

SHELLCHECK_VERSION="v0.11.0"
SHELLCHECK_URL="https://github.com/koalaman/shellcheck/releases/download/${SHELLCHECK_VERSION}/shellcheck-${SHELLCHECK_VERSION}.linux.x86_64.tar.xz"
SHELLCHECK_SHA256="8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198"

COMMUNITY_GENERAL_VERSION="10.7.0"
COMMUNITY_GENERAL_URL="https://github.com/ansible-collections/community.general/archive/refs/tags/${COMMUNITY_GENERAL_VERSION}.tar.gz"
COMMUNITY_GENERAL_SHA256="307ad37e0e2d79cd406dafdb7ac970f03cdbadf1753f24e7cf237c88bee364bc"

TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

echo "=== Fetch and verify static shellcheck ${SHELLCHECK_VERSION} ==="
curl -fsSL "${SHELLCHECK_URL}" -o "${TMPD}/shellcheck.tar.xz"
ACTUAL_SHA="$(sha256_file "${TMPD}/shellcheck.tar.xz")"
if [ "${ACTUAL_SHA}" != "${SHELLCHECK_SHA256}" ]; then
  echo "error: shellcheck sha256 mismatch: got ${ACTUAL_SHA}, want ${SHELLCHECK_SHA256}" >&2
  exit 1
fi

mkdir -p "${TMPD}/layer/usr/local/bin" \
  "${TMPD}/layer/usr/share/ansible/collections/ansible_collections/community/general"

# Use Python stdlib tarfile+lzma so .tar.xz unpacks cleanly inside Wolfi homelab-ci
# without requiring a separate xz binary.
python3 - "${TMPD}/shellcheck.tar.xz" "${TMPD}" <<'PYEOF'
import sys
import tarfile

src, dst = sys.argv[1], sys.argv[2]
with tarfile.open(src, "r:xz") as tf:
    tf.extractall(dst, filter="data")
PYEOF
cp "${TMPD}/shellcheck-${SHELLCHECK_VERSION}/shellcheck" "${TMPD}/layer/usr/local/bin/shellcheck"

echo "=== Fetch and verify Ansible community.general ${COMMUNITY_GENERAL_VERSION} ==="
curl -fsSL "${COMMUNITY_GENERAL_URL}" -o "${TMPD}/community-general.tar.gz"
ACTUAL_CG_SHA="$(sha256_file "${TMPD}/community-general.tar.gz")"
if [ "${ACTUAL_CG_SHA}" != "${COMMUNITY_GENERAL_SHA256}" ]; then
  echo "error: community.general sha256 mismatch: got ${ACTUAL_CG_SHA}, want ${COMMUNITY_GENERAL_SHA256}" >&2
  exit 1
fi
tar -xzf "${TMPD}/community-general.tar.gz" --strip-components=1 \
  -C "${TMPD}/layer/usr/share/ansible/collections/ansible_collections/community/general"

chmod -R a+rX "${TMPD}/layer/usr"
chmod 0755 "${TMPD}/layer/usr/local/bin/shellcheck"

mkdir -p "$(dirname "${OUT_TAR}")"
if tar --version 2>/dev/null | grep -qi gnu; then
  tar --sort=name --mtime='@0' --owner=0 --group=0 --numeric-owner \
    -cf "${OUT_TAR}" -C "${TMPD}/layer" usr
else
  COPYFILE_DISABLE=1 tar --uid 0 --gid 0 --numeric-owner \
    -cf "${OUT_TAR}" -C "${TMPD}/layer" usr
fi

echo "Built extra layer ${OUT_TAR} (sha256=$(sha256_file "${OUT_TAR}"))"
