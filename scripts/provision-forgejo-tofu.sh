#!/usr/bin/env bash
# Idempotently provision the dedicated Forgejo OpenTofu automation service account
# (`forgejo-tofu`, Site Admin, PAT scopes: write:admin,write:organization,write:repository,write:user;
# explicitly excluding write:package and SSH keys) and seed OpenBao `kv/services/forgejo/tofu`.
#
# Requires an operator Forgejo Site Admin PAT (`FORGEJO_ADMIN_TOKEN`, e.g. from
# `josh_admin` with write:admin + write:organization) and a kubectl context with
# permission to mint an `openbao-admin/openbao-publisher` token and port-forward
# `openbao/svc/openbao-active`. Never reads or uses break-glass `forgejo-admin`.
set -euo pipefail
set +x
umask 077

FORGEJO_URL="${FORGEJO_URL:-https://git.apps.jseba.dev}"
FORGEJO_ORG="${FORGEJO_ORG:-sebalabs}"
KUBECTL_CONTEXT="${KUBECTL_CONTEXT:-k8s-admin}"
OPENBAO_LOCAL_PORT="${OPENBAO_LOCAL_PORT:-18206}"
BOT_USER="forgejo-tofu"
BOT_EMAIL="forgejo-tofu@sebalabs.internal"
TOKEN_NAME="forgejo-tofu-api"
OPENBAO_PATH="services/forgejo/tofu"

if [ -z "${FORGEJO_ADMIN_TOKEN:-}" ]; then
  echo "error: set FORGEJO_ADMIN_TOKEN (Forgejo Site Admin PAT from josh_admin) in your environment." >&2
  exit 1
fi

TMPD="$(mktemp -d /tmp/forgejo-tofu-prov.XXXXXX)"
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

echo "=== 1. Ensure Site Admin automation user ${BOT_USER} exists ==="
BOT_PASS="$(openssl rand -base64 32 | tr -dc 'A-Za-z0-9' | head -c 32)"
USER_EXISTS="$(fj_admin "${FORGEJO_URL}/api/v1/admin/users?limit=100" \
  | jq -r --arg u "$BOT_USER" '[.[] | select(.login == $u)] | length')"

if [ "$USER_EXISTS" = "0" ]; then
  jq -n --arg u "$BOT_USER" --arg e "$BOT_EMAIL" --arg pw "$BOT_PASS" '{
    username: $u,
    email: $e,
    full_name: "OpenTofu Forgejo Automation",
    password: $pw,
    must_change_password: false,
    visibility: "private",
    send_notify: false
  }' > "$TMPD/create-user.json"
  fj_admin -X POST -H "Content-Type: application/json" \
    --data-binary @"$TMPD/create-user.json" \
    "${FORGEJO_URL}/api/v1/admin/users" \
    | jq -r '"created user: \(.login) (id=\(.id))"'
fi

# Ensure admin=true, private visibility, and refreshed ephemeral password for PAT minting.
jq -n --arg u "$BOT_USER" --arg e "$BOT_EMAIL" --arg pw "$BOT_PASS" '{
  login_name: $u,
  source_id: 0,
  email: $e,
  full_name: "OpenTofu Forgejo Automation",
  password: $pw,
  must_change_password: false,
  visibility: "private",
  admin: true
}' > "$TMPD/patch-user.json"
fj_admin -X PATCH -H "Content-Type: application/json" \
  --data-binary @"$TMPD/patch-user.json" \
  "${FORGEJO_URL}/api/v1/admin/users/${BOT_USER}" \
  | jq -r '"reconciled user: \(.login) (id=\(.id), admin=\(.is_admin), visibility=\(.visibility))"'

echo "=== 2. Mint scoped PAT for ${BOT_USER} (excluding write:package) ==="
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
  -d "{\"name\":\"${TOKEN_NAME}\",\"scopes\":[\"write:admin\",\"write:organization\",\"write:repository\",\"write:user\"]}" \
  "${FORGEJO_URL}/api/v1/users/${BOT_USER}/tokens" > "$TMPD/token.json"
TOKEN_SCOPES="$(jq -r '.scopes | join(",")' "$TMPD/token.json")"
echo "minted PAT ${TOKEN_NAME} (scopes=${TOKEN_SCOPES})"

echo "=== 3. Verify PAT permissions ==="
PAT_VAL="$(jq -r '.sha1' "$TMPD/token.json")"
HTTP_ADMIN="$(curl -sS -H "Authorization: token ${PAT_VAL}" -o /dev/null -w '%{http_code}' \
  "${FORGEJO_URL}/api/v1/admin/users?limit=1")"
HTTP_ORG="$(curl -sS -H "Authorization: token ${PAT_VAL}" -o /dev/null -w '%{http_code}' \
  "${FORGEJO_URL}/api/v1/orgs/${FORGEJO_ORG}")"
echo "Admin API check: HTTP ${HTTP_ADMIN}, Org API check: HTTP ${HTTP_ORG}"
[ "$HTTP_ADMIN" = "200" ] && [ "$HTTP_ORG" = "200" ]

echo "=== 4. Publish credential to OpenBao kv/${OPENBAO_PATH} (CAS-safe) ==="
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

META_CODE="$(curl -sS --resolve "openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}:127.0.0.1" \
  -o "$TMPD/meta.json" -w '%{http_code}' \
  -H "X-Vault-Token: ${BAO_TOKEN}" \
  "https://openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}/v1/kv/metadata/${OPENBAO_PATH}")"
if [ "$META_CODE" = "200" ]; then
  CAS_VER="$(jq -r '.data.current_version' "$TMPD/meta.json")"
else
  CAS_VER=0
fi

jq --arg u "$BOT_USER" --argjson cas "$CAS_VER" '{
  options: { cas: $cas },
  data: {
    username: $u,
    token: .sha1
  }
}' "$TMPD/token.json" > "$TMPD/bao-secret.json"

curl -fsS --resolve "openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}:127.0.0.1" -X POST \
  -H "X-Vault-Token: ${BAO_TOKEN}" \
  --data-binary @"$TMPD/bao-secret.json" \
  "https://openbao.apps.jseba.dev:${OPENBAO_LOCAL_PORT}/v1/kv/data/${OPENBAO_PATH}" \
  | jq -r '"published kv/services/forgejo/tofu version=\(.data.version)"'

echo "Done! Run 'just tofu-forgejo plan' once openbao-admin/forgejo-tofu and tofu/openbao are applied."
