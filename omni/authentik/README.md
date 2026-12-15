# Authentik signing key and PostgreSQL backups

LAB-6 prepares the Google Cloud and Kubernetes configuration. The Google Cloud custodian activates it in [LAB-7](https://linear.app/sebalabs/issue/LAB-7/activate-authentik-secret-and-backup-access). Install CloudNativePG and enable archiving in LAB-8 only after the bucket access checks pass.

| Resource | Name or permission |
| --- | --- |
| Secret Manager container | `kosmos-a-authentik-signing-key` |
| ESO identity | `authentik/eso-gcpsm`, with accessor on that single secret |
| Kubernetes destination | `authentik/authentik-signing-key`, key `AUTHENTIK_SECRET_KEY` |
| Backup destination | `gs://kosmos-a-authentik-backups-<project-number>/postgres`, with Barman server name `authentik-db` |
| Backup writer | `authentik/authentik-db`, with bucket metadata, object list, read, create and delete, and multipart upload create and abort |
| Restore reader | `authentik-restore/authentik-db-restore`, with bucket metadata and object list and read |
| Google Cloud custodian | Explicit user or group with the reader permissions and signing-key version publish and read |

The bucket uses uniform bucket-level access, public access prevention, Google Cloud encryption at rest, a seven-day minimum object age before deletion, and seven-day soft delete. The minimum age policy is unlocked. Object versioning lets Barman publish updated `backup.info` metadata while each superseded generation stays protected by retention. Barman manages the 30-day recovery window for the live backup catalog under `postgres/`. Lifecycle rules expire smoke objects at eight days and also expire noncurrent generations eight days after replacement or deletion. [Google Cloud bucket retention](https://docs.cloud.google.com/storage/docs/bucket-lock) · [Google Cloud object versioning](https://docs.cloud.google.com/storage/docs/object-versioning)

## Review and activate Google Cloud

Run from the repository root in `devenv shell` on an encrypted operator workstation. Use the shared GCS state (`gs://kosmos-a-tofu-state-194267936710/gcp`) and foundation inputs for `tofu/gcp`. Confirm the Kubernetes issuer and JWKS still match the live provider. Keep shell tracing disabled and work in a private directory.

```bash
set -euo pipefail
set +x
umask 077
k() { kubectl --context sebalabs-kosmos-a "$@"; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

GCP_PROJECT=$(jq -er '.project_id' omni/bootstrap-secrets.json)
export GCP_PROJECT
# Set this to the approved custodian. Supply the existing foundation inputs as usual.
export TF_VAR_authentik_custodian_member='user:operator@example.com'
tofu -chdir=tofu/gcp init -lockfile=readonly
tofu -chdir=tofu/gcp plan -out="$work/authentik.tfplan"
tofu -chdir=tofu/gcp show -no-color "$work/authentik.tfplan"
```

Expect the existing `kosmos-a` provider allowlist to gain three exact Kubernetes subjects. Review the new secret container, its three IAM bindings, the private bucket, two custom roles, and three bucket-level bindings. Existing subject entries and unrelated infrastructure should be preserved. Investigate unrelated drift before applying. Cloud Console locations are **IAM & Admin → Workload Identity Federation**, **Security → Secret Manager**, and **Cloud Storage → Buckets**.

```bash
# Apply the reviewed plan in LAB-7.
tofu -chdir=tofu/gcp apply "$work/authentik.tfplan"
WIF_AUDIENCE=$(tofu -chdir=tofu/gcp output -raw wif_audience)
AUTHENTIK_BACKUP_BUCKET=$(tofu -chdir=tofu/gcp output -raw authentik_backups_bucket)
export WIF_AUDIENCE AUTHENTIK_BACKUP_BUCKET
signing_secret=$(tofu -chdir=tofu/gcp output -raw authentik_signing_key_secret)
gcloud secrets get-iam-policy "$signing_secret" --project="$GCP_PROJECT"
gcloud storage buckets describe "gs://$AUTHENTIK_BACKUP_BUCKET"
gcloud storage buckets get-iam-policy "gs://$AUTHENTIK_BACKUP_BUCKET"
```

With the foundation admin identity, confirm the IAM members and roles against the table and verify public access prevention and retention in the bucket description. The workload bindings are on the single secret and single bucket. Review any inherited project permissions with the custodian.

If Cloud Storage rejects a new custom IAM role immediately after creation, confirm the role and bucket belong to the intended project. Allow IAM propagation, then replan from the updated state and verify the plan contains only the remaining approved bindings before retrying.

## Escrow and publish the signing key

If the secret already has a valid published key, obtain and verify its existing escrow copy and reuse the recorded numeric version. The approved Kosmos escrow is `Backups/Authentik/kosmos-a-authentik-signing-key.sops.json` in iCloud Drive, encrypted with the repository's SOPS/age recipients. Keep an independent recovery identity available during a cluster outage. For first activation, verify that the Secret Manager container has no versions and that the escrow file does not already exist.

```bash
unset SOPS_AGE_RECIPIENTS SOPS_KMS_ARN SOPS_PGP_FP SOPS_GCP_KMS_IDS SOPS_AZURE_KEYVAULT_URLS
export SOPS_AGE_KEY_CMD='age-plugin-yubikey --identity'
escrow_dir="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Backups/Authentik"
mkdir -p "$escrow_dir"
escrow="$escrow_dir/kosmos-a-authentik-signing-key.sops.json"
test ! -e "$escrow"
openssl rand -hex 64 | tr -d '\n' > "$work/authentik.key"
test "$(wc -c < "$work/authentik.key")" -eq 128
sops --config .sops.yaml encrypt --filename-override authentik-signing-key.sops.json \
  --input-type binary --output-type json "$work/authentik.key" > "$work/escrow.sops.json"
(set -o noclobber; cat "$work/escrow.sops.json" > "$escrow")
sops decrypt --input-type json --output-type binary "$escrow" > "$work/escrow-readback.key"
cmp -s "$work/authentik.key" "$work/escrow-readback.key"

# Confirm iCloud reports the encrypted escrow uploaded before publishing.
# Use the approved custodian identity.
version_name=$(gcloud secrets versions add "$signing_secret" --project="$GCP_PROJECT" \
  --data-file="$work/authentik.key" --format='value(name)')
export AUTHENTIK_SECRET_VERSION=${version_name##*/}
[[ "$AUTHENTIK_SECRET_VERSION" =~ ^[1-9][0-9]*$ ]]
gcloud secrets versions access "$AUTHENTIK_SECRET_VERSION" --project="$GCP_PROJECT" \
  --secret="$signing_secret" --out-file="$work/gsm-readback.key"
cmp -s "$work/authentik.key" "$work/gsm-readback.key"
```

Record the numeric version, escrow location and owner in the recovery inventory. Store the key and its readbacks only in the private workspace and erase that workspace after activation. If an upload response is lost, have the foundation admin inspect version metadata and verify a candidate version's bytes privately before retrying. During recovery, decrypt the escrowed key and publish those same bytes if the original version or project is unavailable. Use the resulting numeric version for the new store. Both recovery paths work before OpenBao is restored.

## Confirm signing-key delivery

```bash
bash omni/authentik/render.sh "$work/rendered"
k apply --server-side --dry-run=server -f omni/authentik/namespaces.yaml
k apply --server-side -f omni/authentik/namespaces.yaml
k -n authentik get secret authentik-signing-key --ignore-not-found -o name
# If a target already exists, verify its ownership and key before proceeding.
k apply --server-side --dry-run=server -f "$work/rendered/secret-store.yaml" \
  -f "$work/rendered/signing-key.yaml"
k apply --server-side -f "$work/rendered/secret-store.yaml" -f "$work/rendered/signing-key.yaml"
for account in eso-gcpsm authentik-db; do
  jq -n --arg account "$account" '{
    apiVersion: "authorization.k8s.io/v1",
    kind: "SubjectAccessReview",
    spec: {
      user: "system:serviceaccount:external-secrets:external-secrets",
      groups: ["system:serviceaccounts", "system:serviceaccounts:external-secrets", "system:authenticated"],
      resourceAttributes: {
        namespace: "authentik", verb: "create", resource: "serviceaccounts",
        subresource: "token", name: $account
      }
    }
  }' | k create -f - -o json | jq '{account: .spec.resourceAttributes.name, allowed: .status.allowed}'
done
k -n authentik wait --for=condition=Ready secretstore/eso-gcpsm --timeout=120s
k -n authentik wait --for=condition=Ready externalsecret/authentik-signing-key --timeout=120s
k -n authentik get externalsecret authentik-signing-key
test "$(k -n authentik get secret authentik-signing-key \
  -o go-template='{{if index .data "AUTHENTIK_SECRET_KEY"}}present{{end}}')" = present
```

Review each namespace and the rendered, nonsecret references before applying. The renderer requires a new output directory. The authorization reviews should return `true` for `eso-gcpsm` and `false` for `authentik-db`. The ExternalSecret should report `SecretSynced`, and the presence check should exit zero with no payload in the output. The store has a single TokenRequest Role and RoleBinding for ESO in `authentik`. Limit pod and secret configuration in these namespaces to trusted Kubernetes operators. The server and worker use the same key reference. CNPG creates and owns the database credentials separately.

## Prove bucket access before installing PostgreSQL

The rendered `*-adc.yaml` files contain only public external-account configuration. The actual JWT is a rotating projected token. The Barman API uses a Kubernetes Secret to reference that configuration. No service-account key or project-wide storage role is needed.

The bucket checks can run before key publication. Render into a fresh directory with `AUTHENTIK_SECRET_VERSION` unset and apply the two reviewed namespaces. The renderer omits the signing-key ExternalSecret until it receives a numeric version.

```bash
k apply --server-side --dry-run=server -f "$work/rendered/backup-adc.yaml" -f "$work/rendered/restore-adc.yaml"
k apply --server-side -f "$work/rendered/backup-adc.yaml" -f "$work/rendered/restore-adc.yaml"

# Create temporary service accounts before CNPG owns these names.
k -n authentik create serviceaccount authentik-db
k -n authentik-restore create serviceaccount authentik-db-restore
k -n authentik create --dry-run=server -f "$work/rendered/backup-smoke.yaml"
backup_job=$(k -n authentik create -f "$work/rendered/backup-smoke.yaml" -o name)
k -n authentik wait --for=condition=Complete "$backup_job" --timeout=150s
SMOKE_OBJECT=$(k -n authentik logs "$backup_job")
[[ "$SMOKE_OBJECT" =~ ^smoke/[0-9a-f-]{36}\.txt$ ]]
export SMOKE_OBJECT

yq '(.spec.template.spec.containers[0].env[] | select(.name == "SMOKE_OBJECT").value) = strenv(SMOKE_OBJECT)' \
  "$work/rendered/restore-smoke.yaml" > "$work/restore-smoke-run.yaml"
k -n authentik-restore create --dry-run=server -f "$work/restore-smoke-run.yaml"
restore_job=$(k -n authentik-restore create -f "$work/restore-smoke-run.yaml" -o name)
k -n authentik-restore wait --for=condition=Complete "$restore_job" --timeout=150s
k -n authentik-restore logs "$restore_job"

# Check recovery access with the designated Google Cloud custodian identity.
printf '%s' 'authentik backup WIF smoke check' > "$work/smoke-expected"
gcloud storage cat "gs://$AUTHENTIK_BACKUP_BUCKET/$SMOKE_OBJECT" | cmp -s "$work/smoke-expected" -

k -n authentik delete "$backup_job" --ignore-not-found
k -n authentik-restore delete "$restore_job" --ignore-not-found
k -n authentik delete serviceaccount authentik-db
k -n authentik-restore delete serviceaccount authentik-db-restore
```

Expect the writer to report a `smoke/` object path and the reader to report `Restore identity read succeeded and write was denied`. The custodian comparison should exit zero. The bucket lifecycle expires the smoke object after its retention period. On failure, inspect the exact Job and its logs, then delete only its Job and temporary service account after diagnosing the error. A failed STS exchange points to issuer, JWKS, subject or audience. A GCS permission error after STS points to bucket IAM or propagation. Rerun with a new Job so its unique smoke path does not collide with a retained object.

## Deploy PostgreSQL and enable archiving

Run from the repository root in `devenv shell` after LAB-7 and set `work` to a private staging directory. [install-operators.sh](install-operators.sh) installs CloudNativePG **1.30.2** and the Barman Cloud plugin **0.16.0** using release checksums and immutable operator images. The database image is PostgreSQL **17.12**, pinned in the Cluster manifests. [CloudNativePG 1.30.2 release](https://github.com/cloudnative-pg/cloudnative-pg/releases/tag/v1.30.2) · [PostgreSQL 17.12 release](https://www.postgresql.org/docs/17/release-17-12.html)

```bash
k() { kubectl --context sebalabs-kosmos-a "$@"; }
apply() { k apply --server-side --field-manager=kosmos-authentik "$@"; }
bash omni/authentik/install-operators.sh

# Render with the GCP_PROJECT, WIF_AUDIENCE and AUTHENTIK_BACKUP_BUCKET from LAB-7.
bash omni/authentik/render.sh "$work/database"
yq eval-all 'select(fileIndex == 0) * select(fileIndex == 1)' \
  omni/authentik/postgres.yaml "$work/database/cnpg-backup-patch.yaml" > "$work/postgres.yaml"

apply --dry-run=server -f omni/authentik/postgres-network.yaml -f "$work/database/object-store.yaml"
apply -f omni/authentik/postgres-network.yaml -f "$work/database/object-store.yaml"
apply --dry-run=server -f "$work/postgres.yaml"
apply -f "$work/postgres.yaml"
k -n authentik wait --for=condition=Ready cluster/authentik-db --timeout=360s
k -n authentik get pod,pvc -l cnpg.io/cluster=authentik-db -o wide
job=$(k -n authentik create -f omni/authentik/postgres-check.yaml -o name)
k -n authentik wait --for=condition=Complete "$job" --timeout=145s
k -n authentik logs "$job"
k -n authentik delete "$job"

k -n authentik wait --for=condition=ContinuousArchiving cluster/authentik-db --timeout=180s
apply --dry-run=server -f "$work/database/scheduled-backup.yaml"
apply -f "$work/database/scheduled-backup.yaml"
k -n authentik get backup
gcloud storage ls "gs://$AUTHENTIK_BACKUP_BUCKET/postgres/authentik-db/**"
```

Expect three Ready instances, three Bound `local-path-ssd` claims, and three distinct eligible SSD workers. The connection Job should report the `authentik` database and role, `UTF8`, a TLS connection, and a non-superuser session on the primary. The schedule requests an immediate base backup and daily backups at 03:20 in the operator's time zone. A healthy backup reaches `completed`. Confirm the base backup and WAL objects exist under `postgres/authentik-db/`.

Use these references for the Authentik server and worker. [Authentik PostgreSQL configuration](https://docs.goauthentik.io/install-config/configuration/#postgresql-settings)

| Setting | Value |
| --- | --- |
| Host and port | `authentik-db-rw.authentik.svc.cluster.local:5432` |
| Database | `authentik` |
| Credentials | Keys `username` and `password` in Secret `authentik/authentik-db-app` |
| TLS | Set `AUTHENTIK_POSTGRESQL__SSLMODE=verify-full` and point `AUTHENTIK_POSTGRESQL__SSLROOTCERT` at the mounted `ca.crt` key from Secret `authentik/authentik-db-ca`. Mount only `ca.crt`. |
| Pod access | Keep the `app.kubernetes.io/name=authentik` label on server and worker pods in `authentik`. The ingress policy also admits database replication and CNPG management traffic on their respective ports. |

CloudNativePG uses the Cluster name as its default Kubernetes service account and projects a token at `/projected/google-wif/token`. Barman copies that mount into its sidecars, uses its external-account configuration through `GOOGLE_APPLICATION_CREDENTIALS`, and refreshes the short-lived credential from the token. The backup writer and restore reader use different service accounts. Barman streams base backup data through the GCS XML multipart API. [Barman credentials](https://github.com/cloudnative-pg/barman-cloud/blob/v0.7.0/pkg/credentials/env.go) · [Barman volume injection](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/internal/cnpgi/operator/lifecycle.go) · [Cloud Storage XML IAM permissions](https://docs.cloud.google.com/storage/docs/access-control/iam-xml)

### Take an on-demand backup

Use the scheduled backup for routine coverage. For a new restore point before planned maintenance, create a named Backup and check the completed object and archived WAL. Initial archive checks can wait for activity or use a reviewed `pg_switch_wal()` on the current primary.

```bash
backup=$(k create -f - -o name <<'YAML'
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  generateName: authentik-db-manual-
  namespace: authentik
spec:
  cluster:
    name: authentik-db
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
YAML
)
k -n authentik wait --for=jsonpath='{.status.phase}'=completed "$backup" --timeout=300s
k -n authentik get "$backup" -o jsonpath='{.status.backupId}{"\n"}'
```

### Restore to an isolated database

Choose a completed Barman backup ID and an archived named PostgreSQL restore point. For a drill, commit a test row after the base backup and query it on the primary. Once the row is visible, create a named point with `pg_create_restore_point()`, switch WAL, and confirm that segment is in GCS. Set `BACKUP_ID` and `RESTORE_POINT` before rendering. [CloudNativePG recovery](https://cloudnative-pg.io/docs/1.30/recovery/)

```bash
export BACKUP_ID RESTORE_POINT
yq eval-all '
  (select(fileIndex == 0) * select(fileIndex == 1)) |
  .spec.bootstrap.recovery.recoveryTarget = {
    "backupID": strenv(BACKUP_ID), "targetName": strenv(RESTORE_POINT)
  }
' omni/authentik/postgres-restore.yaml "$work/database/cnpg-restore-patch.yaml" > "$work/restore.yaml"

apply --dry-run=server -f "$work/database/restore-object-store.yaml"
apply -f "$work/database/restore-object-store.yaml"
apply --dry-run=server -f "$work/restore.yaml"
apply -f "$work/restore.yaml"
k -n authentik-restore wait --for=condition=Ready cluster/authentik-db-restore --timeout=360s
```

Query the restored test rows at `authentik-db-restore-rw.authentik-restore.svc.cluster.local` with `verify-full`, credentials from `authentik-db-restore-app`, and `ca.crt` from `authentik-db-restore-ca`. Keep production routes and scheduled backups detached from the restore cluster. Discard the isolated cluster only after recording the restore evidence. The five-minute archive timeout targets roughly five minutes plus upload lag when the archiver is healthy. Recheck archival lag during the restore drill.

### Restore Authentik for a login check

1. Use a base backup taken after setup and before the recovery target. With the Google Cloud custodian account, verify the base directory contains `backup.info` and `data.tar.gz`, and verify the named point's WAL object. On a healthy primary, obtain the segment with `SELECT pg_walfile_name(pg_create_restore_point('unique_drill_name'))` and then run `SELECT pg_switch_wal()` before checking GCS. Record the backup ID, restore point, segment and UTC time. Run [the isolated database restore](#restore-to-an-isolated-database) using the read-only restore identity.
2. Obtain the chart and image pins for the selected database restore point from the repository revision used at that time. For the current drill, see [Preview and install](#preview-and-install). Prepare the restored application configuration and network policy as below before deploying the app.
3. Through an Omni-authenticated loopback port-forward, check the readiness endpoint and open the login screen. Use `ak shell` in the restored server with an explicit read-only transaction to verify the canonical Base URL, active administrator accounts, confirmed TOTP, the pilot role and dashboard grant, and the PostgreSQL TLS session. Record database Ready time, app Ready time, and the point through which WAL was recovered. Give the operator the isolated URL for a credentialed test. [Authentik backup and restore](https://docs.goauthentik.io/sys-mgmt/ops/backup-restore/)

```bash
# Use the pinned, checksum-verified chart at "$chart" and a private "$work".
set -euo pipefail
umask 077
restore=authentik-restore
k() { kubectl --context sebalabs-kosmos-a "$@"; }
test -z "$(k -n "$restore" get httproute,ingress,scheduledbackup -o name)"
test -z "$(k -n "$restore" get secret authentik-signing-key --ignore-not-found -o name)"
yq '.metadata.namespace = "authentik-restore" |
  (select(.kind == "NetworkPolicy").spec.podSelector.matchLabels."app.kubernetes.io/instance") = "authentik-restore" |
  (select(.kind == "NetworkPolicy").spec.egress[0].to[0].podSelector.matchLabels."cnpg.io/cluster") = "authentik-db-restore"' \
  omni/authentik/bootstrap-access.yaml > "$work/restore-access.yaml"
yq '(.global.env[] | select(.name == "AUTHENTIK_POSTGRESQL__HOST").value) = "authentik-db-restore-rw.authentik-restore.svc.cluster.local" |
  (.global.env[] | select(.valueFrom.secretKeyRef.name == "authentik-db-app").valueFrom.secretKeyRef.name) = "authentik-db-restore-app" |
  .global.volumes[0].secret.secretName = "authentik-db-restore-ca" |
  (.global.env[] | select(.name == "AUTHENTIK_WEB__BASE_URL").value) = "http://localhost:19100" |
  (.global.env[] | select(.name == "AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS").value) = "127.0.0.1/32,::1/128" |
  .worker.enabled = false' omni/authentik/values.yaml > "$work/restore-values.yaml"
k apply --server-side --field-manager=kosmos-authentik --dry-run=server -f "$work/restore-access.yaml"
k apply --server-side --field-manager=kosmos-authentik -f "$work/restore-access.yaml"

escrow="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Backups/Authentik/kosmos-a-authentik-signing-key.sops.json"
(
  key=$(mktemp "$work/restore-key.XXXXXX")
  trap 'rm -f -- "$key"' EXIT
  sops decrypt --input-type json --output-type binary "$escrow" > "$key"
  test -s "$key"
  k -n "$restore" create secret generic authentik-signing-key --from-file="AUTHENTIK_SECRET_KEY=$key" -o name
)
helm --kube-context sebalabs-kosmos-a -n "$restore" upgrade --install authentik-restore "$chart" \
  -f "$work/restore-values.yaml" --dry-run=server --hide-secret > "$work/restore-preview.txt"
helm --kube-context sebalabs-kosmos-a -n "$restore" upgrade --install authentik-restore "$chart" \
  -f "$work/restore-values.yaml" --wait --timeout 5m
k -n "$restore" port-forward --address 127.0.0.1 svc/authentik-restore-server 19100:80
```

Use `http://127.0.0.1:19100/` in a private window and use TOTP for the login from the loopback origin. The clone runs without a worker and has app egress only to its restored PostgreSQL instance and cluster DNS. Use the login form, then open the Admin interface and sign out. Close the port-forward afterward. When the operator confirms the result, uninstall the `authentik-restore` Helm release and delete the drill's signing Secret, runtime ServiceAccount and private-bootstrap NetworkPolicy from `authentik-restore`. Follow the [disposable volume cleanup](#failover-and-node-affine-volumes) for that restore cluster and verify the retained production claims are present.

### Failover and node-affine volumes

CNPG promotes an eligible replica after primary failure and moves the `-rw` endpoint to it. The replicas use asynchronous streaming, so recent commits can be lost before a standby receives them. Check the lease holder, service endpoints, and replica streaming before taking further action. [CloudNativePG automated failover](https://cloudnative-pg.io/docs/1.30/failover/)

```bash
k -n authentik get cluster authentik-db
k -n authentik get lease authentik-db
k -n authentik get endpointslice -l kubernetes.io/service-name=authentik-db-rw
k -n authentik get pod,pvc -l cnpg.io/cluster=authentik-db -o wide
```

Each local PV stays tied to its SSD worker. Preserve retained PVs during diagnosis, and check their node affinity and claim UID before manipulating them. For permanent worker loss, verify a healthy primary, an up-to-date replica, a restorable off-cluster backup, and capacity on another eligible worker before replacing the failed instance and its claim. If the cluster has no reliable primary or replica, bootstrap isolated recovery from GCS and verify the database before redirecting applications. Use a separate archive path or Barman server name when starting a replacement writer so it cannot overwrite the source archive.

For a disposable restore, verify the exact PVC and PV belong to `authentik-restore/authentik-db-restore`. Set reclaim policy to `Delete` on that test PV before deleting the restore Cluster. Confirm the claim, PV, and backing directory are gone. Keep the restore namespace and ADC Secret for subsequent drills.

## Rollback

If the signing-key reference was changed, render the last verified numeric pin into a fresh output directory and reapply its `signing-key.yaml`. Wait for ESO to converge before restarting consumers. To unwind the initial ESO setup, run the following after confirming there are no other users of the store. The orphaned workload Secret stays in place for recovery.

```bash
k -n authentik delete externalsecret authentik-signing-key
k delete -f "$work/rendered/secret-store.yaml"
```

Remove the federated ESO IAM binding and its provider subject only after no consumer depends on syncing.

If backup activation fails before PostgreSQL is installed, remove the test Jobs and temporary accounts, then remove the ADC configuration. Keep the bucket, objects, Cloud custodian access, signing-key versions and escrow. To unwind a running backup integration, suspend the ScheduledBackup, preserve a verified restore point, and migrate to a verified replacement archive destination before revoking writer access. Do not point an unrelated cluster at the existing Barman server path. Review any IAM rollback in the existing Tofu state so unrelated provider subjects remain active.

### Roll back after a schema-changing release

1. Withdraw the Authentik HTTPRoute and its Gateway ingress policy as described under [Private HTTPS edge](#private-https-edge). Pause application changes and scale both Authentik Deployments to zero to stop writes. Record the deployed versions, PostgreSQL timeline, and the current base backup and WAL inventory. Preserve the current database, retained PVCs, and both the pre-change and subsequent backups.
2. Select the verified point immediately before the migration and restore it to a separate CloudNativePG Cluster. Start the last compatible pinned Authentik image with the escrowed signing key. Verify the restored schema and login over the isolated path before cutover. A Helm downgrade alone does not revert a PostgreSQL schema change.
3. Promote the verified recovery database through the reviewed production deployment changes. Update the PostgreSQL host, app Secret and CA together, with hostname verification. Set up the replacement writer identity and a separate archive path before resuming service. Verify archiving and a fresh off-cluster base backup, then check readiness, the login path, and Gateway source restrictions before reattaching the Authentik route. Retain the prior cluster's backups and PVCs for investigation and until recovery is accepted.

## Private HTTPS edge

The Authentik origin is `https://sso.jseba-auth.dev`. The private IPv4 VIP is `172.16.80.17` and admits `172.16.8.29/32` through the shared Cilium class. The router's production dnsmasq inventory owns the private A record. Cloudflare delegates `_acme-challenge.sso.jseba-auth.dev` to `_acme-challenge.authentik-sso.apps.jseba.dev` for cert-manager. The exact router DNS forwarding rule lets local resolvers see that delegation. [Gateway ownership and apply workflow](../workload-endpoints/README.md) · [Router DNS inventory](../../ansible/host_vars/router.yml)

1. Apply the shared [Cloud DNS admission policies](../workload-endpoints/https/cloud-dns-policy.yaml), then [Authentik's issuers](edge/issuers.yaml). Apply [the staging Certificate](edge/certificate-staging.yaml) and confirm `Ready` before applying [the production Certificate](edge/certificate.yaml).
2. After `workload-gateway/authentik-tls` is ready, apply [the HTTPS listener](edge/gateway-listener.yaml) with server-side apply and `--field-manager=authentik-https`. The listener permits routes from the `authentik` namespace. Apply [the temporary check](edge/smoke.yaml) for edge validation during the pilot. On the permitted workstation, check `https://sso.jseba-auth.dev/health` with normal TLS verification. On initial activation, pass `--resolve sso.jseba-auth.dev:443:172.16.80.17` before publishing the router record, then repeat through normal DNS. Delete the temporary HTTPRoute, Service, Deployment and CiliumNetworkPolicy after validation.
3. After the operator completes [LAB-12](../../.scratch/authentik/issues/08-operator-bootstrap-admin.md), verify `AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS` in [values.yaml](values.yaml) includes loopback and the cluster pod CIDR (`10.244.0.0/16`), which covers Cilium's reserved `ingress` endpoints and `CiliumInternalIP` addresses across all nodes without per-node `/32` pins. [bootstrap-access.yaml](bootstrap-access.yaml) (default-deny ingress) and [the application ingress policy](edge/application-route.yaml) (admitting only Cilium's eBPF `fromEntities: [ingress]` identity to TCP/9000) form the security boundary ensuring only Cilium's Envoy proxy can reach Authentik over the pod network. Upgrade the pinned Helm release, wait for both workloads to become Ready, and apply [the application ingress policy and HTTPRoute](edge/application-route.yaml) using server-side apply. The route uses `authentik-server:80`, listener `authentik-https`, and hostname `sso.jseba-auth.dev`. From the approved source, verify in the Authentik server logs that a request with forged forwarded headers arrives with the workstation IP, canonical host and HTTPS scheme. [Authentik reverse proxy requirements](https://docs.goauthentik.io/install-config/reverse-proxy/)

To withdraw the application, delete `httproute/authentik` and `ciliumnetworkpolicy/authentik-gateway-ingress` in the `authentik` namespace. Verify the listener has zero attached routes and use the Omni loopback forward for recovery. To revert the trusted proxy update, use the previous Authentik Helm revision.

For full edge rollback, withdraw the private A record and remove only `authentik-https` from the shared Gateway. If restoring the prior shared pilot access, change its class source range back to `172.16.228.2/32` and verify the generated Service converges. Remove the Authentik Certificates and Issuers and their exact admission entries after withdrawing the listener. Leave the DNS-01 delegation and exact router forwarding in place for subsequent Authentik issuance, or remove both when retiring the edge. The router's LAB-10 configuration backup is `/var/backups/authentik-lab10.27Sg1r/dnsmasq.conf.original`. Revert the inventory and validate dnsmasq before restarting it. [LAB-10 verification](../../.scratch/authentik/issues/06-prepare-https-edge.md)

## Monitoring

Josh owns the Authentik HTTPS readiness and served certificate checks. Josh also owns the PostgreSQL backup and WAL alerts as the Google Cloud custodian (`josh_gcp@jseba.dev`). Review the rules in Prometheus and firing alerts in Alertmanager through the [monitoring runbook](../monitoring/README.md#notification-routing). The live Alertmanager receiver is `null`, which discards notifications. Operators can view alerts in the stack, and external delivery needs a configured receiver.

```bash
k() { kubectl --context sebalabs-kosmos-a "$@"; }
k apply --server-side --field-manager=kosmos-authentik --dry-run=server -k omni/authentik/monitoring
k apply --server-side --field-manager=kosmos-authentik -k omni/authentik/monitoring
k -n monitoring get cronjob authentik-https-check
job=$(k -n monitoring get jobs -o json | jq -er '
  [.items[] | select(any(.metadata.ownerReferences[]?; .name == "authentik-https-check"))]
  | max_by(.metadata.creationTimestamp).metadata.name')
k -n monitoring logs "job/$job"
```

- The CronJob checks the served certificate chain and hostname, flags less than seven days of validity, and requires HTTP 200 from Authentik's PostgreSQL-backed readiness endpoint every five minutes. It dials the Gateway ClusterIP with the real SNI and HTTP host. From `172.16.8.29`, separately verify private DNS and the VIP with `curl -fsS https://sso.jseba-auth.dev/-/health/ready/`. For synthetic failure, inspect the latest check Job for certificate, HTTP or scheduling errors and check the Gateway listener and backend.
- Confirm three healthy `up{job="authentik/authentik-postgres"}` targets and a recent `barman_cloud_cloudnative_pg_io_last_available_backup_timestamp`. Use the Barman plugin timestamp for the off-cluster catalog. A newer backup failure, no available backup within 26 hours, missing backup metrics, or stalled WAL archiving generates an alert.
- To investigate a backup alert, inspect `Backup/authentik-*` in the `authentik` namespace, the `authentik-daily` schedule, and the current primary's Barman sidecar logs. Verify the bucket objects with the custodian, and verify a replacement backup before treating a failure as resolved. For a WAL alert, inspect `pg_stat_archiver` and use the [isolation procedure](#restore-to-an-isolated-database) to validate a recoverable point.

## Private bootstrap

The release uses Authentik chart and application version `2026.11.0`. The same image digest runs the server and worker. The [Helm values](values.yaml) consume the ESO signing key and CNPG credentials by reference, with `verify-full` against `authentik-db-rw.authentik.svc.cluster.local`. The CA volume projects only `ca.crt`. The [bootstrap access policy](bootstrap-access.yaml) denies pod ingress and allows pod egress to PostgreSQL and cluster DNS. The runtime service account has no role bindings and no mounted token. The server uses a ClusterIP Service, and the setup flow is reached through an Omni-authenticated loopback port-forward. [Release notes](https://docs.goauthentik.io/releases/2026.11/) · [Authentik on CNPG](https://docs.goauthentik.io/install-config/cloudnative-pg/)

### Preview and install

Run from the repository root in the project shell. Confirm the CNPG cluster and signing ExternalSecret are Ready and the Authentik Gateway listener has zero attached routes.

```bash
set -euo pipefail
k() { kubectl --context sebalabs-kosmos-a "$@"; }
umask 077
work=$(mktemp -d)
chart="$work/authentik-2026.11.0.tgz"
values=omni/authentik/values.yaml
helm pull --repo https://charts.goauthentik.io authentik --version 2026.11.0 --destination "$work"
printf '7717d892931d6fa94026e5b175efdfed37c502a5edacd9854d503eb0326ef360  %s\n' "$chart" | shasum -a 256 -c -
helm lint "$chart" -f "$values"
helm template authentik "$chart" --namespace authentik -f "$values" > "$work/rendered.yaml"
k apply --server-side --dry-run=server -f omni/authentik/bootstrap-access.yaml -f "$work/rendered.yaml"
helm --kube-context sebalabs-kosmos-a upgrade --install authentik "$chart" \
  --namespace authentik -f "$values" --dry-run=server --hide-secret
k apply --server-side -f omni/authentik/bootstrap-access.yaml
helm --kube-context sebalabs-kosmos-a upgrade --install authentik "$chart" \
  --namespace authentik -f "$values" --wait --timeout 8m
k -n authentik rollout status deployment/authentik-server --timeout=90s
k -n authentik rollout status deployment/authentik-worker --timeout=90s
k -n authentik exec deployment/authentik-worker -c worker -- ak healthcheck
```

### Operator setup and recovery

In a private terminal, start the forward using your own Omni session. Keep the address bound to loopback.

```bash
kubectl --context sebalabs-kosmos-a -n authentik port-forward \
  --address 127.0.0.1 service/authentik-server 9000:80
```

Open `http://127.0.0.1:9000/setup`. The root redirects to this page. Once the worker has imported the setup blueprint, `/setup` starts the setup session and redirects to `/if/flow/initial-setup/`. Replace the prefilled `http://127.0.0.1:9000` in the Base URL field with `https://sso.jseba-auth.dev`. Authentik seeded the canonical value in the database from `AUTHENTIK_WEB__BASE_URL` at startup. The form saves the entered value, and the persisted setting takes precedence on later starts. Keep the initial admin password in the operator's private store and close the port-forward with `Ctrl-C` when finished. [System settings](https://docs.goauthentik.io/sys-mgmt/settings/) · [First steps](https://docs.goauthentik.io/install-config/first-steps/)

If `/setup` returns HTTP 503, check worker health and the setup blueprint import, then retry `/setup`. Check both rollouts and `/-/health/ready/` over the forward for server errors. If setup left the local administrator inaccessible, the operator can run `ak changepassword akadmin` interactively in `deployment/authentik-server` with `kubectl exec -it` in namespace `authentik`, then return through the private forward. Authentik's worker also supports time-limited recovery links once the operator has a local account. Use only the recovery URL path and query with the loopback origin during private bootstrap. Keep recovery links private. [Authentik login recovery](https://docs.goauthentik.io/troubleshooting/login/)

To stop the release, close the forward and uninstall the Helm release in `authentik`. Keep CNPG, ESO and the backup catalog. Take a verified database backup before attempting a schema rollback or starting over after administrator setup.
