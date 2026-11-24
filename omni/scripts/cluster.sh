#!/usr/bin/env bash
set +x
set -euo pipefail
context=${1:-}
action=${2:-preview}
if [[ -z "$context" ]]; then
    echo "Specify an Omni context." >&2
    exit 1
fi
case "$action" in
    validate|preview|verify) ;;
    apply)
        if [[ ! -t 0 || ! -t 1 ]]; then
            echo "Apply requires an interactive terminal." >&2
            exit 1
        fi
        ;;
    *) echo "Expected validate, preview, apply, or verify." >&2; exit 1 ;;
esac

umask 077
omni_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
work=$(mktemp -d "${TMPDIR:-/tmp}/kosmos-omni.XXXXXXXX")
trap 'rm -r -- "$work"' EXIT
cli=(omnictl --context "$context")

stage_template() {
    local stage=$1
    mkdir -p "$stage/omni"
    cp -R "$omni_dir/patches" "$stage/omni/patches"
    sops decrypt "$omni_dir/cluster.sops.yaml" > "$stage/cluster.yaml"
    "${cli[@]}" cluster template validate -f "$stage/cluster.yaml"
}

template_diff() {
    # Omni stamps new preview resources on each run. Normalize only added
    # resource metadata timestamps; keep live metadata and all spec lines.
    NO_COLOR=1 "${cli[@]}" cluster template diff -f "$1/cluster.yaml" |
        awk '
            /^--- / { creating = ($0 == "--- /dev/null"); metadata = 0 }
            /^\+[^ ]/ { metadata = ($0 == "+metadata:") }
            creating && metadata && /^\+  (created|updated): / {
                sub(/: .*/, ": <assigned by Omni>")
            }
            { print }
        '
}

preview() {
    local stage=$1
    local cluster
    cluster=$(yq -er 'select(.kind == "Cluster") | .name' "$stage/cluster.yaml")
    python3 "$omni_dir/scripts/machine-classes.py" preview --context "$context" --cluster "$cluster" \
        --apply-file "$stage/changes.yaml" --review-file "$stage/classes.diff" >/dev/null
    echo "Comparing the cluster template with live Omni configuration..." >&2
    template_diff "$stage" > "$stage/cluster.diff"
}

verify() {
    local stage=$1
    local cluster
    cluster=$(yq -er 'select(.kind == "Cluster") | .name' "$stage/cluster.yaml")
    python3 "$omni_dir/scripts/machine-classes.py" verify --context "$context" --cluster "$cluster"
    echo "Verifying cluster template configuration..." >&2
    template_diff "$stage" > "$stage/verify.diff"
    if [[ -s "$stage/verify.diff" ]]; then
        cat "$stage/verify.diff"
        echo "Cluster configuration differs from the template." >&2
        return 1
    fi
    echo "Cluster configuration matches the template."
    "${cli[@]}" cluster template status --wait=0s -f "$stage/cluster.yaml"
}

reviewed=$work/reviewed
echo "Decrypting and validating the cluster template..." >&2
stage_template "$reviewed"
case "$action" in
    validate) echo "Cluster template is valid."; exit ;;
    verify) verify "$reviewed"; exit ;;
esac

preview "$reviewed"
cat "$reviewed/classes.diff"
if [[ -s "$reviewed/cluster.diff" ]]; then
    printf '\nCluster template changes:\n'
    cat "$reviewed/cluster.diff"
else
    printf '\nCluster template unchanged.\n'
fi
if [[ "$action" == preview ]]; then
    exit
fi
if [[ ! -s "$reviewed/changes.yaml" && ! -s "$reviewed/cluster.diff" ]]; then
    echo "No changes to apply."
    verify "$reviewed"
    exit
fi

printf '\nTemplate sync may remove resources shown as deleted. Type apply to write these changes to Omni context %s: ' "$context"
if ! IFS= read -r answer || [[ "$answer" != apply ]]; then
    echo "Not applied."
    exit 1
fi

echo "Rechecking the approved inputs and live configuration..." >&2
current=$work/current
stage_template "$current"
preview "$current"
if ! drift=$(cd "$work" && diff -qr reviewed current); then
    printf '%s\n' "$drift" >&2
    for review in classes.diff cluster.diff; do
        diff -u -L "reviewed $review" -L "current $review" \
            "$reviewed/$review" "$current/$review" >&2 || :
    done
    echo "Plan or live state changed. Review a fresh preview; nothing applied." >&2
    exit 1
fi
if [[ -s "$reviewed/changes.yaml" ]]; then
    echo "Applying changed machine labels and classes..." >&2
    "${cli[@]}" apply -f "$reviewed/changes.yaml"
fi
if [[ -s "$reviewed/cluster.diff" ]]; then
    echo "Synchronizing the reviewed cluster template..." >&2
    "${cli[@]}" cluster template sync -f "$reviewed/cluster.yaml"
fi
verify "$reviewed"
