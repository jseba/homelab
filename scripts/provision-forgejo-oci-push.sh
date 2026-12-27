#!/usr/bin/env bash
# Idempotently provision the dedicated least-privilege Forgejo OCI push bot
# (`forgejo-ci-push`, team `sebalabs/oci-push`, units_map `repo.packages: write`,
# PAT scope `write:package`) and seed OpenBao `kv/services/woodpecker/registry-push`.
#
# Requires an operator Forgejo admin API token (`FORGEJO_ADMIN_TOKEN`, e.g. from
# `josh_admin` with write:admin + write:organization) and a kubectl context with
# permission to mint an `openbao-admin/openbao-publisher` token and port-forward
# `openbao/svc/openbao-active`. Never reads or uses break-glass `forgejo-admin`.
set -euo pipefail
set +x
umask 077

FORGEJO_URL="${FORGEJO_URL:-https://git.apps.jseba.dev}"
FORGEJO_ORG="${FORGEJO_ORG:-sebalabs}"
KUBECTL_CONTEXT="${KUBECTL_CONTEXT:-k8s-admin}"
OPENBAO_LOCAL_PORT="${OPENBAO_LOCAL_PORT:-18205}"
BOT_USER="forgejo-ci-push"
BOT_EMAIL="forgejo-ci-push@sebalabs.internal"
TEAM_NAME="oci-push"
TOKEN_NAME="woodpecker-oci-push"
OPENBAO_PATH="services/woodpecker/registry-push"

if [ -z "${FORGEJO_ADMIN_TOKEN:-}" ]; then
  echo "error: set FORGEJO_ADMIN_TOKEN (Forgejo Site Admin PAT from josh_admin) in your environment." >&2
  exit 1
fi

TMPD="$(mktemp -d /tmp/forgejo-oci-push.XXXXXX)"
NETRC_BOT="$TMPD/netrc-bot"
NETRC_PAT="$TMPD/netrc-pat"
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

echo "=== 1. Ensure non-admin service user ${BOT_USER} exists ==="
BOT_PASS="$(openssl rand -base64 32 | tr -dc 'A-Za-z0-9' | head -c 32)"
USER_EXISTS="$(fj_admin "${FORGEJO_URL}/api/v1/admin/users?limit=100" \
  | jq -r --arg u "$BOT_USER" '[.[] | select(.login == $u)] | length')"

if [ "$USER_EXISTS" = "0" ]; then
  jq -n --arg u "$BOT_USER" --arg e "$BOT_EMAIL" --arg pw "$BOT_PASS" '{
    username: $u,
    email: $e,
    full_name: "Woodpecker CI Protected-Branch OCI Push",
    password: $pw,
    must_change_password: false,
    visibility: "private",
    send_notify: false
  }' > "$TMPD/create-user.json"
  fj_admin -X POST -H "Content-Type: application/json" \
    --data-binary @"$TMPD/create-user.json" \
    "${FORGEJO_URL}/api/v1/admin/users" \
    | jq -r '"created user: \(.login) (id=\(.id), admin=\(.is_admin))"'
else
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
  echo "user ${BOT_USER} already exists (admin=false); refreshed ephemeral password for token minting"
fi

echo "=== 2. Ensure least-privilege team ${FORGEJO_ORG}/${TEAM_NAME} (repo.packages: write only) ==="
TEAM_ID="$(fj_admin "${FORGEJO_URL}/api/v1/orgs/${FORGEJO_ORG}/teams" \
  | jq -r --arg name "$TEAM_NAME" '.[] | select(.name == $name) | .id' | head -n 1)"

if [ -z "$TEAM_ID" ]; then
  jq -n --arg name "$TEAM_NAME" '{
    name: $name,
    description: "Package-only OCI push for Woodpecker CI protected-branch publisher",
    permission: "write",
    includes_all_repositories: false,
    units_map: {"repo.packages": "write"}
  }' > "$TMPD/team.json"
  TEAM_ID="$(fj_admin -X POST -H "Content-Type: application/json" \
    --data-binary @"$TMPD/team.json" \
    "${FORGEJO_URL}/api/v1/orgs/${FORGEJO_ORG}/teams" | jq -r '.id')"
  echo "created team ${FORGEJO_ORG}/${TEAM_NAME} (id=${TEAM_ID})"
else
  jq -n --arg name "$TEAM_NAME" '{
    name: $name,
    description: "Package-only OCI push for Woodpecker CI protected-branch publisher",
    permission: "write",
    includes_all_repositories: false,
    units_map: {"repo.packages": "write"}
  }' > "$TMPD/team.json"
  fj_admin -X PATCH -H "Content-Type: application/json" \
    --data-binary @"$TMPD/team.json" \
    "${FORGEJO_URL}/api/v1/teams/${TEAM_ID}" >/dev/null
  echo "reconciled team ${FORGEJO_ORG}/${TEAM_NAME} (id=${TEAM_ID})"
fi

fj_admin -X PUT "${FORGEJO_URL}/api/v1/teams/${TEAM_ID}/members/${BOT_USER}" >/dev/null
echo "verified ${BOT_USER} membership in ${FORGEJO_ORG}/${TEAM_NAME}"

echo "=== 3. Mint write:package-only PAT for ${BOT_USER} ==="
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
  -d "{\"name\":\"${TOKEN_NAME}\",\"scopes\":[\"write:package\"]}" \
  "${FORGEJO_URL}/api/v1/users/${BOT_USER}/tokens" > "$TMPD/token.json"
TOKEN_SCOPES="$(jq -r '.scopes | join(",")' "$TMPD/token.json")"
echo "minted PAT ${TOKEN_NAME} (scopes=${TOKEN_SCOPES})"

echo "=== 4. Verify PAT permissions (positive OCI pull+push, negative Git repo read) ==="
PAT_VAL="$(jq -r '.sha1' "$TMPD/token.json")"
cat > "$NETRC_PAT" <<EOF
machine ${FORGEJO_HOST}
login ${BOT_USER}
password ${PAT_VAL}
EOF
chmod 0600 "$NETRC_PAT"

HTTP_V2="$(curl -sS --netrc-file "$NETRC_PAT" -o /dev/null -w '%{http_code}' \
  "${FORGEJO_URL}/v2/token?service=container_registry&scope=repository:${FORGEJO_ORG}/homelab-ci:pull,push")"
echo "Forgejo /v2/token pull,push status: HTTP ${HTTP_V2}"
[ "$HTTP_V2" = "200" ]

HTTP_REPO="$(curl -sS -H "Authorization: token ${PAT_VAL}" -o /dev/null -w '%{http_code}' \
  "${FORGEJO_URL}/api/v1/repos/${FORGEJO_ORG}/homelab")"
echo "Negative check (read ${FORGEJO_ORG}/homelab repo with package-only PAT): HTTP ${HTTP_REPO}"
[ "$HTTP_REPO" = "403" ] || [ "$HTTP_REPO" = "404" ]

echo "=== 5. Publish credential to OpenBao kv/${OPENBAO_PATH} (CAS-safe) ==="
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
  | jq -r '"published kv/services/woodpecker/registry-push version=\(.data.version)"'

echo "Done! ESO will sync kv/${OPENBAO_PATH} -> woodpecker-registry-publish/forgejo-oci-push."
