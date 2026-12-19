#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077

action=${1:-preview}
case "$action" in
  validate|preview|apply) ;;
  *)
    echo "Usage: bash k8s/apps/nautobot/deploy.sh [validate|preview|apply]" >&2
    exit 1
    ;;
esac

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$source_dir/../../.." && pwd -P)
KUBE_CONTEXT=${KUBE_CONTEXT:-sebalabs-kosmos-a}
NAUTOBOT_DB_BOOTSTRAP=${NAUTOBOT_DB_BOOTSTRAP:-auto}

case "$NAUTOBOT_DB_BOOTSTRAP" in
  auto|initdb|recovery) ;;
  *)
    echo "Invalid NAUTOBOT_DB_BOOTSTRAP='$NAUTOBOT_DB_BOOTSTRAP' (expected auto, initdb, or recovery)." >&2
    exit 1
    ;;
esac

for cmd in jq yq kubectl openssl shasum; do
  command -v "$cmd" >/dev/null || { echo "Missing required command: $cmd" >&2; exit 1; }
done

chart_version=$(awk -F= '$1=="version"{print $2}' "$source_dir/chart.lock")
chart_sha256=$(awk -F= '$1=="sha256"{print $2}' "$source_dir/chart.lock")
if [[ ! "$chart_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ || ! "$chart_sha256" =~ ^[0-9a-f]{64}$ ]]; then
  echo "Invalid chart.lock in $source_dir/chart.lock" >&2
  exit 1
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/kosmos-nautobot.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

k() { kubectl --context "$KUBE_CONTEXT" "$@"; }
apply_ssa() { k apply --server-side --field-manager=kosmos-nautobot "$@"; }

build_postgres_manifest() {
  local mode=$1 out=$2
  yq eval-all 'select(fileIndex == 0) * select(fileIndex == 1)' \
    "$source_dir/postgres.yaml" "$work/rendered/cnpg-backup-patch.yaml" > "$work/postgres-initdb.yaml"

  if [[ "$mode" == "initdb" ]]; then
    local archive_server=${NAUTOBOT_ARCHIVE_SERVER_NAME:-}
    if [[ -n "$archive_server" ]]; then
      if [[ ! "$archive_server" =~ ^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$ || "$archive_server" == "nautobot-db" ]]; then
        echo "NAUTOBOT_ARCHIVE_SERVER_NAME='$archive_server' must be a generation-suffixed RFC-1123 name distinct from legacy 'nautobot-db' (for example nautobot-db-g2)." >&2
        exit 1
      fi
      ARCHIVE_SERVER="$archive_server" yq \
        '.spec.plugins[0].parameters.serverName = strenv(ARCHIVE_SERVER)' \
        "$work/postgres-initdb.yaml" > "$out"
    else
      cp "$work/postgres-initdb.yaml" "$out"
    fi
    return 0
  fi

  if [[ "$mode" == "recovery" ]]; then
    local archive_server=${NAUTOBOT_ARCHIVE_SERVER_NAME:-}
    local source_server=${NAUTOBOT_RESTORE_SOURCE_SERVER:-nautobot-db-g2}
    local backup_id=${NAUTOBOT_RESTORE_BACKUP_ID:-}
    local target_name=${NAUTOBOT_RESTORE_TARGET_NAME:-}
    local target_time=${NAUTOBOT_RESTORE_TARGET_TIME:-}
    if [[ -z "$archive_server" || ! "$archive_server" =~ ^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$ || "$archive_server" == "$source_server" || "$archive_server" == "nautobot-db" ]]; then
      echo "Recovery mode requires NAUTOBOT_ARCHIVE_SERVER_NAME set to a distinct generation-suffixed archive server name (for example nautobot-db-g2) so the recovered timeline never overwrites '$source_server' or legacy 'nautobot-db'." >&2
      exit 1
    fi
    if [[ -n "$target_name" && -n "$target_time" ]]; then
      echo "Set at most one of NAUTOBOT_RESTORE_TARGET_NAME or NAUTOBOT_RESTORE_TARGET_TIME." >&2
      exit 1
    fi
    ARCHIVE_SERVER="$archive_server" SOURCE_SERVER="$source_server" \
    BACKUP_ID="$backup_id" TARGET_NAME="$target_name" TARGET_TIME="$target_time" \
    yq '
      del(.spec.bootstrap.initdb) |
      .spec.bootstrap.recovery = {
        "database": "nautobot",
        "owner": "nautobot",
        "source": strenv(SOURCE_SERVER)
      } |
      (select(strenv(BACKUP_ID) != "").spec.bootstrap.recovery.recoveryTarget.backupID) = strenv(BACKUP_ID) |
      (select(strenv(TARGET_NAME) != "").spec.bootstrap.recovery.recoveryTarget.targetName) = strenv(TARGET_NAME) |
      (select(strenv(TARGET_TIME) != "").spec.bootstrap.recovery.recoveryTarget.targetTime) = strenv(TARGET_TIME) |
      .spec.plugins[0].parameters.serverName = strenv(ARCHIVE_SERVER) |
      .spec.externalClusters = [{
        "name": strenv(SOURCE_SERVER),
        "plugin": {
          "name": "barman-cloud.cloudnative-pg.io",
          "parameters": {
            "barmanObjectName": "nautobot-backups",
            "serverName": strenv(SOURCE_SERVER),
            "sidecarImage": .spec.plugins[0].parameters.sidecarImage
          }
        }
      }]
    ' "$work/postgres-initdb.yaml" > "$out"
    return 0
  fi

  echo "Unsupported build_postgres_manifest mode: $mode" >&2
  exit 1
}

fetch_and_verify_chart() {
  local chart_path="$work/nautobot-${chart_version}.tgz"
  if [[ -n "${NAUTOBOT_CHART_TGZ:-}" ]]; then
    cp "$NAUTOBOT_CHART_TGZ" "$chart_path"
  else
    command -v curl >/dev/null || { echo "Missing required command: curl" >&2; exit 1; }
    curl -fsSL -o "$chart_path" "https://nautobot.github.io/helm-charts/nautobot-${chart_version}.tgz"
  fi
  local actual_sha
  actual_sha=$(shasum -a 256 "$chart_path" | awk '{print $1}')
  if [[ "$actual_sha" != "$chart_sha256" ]]; then
    echo "Helm chart SHA-256 mismatch: expected $chart_sha256, got $actual_sha" >&2
    exit 1
  fi
  printf '%s\n' "$chart_path"
}

bash "$source_dir/render.sh" "$work/rendered"
if [[ ! -f "$work/rendered/secret-key.yaml" ]]; then
  echo "NAUTOBOT_SECRET_KEY ExternalSecret was omitted (NAUTOBOT_SECRET_VERSION is empty)." >&2
  exit 1
fi

kubectl kustomize "$source_dir/monitoring" > "$work/monitoring.yaml"
[[ -s "$work/monitoring.yaml" ]] || { echo "Empty monitoring kustomization output." >&2; exit 1; }

if [[ "$NAUTOBOT_DB_BOOTSTRAP" == "recovery" ]]; then
  build_postgres_manifest recovery "$work/postgres.yaml"
else
  build_postgres_manifest initdb "$work/postgres.yaml"
fi

if [[ "$action" == "validate" ]]; then
  if [[ -n "${NAUTOBOT_CHART_TGZ:-}" ]]; then
    command -v helm >/dev/null || { echo "Missing required command: helm" >&2; exit 1; }
    chart=$(fetch_and_verify_chart)
    helm template nautobot "$chart" -n nautobot --skip-schema-validation -f "$source_dir/values.yaml" > "$work/helm.yaml"
    [[ -s "$work/helm.yaml" ]] || { echo "Empty Helm template render." >&2; exit 1; }
  fi
  echo "Offline validation succeeded for k8s/apps/nautobot."
  exit 0
fi

command -v helm >/dev/null || { echo "Missing required command: helm" >&2; exit 1; }
chart=$(fetch_and_verify_chart)
# Upstream nautobot-3.2.0 values.schema.json uses external raw.githubusercontent.com HTTP $refs,
# which Helm v4 rejects for hermeticity; --dry-run=server validates rendered manifests server-side.
if ! lint_out=$(helm lint --skip-schema-validation "$chart" -f "$source_dir/values.yaml" 2>&1); then
  printf '%s\n' "$lint_out" >&2
  exit 1
fi

if ! k -n cnpg-system get deployment cnpg-controller-manager barman-cloud >/dev/null 2>&1; then
  echo "Missing CloudNativePG / Barman Cloud operators in cnpg-system. Run 'bash k8s/apps/authentik/install-operators.sh' first on a cold cluster." >&2
  exit 1
fi

eso_files=(
  -f "$work/rendered/secret-store.yaml"
  -f "$work/rendered/gar-pull-secret.yaml"
  -f "$work/rendered/secret-key.yaml"
  -f "$work/rendered/backup-adc.yaml"
  -f "$work/rendered/restore-adc.yaml"
)
if [[ -f "$work/rendered/oidc-secret.yaml" ]]; then
  eso_files+=(-f "$work/rendered/oidc-secret.yaml")
fi

# Preserve immutable CNPG bootstrap/archive settings when reconciling an existing Cluster.
db_exists=0
if k -n nautobot get cluster nautobot-db -o json > "$work/live-db.json" 2>/dev/null; then
  db_exists=1
  if [[ "$NAUTOBOT_DB_BOOTSTRAP" != "auto" ]]; then
    echo "Cluster nautobot/nautobot-db already exists; unset NAUTOBOT_DB_BOOTSTRAP (auto) to reconcile in place." >&2
    exit 1
  fi
  yq eval-all '
    select(fileIndex == 0) as $desired |
    select(fileIndex == 1) as $live |
    $desired |
    .spec.bootstrap = $live.spec.bootstrap |
    (select($live.spec | has("externalClusters")).spec.externalClusters) = $live.spec.externalClusters |
    (select($live.spec.plugins[0].parameters | has("serverName")).spec.plugins[0].parameters.serverName) = $live.spec.plugins[0].parameters.serverName
  ' "$work/postgres.yaml" "$work/live-db.json" > "$work/postgres-reconcile.yaml"
  mv "$work/postgres-reconcile.yaml" "$work/postgres.yaml"
elif [[ "$NAUTOBOT_DB_BOOTSTRAP" == "auto" && "$action" == "apply" ]]; then
  echo "Cluster nautobot/nautobot-db does not exist on $KUBE_CONTEXT." >&2
  echo "Specify NAUTOBOT_DB_BOOTSTRAP=recovery NAUTOBOT_ARCHIVE_SERVER_NAME=nautobot-db-g<N> to restore from GCS, or NAUTOBOT_DB_BOOTSTRAP=initdb NAUTOBOT_ARCHIVE_SERVER_NAME=nautobot-db-g<N> for a clean-slate database with an unused generation suffix." >&2
  exit 1
fi

if [[ "$action" == "preview" ]]; then
  apply_ssa --dry-run=server -f "$source_dir/namespaces.yaml"
  k apply --server-side --dry-run=server -f "$repo_root/k8s/bootstrap/workload-endpoints/https/cloud-dns-policy.yaml"
  k apply --server-side --dry-run=server -f "$repo_root/k8s/bootstrap/workload-endpoints/gateway.yaml"

  if k get namespace nautobot >/dev/null 2>&1; then
    apply_ssa --dry-run=server "${eso_files[@]}"
    apply_ssa --dry-run=server -f "$source_dir/postgres-network.yaml" \
      -f "$work/rendered/object-store.yaml" -f "$work/postgres.yaml" \
      -f "$work/rendered/scheduled-backup.yaml"
    apply_ssa --dry-run=server -f "$source_dir/redis.yaml" -f "$source_dir/network-policy.yaml"
    helm --kube-context "$KUBE_CONTEXT" upgrade --install nautobot "$chart" \
      -n nautobot -f "$source_dir/values.yaml" --skip-schema-validation --dry-run=server --hide-secret >/dev/null
    apply_ssa --dry-run=server -f "$source_dir/edge/route.yaml"
    apply_ssa --dry-run=server -k "$source_dir/monitoring"
  else
    helm template nautobot "$chart" -n nautobot --skip-schema-validation -f "$source_dir/values.yaml" >/dev/null
    echo "Namespace 'nautobot' is not yet present on $KUBE_CONTEXT; validated Helm template locally."
  fi

  if k get validatingadmissionpolicy pilot-acme-cloud-dns-issuers -o json |
      jq -e '.spec.variables[] | select(.name=="approvedHostname") | .expression | contains("nautobot-lets-encrypt")' >/dev/null 2>&1; then
    k apply --server-side --dry-run=server -f "$source_dir/edge/issuers.yaml" \
      -f "$source_dir/edge/certificate-staging.yaml" -f "$source_dir/edge/certificate.yaml"
  else
    echo "Cloud DNS admission policy does not yet include nautobot-lets-encrypt*; Issuer dry-run will run during apply after policy update."
  fi

  if (( db_exists == 0 )) && [[ "$NAUTOBOT_DB_BOOTSTRAP" == "auto" ]]; then
    echo "NOTE: nautobot/nautobot-db is absent. Set NAUTOBOT_DB_BOOTSTRAP=recovery or NAUTOBOT_DB_BOOTSTRAP=initdb with an unused NAUTOBOT_ARCHIVE_SERVER_NAME (for example nautobot-db-g2) when running apply."
  fi
  echo "Preview succeeded against $KUBE_CONTEXT."
  exit 0
fi

# --- action == apply ---
apply_ssa -f "$source_dir/namespaces.yaml"
apply_ssa "${eso_files[@]}"
k -n nautobot wait --for=condition=Ready secretstore/eso-gcpsm --timeout=120s
k -n nautobot wait --for=condition=Ready externalsecret/nautobot-secret-key --timeout=120s
k -n nautobot wait --for=condition=Ready externalsecret/nautobot-gar-pull --timeout=120s
if [[ -f "$work/rendered/oidc-secret.yaml" ]]; then
  k -n nautobot wait --for=condition=Ready secretstore/openbao-oidc --timeout=120s
  k -n nautobot wait --for=condition=Ready externalsecret/nautobot-oidc --timeout=120s
fi

apply_ssa -f "$source_dir/postgres-network.yaml" -f "$work/rendered/object-store.yaml"
apply_ssa -f "$work/postgres.yaml"
k -n nautobot wait --for=condition=Ready cluster/nautobot-db --timeout=420s
k -n nautobot wait --for=condition=ContinuousArchiving cluster/nautobot-db --timeout=240s
apply_ssa -f "$work/rendered/scheduled-backup.yaml"

if ! k -n nautobot get secret nautobot-redis >/dev/null 2>&1; then
  openssl rand -hex 32 | tr -d '\n' > "$work/redis-password"
  k -n nautobot create secret generic nautobot-redis --from-file=redis-password="$work/redis-password"
  rm -f "$work/redis-password"
fi
apply_ssa -f "$source_dir/redis.yaml" -f "$source_dir/network-policy.yaml"
k -n nautobot rollout status deployment/nautobot-redis --timeout=120s

helm --kube-context "$KUBE_CONTEXT" upgrade --install nautobot "$chart" \
  -n nautobot -f "$source_dir/values.yaml" --skip-schema-validation
k -n nautobot rollout status deployment/nautobot-default --timeout=420s
k -n nautobot rollout status deployment/nautobot-celery-default --timeout=240s
k -n nautobot rollout status deployment/nautobot-celery-beat --timeout=240s

k apply --server-side -f "$repo_root/k8s/bootstrap/workload-endpoints/https/cloud-dns-policy.yaml"
k apply --server-side -f "$source_dir/edge/issuers.yaml" -f "$source_dir/edge/certificate-staging.yaml"
k -n workload-gateway wait --for=condition=Ready certificate/nautobot-staging --timeout=300s
k apply --server-side -f "$source_dir/edge/certificate.yaml"
k -n workload-gateway wait --for=condition=Ready certificate/nautobot --timeout=300s
k apply --server-side -f "$repo_root/k8s/bootstrap/workload-endpoints/gateway.yaml"
apply_ssa -f "$source_dir/edge/route.yaml"

apply_ssa -k "$source_dir/monitoring"
echo "Nautobot stack converged on $KUBE_CONTEXT."
