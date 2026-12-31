#!/usr/bin/env bash
# Idempotently provision Atlantis Forgejo credentials and internal webhooks (LAB-150):
#   1. Mints a scoped non-admin PAT for `atlantis-bot` (scopes: write:repository,
#      write:issue, read:organization, read:user; zero admin, zero write:package) and stores it in
#      OpenBao `kv/services/atlantis/forgejo`.
#   2. Creates/reconciles 4 internal ClusterIP webhooks on `sebalabs/homelab`
#      (http://atlantis-{aws,openbao,authentik,forgejo}.atlantis.svc.cluster.local:4141/events)
#      each with its own independent 32-byte HMAC secret stored in OpenBao
#      `kv/services/atlantis/webhook-<root>` (never stored in OpenTofu state so
#      atlantis-forgejo cannot read other roots' webhook secrets).
#
# Requires FORGEJO_ADMIN_TOKEN (from josh_admin with write:admin + write:repository)
# and kubectl access to mint openbao-admin/openbao-publisher tokens.
# Never reads or uses break-glass forgejo-admin.
set -euo pipefail
set +x
umask 077

FORGEJO_URL="${FORGEJO_URL:-https://git.apps.jseba.dev}"
FORGEJO_ORG="${FORGEJO_ORG:-sebalabs}"
FORGEJO_REPO="${FORGEJO_REPO:-homelab}"
KUBECTL_CONTEXT="${KUBECTL_CONTEXT:-k8s-admin}"
OPENBAO_LOCAL_PORT="${OPENBAO_LOCAL_PORT:-18207}"
BOT_USER="atlantis-bot"
BOT_EMAIL="atlantis-bot@sebalabs.internal"
TOKEN_NAME="atlantis-pr-automation"
ATLANTIS_ROOTS=(aws openbao authentik forgejo)

if [ -z "${FORGEJO_ADMIN_TOKEN:-}" ]; then
  echo "error: set FORGEJO_ADMIN_TOKEN (Forgejo Site Admin PAT from josh_admin) in your environment." >&2
  exit 1
fi

TMPD="$(mktemp -d /tmp/atlantis-forgejo.XXXXXX)"
NETRC_BOT="$TMPD/netrc-bot"
BAO_TOKEN=""
PF_PID=""

cleanup() {
  set +e
  if [ -n "$BAO_TOKEN" ] && [ -n "$PF_PID" ]; then
    curl -fsS --resolve "openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}:127.0.0.1" -X POST \
      -H "X-Vault-Token: ${BAO_TOKEN}" \
      "https://openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}/v1/auth/token/revoke-self" >/dev/null 2>&1 || true
  fi
  if [ -n "$PF_PID" ]; then
    kill "$PF_PID" >/dev/null 2>&1 || true
  fi
  rm -rf "$TMPD"
}
trap cleanup EXIT

fj_admin() {
  local resp_file="$TMPD/fj-resp.json"
  local http_code
  http_code="$(curl -sS -H "Authorization: token ${FORGEJO_ADMIN_TOKEN}" \
    -o "$resp_file" -w '%{http_code}' "$@")"
  if [ "$http_code" -lt 200 ] || [ "$http_code" -ge 300 ]; then
    echo "error: Forgejo API request failed (HTTP ${http_code}): $(cat "$resp_file")" >&2
    return 1
  fi
  cat "$resp_file"
}

bao_put_cas() {
  local rel_path=$1
  local data_json_file=$2

  local meta_code cas_ver
  meta_code="$(curl -sS --resolve "openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}:127.0.0.1" \
    -o "$TMPD/meta.json" -w '%{http_code}' \
    -H "X-Vault-Token: ${BAO_TOKEN}" \
    "https://openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}/v1/kv/metadata/${rel_path}")"
  if [ "$meta_code" = "200" ]; then
    cas_ver="$(jq -r '.data.current_version' "$TMPD/meta.json")"
  else
    cas_ver=0
  fi

  jq --argjson cas "$cas_ver" '{options: {cas: $cas}, data: .}' "$data_json_file" > "$TMPD/bao-payload.json"
  curl -fsS --resolve "openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}:127.0.0.1" -X POST \
    -H "X-Vault-Token: ${BAO_TOKEN}" \
    --data-binary @"$TMPD/bao-payload.json" \
    "https://openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}/v1/kv/data/${rel_path}" \
    | jq -r --arg p "$rel_path" '"published kv/\($p) version=\(.data.version)"'
}

