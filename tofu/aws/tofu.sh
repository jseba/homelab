#!/usr/bin/env bash
set +x
set -euo pipefail

module_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$module_directory/../.." && pwd -P)

# shellcheck source=../lib/tofu-common.sh
source "$repo_root/tofu/lib/tofu-common.sh"
tofu_common_init

tofu_require_cmds tofu

# Tier-1 tofu/aws requires zero SOPS keys and zero Kubernetes API access.
# Preserve IRSA credentials when running in-cluster (e.g., Atlantis).
if [[ -z "${AWS_WEB_IDENTITY_TOKEN_FILE:-}" ]]; then
  export AWS_PROFILE="${AWS_PROFILE:-sebalabs-admin}"
fi

tofu_exec "$module_directory" "$@"
