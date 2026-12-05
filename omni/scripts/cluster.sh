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
    local stage=$1 project template_version cilium_version cilium
    project=$(jq -er '.project_id | select(type == "string" and length > 0)' "$omni_dir/bootstrap-secrets.json")
    template_version=$(jq -er '.cluster_template_version | select(type == "string" and test("^[1-9][0-9]*$"))' "$omni_dir/bootstrap-secrets.json")
    cilium_version=$(jq -er '.cilium_render_version | select(type == "string" and test("^[1-9][0-9]*$"))' "$omni_dir/bootstrap-secrets.json")
    mkdir -p "$stage/omni"
    cp -R "$omni_dir/patches" "$stage/omni/patches"
    cilium="$stage/omni/patches/cilium"
    if [[ -e "$cilium/rendered.yaml" || -L "$cilium/rendered.yaml" ]]; then
        echo "Local Cilium render collides with the pinned render; refusing to choose." >&2
        return 1
    fi
    gcloud secrets versions access "$template_version" --project="$project" --secret=kosmos-a-omni-template --out-file="$stage/template.gz" >/dev/null
    gzip -dc "$stage/template.gz" > "$stage/cluster.yaml"
    [[ -s "$stage/cluster.yaml" ]] || { echo "Empty cluster template." >&2; return 1; }
    gcloud secrets versions access "$cilium_version" --project="$project" --secret=kosmos-a-cilium-render --out-file="$stage/cilium.gz" >/dev/null
    gzip -dc "$stage/cilium.gz" > "$cilium/rendered.yaml"
    [[ -s "$cilium/rendered.yaml" ]] || { echo "Empty Cilium render." >&2; return 1; }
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
    template_diff "$stage" > "$stage/cluster.diff"
}

verify() {
    local stage=$1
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

check_class_migration() {
    local cluster
    cluster=$(yq -er 'select(.kind == "Cluster") | .name' "$1/cluster.yaml")
    echo "Checking live machine set allocation..." >&2
    "${cli[@]}" get machinesets --selector "omni.sidero.dev/cluster=$cluster" -o json > "$work/machine-sets.json"
    "${cli[@]}" get machinesetnodes --selector "omni.sidero.dev/cluster=$cluster" -o json > "$work/machine-set-nodes.json"
    blocked_sets=$(jq -nr --slurpfile sets "$work/machine-sets.json" \
        --slurpfile nodes "$work/machine-set-nodes.json" '
        def resources: [ .[] | if type == "array" then .[] else . end ];
        ($sets | resources) as $sets |
        ($nodes | resources) as $nodes |
        if (all($sets[]; type == "object" and
            (.metadata.id | type == "string" and length > 0) and
            (.spec | type == "object")) | not) then
            error("invalid MachineSet response")
        elif (all($nodes[]; type == "object" and
            (.metadata.labels["omni.sidero.dev/machine-set"] |
                type == "string" and length > 0)) | not) then
            error("invalid MachineSetNode response")
        else
            $sets[] |
            select(.spec.machineallocation != null or .spec.machineclass != null) |
            .metadata.id as $id |
            select(any($nodes[]; .metadata.labels["omni.sidero.dev/machine-set"] == $id)) |
            $id
        end
    ')
    if [[ -n "$blocked_sets" ]]; then
        printf '\nMigration required: populated class-based machine sets cannot be switched to manual allocation by template sync:\n%s\n' "$blocked_sets" >&2
        echo "No migration or sync was performed." >&2
    fi
}

reviewed=$work/reviewed
echo "Staging and validating the cluster template..." >&2
stage_template "$reviewed"
case "$action" in
    validate) echo "Cluster template is valid."; exit ;;
    verify) verify "$reviewed"; exit ;;
esac

preview "$reviewed"
if [[ -s "$reviewed/cluster.diff" ]]; then
    printf '\nCluster template changes:\n'
    cat "$reviewed/cluster.diff"
else
    printf '\nCluster template unchanged.\n'
fi
check_class_migration "$reviewed"
if [[ "$action" == preview ]]; then
    exit
fi
if [[ -n "$blocked_sets" ]]; then
    exit 1
fi
if [[ ! -s "$reviewed/cluster.diff" ]]; then
    echo "No changes to apply."
    verify "$reviewed"
    exit
fi

printf '\nTemplate sync may remove resources shown as deleted. Type apply to write these changes to Omni context %s: ' "$context"
if ! IFS= read -r answer || [[ "$answer" != apply ]]; then
    echo "Not applied."
    exit 1
fi

if [[ -s "$reviewed/cluster.diff" ]]; then
    echo "Synchronizing the reviewed cluster template..." >&2
    "${cli[@]}" cluster template sync -f "$reviewed/cluster.yaml"
fi
verify "$reviewed"