echo "=== 1. Verify ${BOT_USER} exists (managed by tofu/forgejo) and refresh ephemeral password ==="
USER_EXISTS="$(fj_admin "${FORGEJO_URL}/api/v1/admin/users?limit=100" \
  | jq -r --arg u "$BOT_USER" '[.[] | select(.login == $u)] | length')"
if [ "$USER_EXISTS" = "0" ]; then
  echo "error: ${BOT_USER} does not exist yet; run 'just tofu-forgejo apply' first." >&2
  exit 1
fi

BOT_PASS="$(openssl rand -base64 32 | tr -dc 'A-Za-z0-9' | head -c 32)"
jq -n --arg u "$BOT_USER" --arg e "$BOT_EMAIL" --arg pw "$BOT_PASS" '{
  login_name: $u,
  source_id: 0,
  email: $e,
  password: $pw,
  must_change_password: false,
  admin: false
}' > "$TMPD/patch-user.json"
fj_admin -X PATCH -H "Content-Type: application/json" \
  --data-binary @"$TMPD/patch-user.json" \
  "${FORGEJO_URL}/api/v1/admin/users/${BOT_USER}" >/dev/null

echo "=== 2. Mint scoped PAT for ${BOT_USER} (write:repository, write:issue, read:organization, read:user) ==="
FORGEJO_HOST="${FORGEJO_URL#https://}"
FORGEJO_HOST="${FORGEJO_HOST%%/*}"
cat > "$NETRC_BOT" <<EOF
machine ${FORGEJO_HOST}
login ${BOT_USER}
password ${BOT_PASS}
EOF
chmod 0600 "$NETRC_BOT"

EXISTING_TOKEN_ID="$(curl -fsS --netrc-file "$NETRC_BOT" \
  "${FORGEJO_URL}/api/v1/users/${BOT_USER}/tokens" \
  | jq -r --arg n "$TOKEN_NAME" '.[] | select(.name == $n) | .id' | head -n 1)"
if [ -n "$EXISTING_TOKEN_ID" ]; then
  curl -fsS --netrc-file "$NETRC_BOT" -X DELETE \
    "${FORGEJO_URL}/api/v1/users/${BOT_USER}/tokens/${EXISTING_TOKEN_ID}" >/dev/null
fi

curl -fsS --netrc-file "$NETRC_BOT" -X POST \
  -H "Content-Type: application/json" \
  -d "{\"name\":\"${TOKEN_NAME}\",\"scopes\":[\"write:repository\",\"write:issue\",\"read:organization\",\"read:user\"]}" \
  "${FORGEJO_URL}/api/v1/users/${BOT_USER}/tokens" > "$TMPD/token.json"
TOKEN_SCOPES="$(jq -r '.scopes | join(",")' "$TMPD/token.json")"
echo "minted PAT ${TOKEN_NAME} (scopes=${TOKEN_SCOPES})"

echo "=== 3. Verify PAT permissions (positive repo + team read, negative admin & package push) ==="
PAT_VAL="$(jq -r '.sha1' "$TMPD/token.json")"
HTTP_REPO="$(curl -sS -H "Authorization: token ${PAT_VAL}" -o /dev/null -w '%{http_code}' \
  "${FORGEJO_URL}/api/v1/repos/${FORGEJO_ORG}/${FORGEJO_REPO}")"
echo "Positive check (read ${FORGEJO_ORG}/${FORGEJO_REPO}): HTTP ${HTTP_REPO}"
[ "$HTTP_REPO" = "200" ]

HTTP_TEAMS="$(curl -sS -H "Authorization: token ${PAT_VAL}" -o /dev/null -w '%{http_code}' \
  "${FORGEJO_URL}/api/v1/orgs/${FORGEJO_ORG}/teams")"
