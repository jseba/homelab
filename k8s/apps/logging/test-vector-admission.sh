#!/bin/sh
set -eu

context=${1:?usage: test-vector-admission.sh KUBE_CONTEXT RENDERED_VECTOR_YAML}
rendered=${2:?provide the Helm-rendered Vector manifests}
preview=$(mktemp)
trap 'rm -f "$preview"' EXIT

# Exercise Pod admission, which a dry-run of the DaemonSet alone cannot do.
yq 'select(.kind == "DaemonSet") |
  {"apiVersion": "v1", "kind": "Pod", "metadata": .spec.template.metadata, "spec": .spec.template.spec} |
  .metadata.name = "vector-admission-preview" |
  .metadata.namespace = "logging-agents" |
  .metadata.ownerReferences = [{"apiVersion": "apps/v1", "kind": "DaemonSet", "name": "vector", "uid": "00000000-0000-0000-0000-000000000001", "controller": true}]' "$rendered" > "$preview"

create_preview() {
  kubectl --context "$context" --request-timeout=25s create --dry-run=server -f -
}

expect_denial() {
  expression=$1
  expected_message=$2
  if output=$(yq "$expression" "$preview" | create_preview 2>&1); then
    printf 'Unexpected admission success: %s\n' "$expected_message" >&2
    exit 1
  fi
  case "$output" in
    *"$expected_message"*) printf 'Denied as expected: %s\n' "$expected_message" ;;
    *) printf '%s\n' "$output" >&2; exit 1 ;;
  esac
}

create_preview < "$preview"
expect_denial 'del(.metadata.ownerReferences)' 'Pods must be created by the Vector DaemonSet controller'
expect_denial '(.spec.containers[0].volumeMounts[] | select(.name == "pod-logs")).readOnly = false' \
  'Mount the entire pod log directory read-only'
expect_denial '.spec.volumes += [{"name": "extra", "hostPath": {"path": "/etc", "type": "Directory"}}]' \
  'Only the kubelet pod log directory and Vector state directory'
expect_denial '.spec.containers[0].securityContext |= (.privileged = true | .allowPrivilegeEscalation = true)' \
  'Vector requires RuntimeDefault seccomp'
expect_denial '.spec.hostNetwork = true' 'Vector may not use host namespaces'
