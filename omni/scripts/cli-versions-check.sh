#!/usr/bin/env bash
set -euo pipefail

if (( $# < 3 )) || [[ -z "$1" || -z "$2" ]]; then
    echo 'Usage: just cli-versions-check OMNI_CONTEXT TALOS_CONTEXT NODE [NODE ...]' >&2
    exit 2
fi
omni_context=$1
talos_context=$2
shift 2
for node in "$@"; do
    if [[ -z "$node" || "$node" == *[[:space:],]* ]]; then
        echo 'Pass each Talos node as a separate argument.' >&2
        exit 2
    fi
done

: "${KOSMOS_OMNI_VERSION:?Run inside the project devenv shell.}"
: "${KOSMOS_TALOS_VERSION:?Run inside the project devenv shell.}"

check_version() {
    local target=$1 expected=$2 field=$3 actual
    shift 3
    if ! actual=$("$@" | jq -ers 'select(length == 1) | .[0] | '"$field"' |
        select(type == "string" and test("^v?[0-9]+[.][0-9]+[.][0-9]+([-+][0-9A-Za-z.+-]+)?\\z"))'); then
        printf '%s: could not read a single release version (pinned %s)\n' "$target" "$expected" >&2
        return 1
    fi
    if [[ "${actual#v}" != "${expected#v}" ]]; then
        printf '%s: drift: running %s, pinned %s\n' "$target" "$actual" "$expected" >&2
        return 1
    fi
    printf '%s: running %s matches the pin\n' "$target" "$actual"
}

status=0
check_version "Omni ($omni_context)" "$KOSMOS_OMNI_VERSION" '.spec.backendversion' \
    omnictl --context="$omni_context" get SysVersions.system.sidero.dev current -o json || status=1
for node in "$@"; do
    check_version "Talos ($talos_context/$node)" "$KOSMOS_TALOS_VERSION" '.version.tag' \
        talosctl --context="$talos_context" --nodes="$node" version --json || status=1
done
exit "$status"
