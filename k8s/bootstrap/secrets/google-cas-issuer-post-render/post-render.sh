#!/usr/bin/env bash
# Helm post-renderer for google-cas-issuer chart v0.15.0 only.
set -euo pipefail

WIF_AUDIENCE=${WIF_AUDIENCE:-//iam.googleapis.com/projects/194267936710/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes}
if [[ "$WIF_AUDIENCE" != '//iam.googleapis.com/projects/194267936710/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes' ]]; then
  echo 'Unexpected WIF_AUDIENCE' >&2
  exit 1
fi
export WIF_AUDIENCE

input=$(mktemp "${TMPDIR:-/tmp}/cas-issuer-render.XXXXXXXX")
trap 'rm -f "$input"' EXIT
cat > "$input"

# Fail closed if the pinned chart's identity or pod shape changes.
count=$(yq eval-all '[select(.apiVersion == "apps/v1" and .kind == "Deployment" and .metadata.name == "google-cas-issuer" and .metadata.namespace == "cert-manager")] | length' "$input")
if [[ "$count" != 1 ]]; then
  echo 'Expected exactly one cert-manager/google-cas-issuer Deployment' >&2
  exit 1
fi
shape=$(yq eval-all 'select(.apiVersion == "apps/v1" and .kind == "Deployment" and .metadata.name == "google-cas-issuer" and .metadata.namespace == "cert-manager") | [.spec.template.spec.serviceAccountName, (.spec.template.spec.containers | length), .spec.template.spec.containers[0].name, ((.spec.template.spec.volumes // []) | length), ((.spec.template.spec.containers[0].volumeMounts // []) | length), ((.spec.template.spec.containers[0].env // []) | length)] | join(",")' "$input")
if [[ "$shape" != 'google-cas-issuer,1,google-cas-issuer,0,0,0' ]]; then
  echo 'Unexpected issuer pod shape; review the post-renderer against the chart' >&2
  exit 1
fi

yq eval '(
  select(.apiVersion == "apps/v1" and .kind == "Deployment" and .metadata.name == "google-cas-issuer" and .metadata.namespace == "cert-manager") |
  .spec.template.spec.volumes
) = [{"name": "google-cas-issuer-wif", "configMap": {"name": "google-cas-issuer-wif"}}, {"name": "google-token", "projected": {"sources": [{"serviceAccountToken": {"audience": strenv(WIF_AUDIENCE), "expirationSeconds": 3600, "path": "token"}}]}}] |
(
  select(.apiVersion == "apps/v1" and .kind == "Deployment" and .metadata.name == "google-cas-issuer" and .metadata.namespace == "cert-manager") |
  .spec.template.spec.containers[0].volumeMounts
) = [{"name": "google-cas-issuer-wif", "mountPath": "/var/run/google-cas-issuer/wif", "readOnly": true}, {"name": "google-token", "mountPath": "/var/run/secrets/google", "readOnly": true}] |
(
  select(.apiVersion == "apps/v1" and .kind == "Deployment" and .metadata.name == "google-cas-issuer" and .metadata.namespace == "cert-manager") |
  .spec.template.spec.containers[0].env
) = [{"name": "GOOGLE_APPLICATION_CREDENTIALS", "value": "/var/run/google-cas-issuer/wif/credential-configuration.json"}]' "$input"
