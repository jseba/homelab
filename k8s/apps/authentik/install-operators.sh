#!/usr/bin/env bash
set -euo pipefail
umask 077

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cnpg_image='ghcr.io/cloudnative-pg/cloudnative-pg:1.30.2@sha256:f96f6be3d81ec93819b443c665c575c609342fca840df90d4d87dae314a5b913'
barman_image='ghcr.io/cloudnative-pg/plugin-barman-cloud:v0.16.0@sha256:6404a416718bd7aad943c67a25a7bb20d0558b43edfeab0bf167f013ca435882'
export cnpg_image barman_image

curl -fsSL --retry 3 --max-time 45 \
  https://github.com/cloudnative-pg/cloudnative-pg/releases/download/v1.30.2/cnpg-1.30.2.yaml \
  -o "$work/cnpg.yaml"
curl -fsSL --retry 3 --max-time 45 \
  https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/v0.16.0/manifest.yaml \
  -o "$work/barman.yaml"
printf '%s  %s\n' ea4cc355b394e10661d30c6b409cefb19029dd973bccb76b1ed8c789985bc68c "$work/cnpg.yaml" \
  | shasum -a 256 -c
printf '%s  %s\n' aee614683892dd4b44ff9f7afaca55254f1c28de17abbaa0552bf2e1228f7155 "$work/barman.yaml" \
  | shasum -a 256 -c

yq 'select(.kind == "Namespace" and .metadata.name == "cnpg-system")' \
  "$work/cnpg.yaml" > "$work/namespace.yaml"
yq '
  select(.kind != "Namespace") |
  (select(.kind == "Deployment" and .metadata.name == "cnpg-controller-manager").spec.template.spec.containers[] |
    select(.image | test("^ghcr.io/cloudnative-pg/cloudnative-pg:")).image) = strenv(cnpg_image)
' "$work/cnpg.yaml" > "$work/cnpg-pinned.yaml"
yq '
  (select(.kind == "Deployment" and .metadata.name == "barman-cloud").spec.template.spec.containers[] |
    select(.image | test("^ghcr.io/cloudnative-pg/plugin-barman-cloud:")).image) = strenv(barman_image)
' "$work/barman.yaml" > "$work/barman-pinned.yaml"

yq -r 'select(.kind == "Deployment").spec.template.spec.containers[].image' "$work/cnpg-pinned.yaml" \
  | grep -Fx "$cnpg_image"
yq -r 'select(.kind == "Deployment").spec.template.spec.containers[].image' "$work/barman-pinned.yaml" \
  | grep -Fx "$barman_image"

k() { kubectl --context sebalabs-kosmos-a "$@"; }
apply() { k apply --server-side --field-manager=kosmos-authentik "$@"; }

apply --dry-run=server -f "$work/namespace.yaml"
apply -f "$work/namespace.yaml"
apply --dry-run=server -f "$work/cnpg-pinned.yaml"
apply -f "$work/cnpg-pinned.yaml"
k wait --for=condition=Established --timeout=120s \
  crd/clusters.postgresql.cnpg.io crd/backups.postgresql.cnpg.io crd/scheduledbackups.postgresql.cnpg.io
k -n cnpg-system rollout status deployment/cnpg-controller-manager --timeout=180s

apply --dry-run=server -f "$work/barman-pinned.yaml"
apply -f "$work/barman-pinned.yaml"
k wait --for=condition=Established crd/objectstores.barmancloud.cnpg.io --timeout=120s
k -n cnpg-system wait --for=condition=Ready --timeout=120s \
  certificate/barman-cloud-client certificate/barman-cloud-server
k -n cnpg-system rollout status deployment/barman-cloud --timeout=180s
