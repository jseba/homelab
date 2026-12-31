#!/usr/bin/env bash
# Build the deterministic extra OCI layer for git.apps.jseba.dev/sebalabs/atlantis:
#   - SHA-256-verified runatlantis/atlantis v0.50.0 (/usr/local/bin/atlantis)
# Uses Python stdlib zipfile so unpacking works identically inside Wolfi homelab-ci
# without requiring a separate unzip binary.
set -euo pipefail
umask 077

OUT_TAR="${1:?usage: build-extra-layer.sh <output-tar-path>}"

ATLANTIS_VERSION="v0.50.0"
ATLANTIS_URL="https://github.com/runatlantis/atlantis/releases/download/${ATLANTIS_VERSION}/atlantis_linux_amd64.zip"
ATLANTIS_SHA256="f07328d3be2c9704c566a8a02366427b4da3f57e0ef112daebf6829e6b636fe9"

TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

echo "=== Fetch and verify Atlantis ${ATLANTIS_VERSION} (linux/amd64) ==="
curl -fsSL "${ATLANTIS_URL}" -o "${TMPD}/atlantis.zip"
ACTUAL_SHA="$(sha256_file "${TMPD}/atlantis.zip")"
if [ "${ACTUAL_SHA}" != "${ATLANTIS_SHA256}" ]; then
  echo "error: atlantis sha256 mismatch: got ${ACTUAL_SHA}, want ${ATLANTIS_SHA256}" >&2
  exit 1
fi

mkdir -p "${TMPD}/layer/usr/local/bin"

python3 - "${TMPD}/atlantis.zip" "${TMPD}/layer/usr/local/bin/atlantis" <<'PYEOF'
import sys
import zipfile

src, dst = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(src, "r") as zf:
    with zf.open("atlantis") as inp, open(dst, "wb") as out:
        out.write(inp.read())
PYEOF

chmod -R a+rX "${TMPD}/layer/usr"
chmod 0755 "${TMPD}/layer/usr/local/bin/atlantis"

mkdir -p "$(dirname "${OUT_TAR}")"
if tar --version 2>/dev/null | grep -qi gnu; then
  tar --sort=name --mtime='@0' --owner=0 --group=0 --numeric-owner \
    -cf "${OUT_TAR}" -C "${TMPD}/layer" usr
else
  COPYFILE_DISABLE=1 tar --uid 0 --gid 0 --numeric-owner \
    -cf "${OUT_TAR}" -C "${TMPD}/layer" usr
fi

echo "Built extra layer ${OUT_TAR} (sha256=$(sha256_file "${OUT_TAR}"))"