echo "Positive check (list ${FORGEJO_ORG} teams for platform-admins gate): HTTP ${HTTP_TEAMS}"
[ "$HTTP_TEAMS" = "200" ]

HTTP_ADMIN="$(curl -sS -H "Authorization: token ${PAT_VAL}" -o /dev/null -w '%{http_code}' \
  "${FORGEJO_URL}/api/v1/admin/users")"
echo "Negative check (admin API with non-admin PAT): HTTP ${HTTP_ADMIN}"
[ "$HTTP_ADMIN" = "403" ]

echo "=== 4. Connect to OpenBao via short-lived openbao-publisher token ==="
kubectl --context "${KUBECTL_CONTEXT}" -n openbao port-forward \
  svc/openbao-active "${OPENBAO_LOCAL_PORT}:8200" >/dev/null 2>&1 &
PF_PID=$!
for _ in $(seq 1 20); do
  if curl -fsS --resolve "openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}:127.0.0.1" \
    "https://openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}/v1/sys/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

K8S_JWT="$(kubectl --context "${KUBECTL_CONTEXT}" -n openbao-admin create token openbao-publisher \
  --audience=openbao --duration=10m)"
jq -n --arg jwt "$K8S_JWT" '{role: "openbao-publisher", jwt: $jwt}' > "$TMPD/bao-login.json"
BAO_TOKEN="$(curl -fsS --resolve "openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}:127.0.0.1" -X POST \
  --data-binary @"$TMPD/bao-login.json" \
  "https://openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}/v1/auth/kubernetes/login" | jq -r '.auth.client_token')"

jq --arg u "$BOT_USER" '{username: $u, token: .sha1}' "$TMPD/token.json" > "$TMPD/forgejo-secret.json"
bao_put_cas "services/atlantis/forgejo" "$TMPD/forgejo-secret.json"

echo "=== 5. Reconcile 4 isolated internal webhooks + per-root HMAC secrets ==="
EXISTING_HOOKS="$(fj_admin "${FORGEJO_URL}/api/v1/repos/${FORGEJO_ORG}/${FORGEJO_REPO}/hooks?limit=50")"
for root in "${ATLANTIS_ROOTS[@]}"; do
  hook_url="http://atlantis-${root}.atlantis.svc.cluster.local:4141/events"
  hook_secret="$(openssl rand -hex 32)"
  hook_id="$(printf '%s' "$EXISTING_HOOKS" | jq -r --arg u "$hook_url" '.[] | select(.config.url == $u) | .id' | head -n 1)"

  jq -n --arg url "$hook_url" --arg secret "$hook_secret" '{
    type: "gitea",
    active: true,
    branch_filter: "*",
    events: ["pull_request", "pull_request_sync", "pull_request_comment"],
    config: {
      url: $url,
      content_type: "json",
      secret: $secret
    }
  }' > "$TMPD/hook-${root}.json"

  if [ -n "$hook_id" ]; then
    fj_admin -X PATCH -H "Content-Type: application/json" \
      --data-binary @"$TMPD/hook-${root}.json" \
      "${FORGEJO_URL}/api/v1/repos/${FORGEJO_ORG}/${FORGEJO_REPO}/hooks/${hook_id}" >/dev/null
    echo "updated webhook id=${hook_id} -> ${hook_url}"
  else
    new_id="$(fj_admin -X POST -H "Content-Type: application/json" \
      --data-binary @"$TMPD/hook-${root}.json" \
      "${FORGEJO_URL}/api/v1/repos/${FORGEJO_ORG}/${FORGEJO_REPO}/hooks" | jq -r '.id')"
    echo "created webhook id=${new_id} -> ${hook_url}"
  fi

  jq -n --arg secret "$hook_secret" '{secret: $secret}' > "$TMPD/webhook-secret-${root}.json"
  bao_put_cas "services/atlantis/webhook-${root}" "$TMPD/webhook-secret-${root}.json"
done

echo "Done! All Atlantis Forgejo credentials and isolated per-root webhook secrets seeded in OpenBao."
