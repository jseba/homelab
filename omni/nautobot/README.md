# Nautobot secret delivery, PostgreSQL backups, and private HTTPS plan

`LAB-65` prepares the Google Cloud resources, Kubernetes secret and backup manifests, and private HTTPS hostname plan for Nautobot on `kosmos-a`. The operator and Google Cloud custodian activate and approve them in [LAB-66](https://linear.app/sebalabs/issue/LAB-66/activate-nautobot-cloud-secrets-backup-access-and-private-hostname). Provision the dedicated CloudNativePG cluster and enable archiving in [LAB-67](https://linear.app/sebalabs/issue/LAB-67/deploy-dedicated-cnpg-postgresql-17-cluster-and-verify-off-cluster) only after the secret delivery and bucket access checks pass, and deploy Nautobot and the approved HTTPS edge in [LAB-68](https://linear.app/sebalabs/issue/LAB-68/deploy-pinned-nautobot-3x-stack-on-kosmos-a-with-private-https).

| Resource | Name or permission |
| --- | --- |
| Secret Manager container | `kosmos-a-nautobot-secret-key` |
| ESO identity | `nautobot/eso-gcpsm`, with `roles/secretmanager.secretAccessor` on that single secret |
| Kubernetes destination | `nautobot/nautobot-secret-key`, key `NAUTOBOT_SECRET_KEY` |
| Backup destination | `gs://kosmos-a-nautobot-backups-<project-number>/postgres`, with Barman server name `nautobot-db` |
| Backup writer | `nautobot/nautobot-db` (`kosmosNautobotBackupWriter`), with bucket metadata, object list, read, create and delete, and multipart upload create and abort |
| Restore reader | `nautobot-restore/nautobot-db-restore` (`kosmosNautobotBackupReader`), with bucket metadata and object list and read |
| Google Cloud custodian | Explicit user or group (`var.nautobot_custodian_member`) with backup reader permissions and secret-key version publish and read |

The backup bucket mirrors `tofu/gcp/authentik.tf`: uniform bucket-level access, enforced public access prevention, Google Cloud encryption at rest, an unlocked seven-day (`604800`s) minimum object age retention policy (below Barman's 30-day recovery window), object versioning so Barman can replace `backup.info` while keeping superseded generations under retention, and seven-day soft delete. Lifecycle rules expire `smoke/` probe objects at eight days and delete noncurrent/archived generations eight days after replacement or deletion.

## Review and activate Google Cloud (`LAB-66`)

Run from the repository root in `devenv shell` on an encrypted operator workstation. Use the existing KMS-encrypted local state and foundation inputs for `tofu/gcp`. Confirm the Kubernetes OIDC issuer and JWKS still match the live `kosmos-a` cluster. Keep shell tracing disabled and work in a private temporary directory.

```bash
set -euo pipefail
set +x
umask 077
k() { kubectl --context sebalabs-kosmos-a "$@"; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

GCP_PROJECT=$(jq -er '.project_id' omni/bootstrap-secrets.json)
export GCP_PROJECT
# Set this to the approved custodian. Supply the existing foundation inputs (including
# TF_VAR_state_kms_key, TF_VAR_omni_operator_member, and TF_VAR_authentik_custodian_member) as usual.
export TF_VAR_nautobot_custodian_member='user:operator@example.com'
test -s tofu/gcp/terraform.tfstate
tofu -chdir=tofu/gcp init -lockfile=readonly
tofu -chdir=tofu/gcp plan -out="$work/nautobot.tfplan"
tofu -chdir=tofu/gcp show -no-color "$work/nautobot.tfplan"
```

Review the saved plan before applying:

- `google_iam_workload_identity_pool_provider.kubernetes` adds only the three exact Kubernetes subjects (`system:serviceaccount:nautobot:eso-gcpsm`, `system:serviceaccount:nautobot:nautobot-db`, and `system:serviceaccount:nautobot-restore:nautobot-db-restore`) while preserving all nine existing `openbao`, `piraeus-datastore`, `cert-manager`, `workload-gateway`, and `authentik` subjects.
- New resources are limited to `google_secret_manager_secret.nautobot_secret_key` (with three single-secret IAM bindings), `google_storage_bucket.nautobot_backups`, custom roles `kosmosNautobotBackupWriter` and `kosmosNautobotBackupReader`, and three single-bucket IAM bindings.
- Existing resources and unrelated IAM bindings must show zero destructive changes or drift. Investigate any unexpected drift before applying.

```bash
# Apply the reviewed plan in LAB-66.
tofu -chdir=tofu/gcp apply "$work/nautobot.tfplan"
WIF_AUDIENCE=$(tofu -chdir=tofu/gcp output -raw wif_audience)
NAUTOBOT_BACKUP_BUCKET=$(tofu -chdir=tofu/gcp output -raw nautobot_backups_bucket)
export WIF_AUDIENCE NAUTOBOT_BACKUP_BUCKET
nautobot_secret=$(tofu -chdir=tofu/gcp output -raw nautobot_secret_key_secret)
gcloud secrets get-iam-policy "$nautobot_secret" --project="$GCP_PROJECT"
gcloud storage buckets describe "gs://$NAUTOBOT_BACKUP_BUCKET"
gcloud storage buckets get-iam-policy "gs://$NAUTOBOT_BACKUP_BUCKET"
```

Verify the IAM members and roles against the summary table above, and verify `publicAccessPrevention: enforced`, `uniformBucketLevelAccess`, `versioning`, `retentionPolicy`, and `softDeletePolicy` in the bucket description. If Cloud Storage rejects a newly created custom IAM role immediately after creation due to IAM propagation lag, allow propagation, replan from the updated encrypted state, confirm only the remaining approved bucket bindings remain in the plan, and apply.

## Escrow and publish `NAUTOBOT_SECRET_KEY` (`LAB-66`)

If `kosmos-a-nautobot-secret-key` already has a verified published key, verify its existing escrow copy and reuse the recorded numeric version. Otherwise, verify the Secret Manager container has no versions and that the escrow file does not already exist. The approved escrow path is `Backups/Nautobot/kosmos-a-nautobot-secret-key.sops.json` in iCloud Drive, encrypted with `.sops.yaml` age recipients (retaining an independently accessible offline/recovery age identity).

```bash
unset SOPS_AGE_RECIPIENTS SOPS_KMS_ARN SOPS_PGP_FP SOPS_GCP_KMS_IDS SOPS_AZURE_KEYVAULT_URLS
export SOPS_AGE_KEY_CMD='age-plugin-yubikey --identity'
escrow_dir="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Backups/Nautobot"
mkdir -p "$escrow_dir"
escrow="$escrow_dir/kosmos-a-nautobot-secret-key.sops.json"
test ! -e "$escrow"
openssl rand -hex 64 | tr -d '\n' > "$work/nautobot.key"
test "$(wc -c < "$work/nautobot.key")" -eq 128
sops --config .sops.yaml encrypt --filename-override nautobot-secret-key.sops.json \
  --input-type binary --output-type json "$work/nautobot.key" > "$work/escrow.sops.json"
(set -o noclobber; cat "$work/escrow.sops.json" > "$escrow")
sops decrypt --input-type json --output-type binary "$escrow" > "$work/escrow-readback.key"
cmp -s "$work/nautobot.key" "$work/escrow-readback.key"

# Confirm iCloud Drive has uploaded the encrypted escrow copy before publishing.
# Publish and read back using the approved custodian identity.
version_name=$(gcloud secrets versions add "$nautobot_secret" --project="$GCP_PROJECT" \
  --data-file="$work/nautobot.key" --format='value(name)')
export NAUTOBOT_SECRET_VERSION=${version_name##*/}
[[ "$NAUTOBOT_SECRET_VERSION" =~ ^[1-9][0-9]*$ ]]
gcloud secrets versions access "$NAUTOBOT_SECRET_VERSION" --project="$GCP_PROJECT" \
  --secret="$nautobot_secret" --out-file="$work/gsm-readback.key"
cmp -s "$work/nautobot.key" "$work/gsm-readback.key"
```

Record the numeric version, escrow path, and custodian in the recovery inventory. Never commit plaintext keys, readbacks, or SOPS escrow copies of `NAUTOBOT_SECRET_KEY` to Git, and never reference `latest` in ESO manifests. Keep plaintext files solely in `$work` so the exit trap removes them after verification.

## Confirm secret-key delivery and ESO authorization boundaries (`LAB-66`)

Render the Kubernetes manifests into a fresh directory inside `$work`, apply the reviewed namespaces, `SecretStore`, and pinned `ExternalSecret`, and verify both Kubernetes TokenRequest RBAC boundaries and Google Secret Manager cross-secret isolation:

```bash
bash omni/nautobot/render.sh "$work/rendered"
k apply --server-side --dry-run=server -f omni/nautobot/namespaces.yaml
k apply --server-side -f omni/nautobot/namespaces.yaml
k -n nautobot get secret nautobot-secret-key --ignore-not-found -o name
# If a target Secret already exists, inspect ownership before proceeding.
k apply --server-side --dry-run=server -f "$work/rendered/secret-store.yaml" \
  -f "$work/rendered/secret-key.yaml"
k apply --server-side -f "$work/rendered/secret-store.yaml" \
  -f "$work/rendered/secret-key.yaml"

# Verify ESO may mint tokens for nautobot/eso-gcpsm (true) and not nautobot/nautobot-db (false).
for account in eso-gcpsm nautobot-db; do
  jq -n --arg account "$account" '{
    apiVersion: "authorization.k8s.io/v1",
    kind: "SubjectAccessReview",
    spec: {
      user: "system:serviceaccount:external-secrets:external-secrets",
      groups: ["system:serviceaccounts", "system:serviceaccounts:external-secrets", "system:authenticated"],
      resourceAttributes: {
        namespace: "nautobot", verb: "create", resource: "serviceaccounts",
        subresource: "token", name: $account
      }
    }
  }' | k create -f - -o json | jq '{account: .spec.resourceAttributes.name, allowed: .status.allowed}'
done

k -n nautobot wait --for=condition=Ready secretstore/eso-gcpsm --timeout=120s
k -n nautobot wait --for=condition=Ready externalsecret/nautobot-secret-key --timeout=120s
k -n nautobot get externalsecret nautobot-secret-key
test "$(k -n nautobot get secret nautobot-secret-key \
  -o go-template='{{if index .data "NAUTOBOT_SECRET_KEY"}}present{{end}}')" = present

# Confirm nautobot/eso-gcpsm cannot read an unrelated Secret Manager secret.
k apply --server-side -f - <<'YAML'
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: eso-gcpsm-negative-check
  namespace: nautobot
spec:
  refreshInterval: 1h
  secretStoreRef:
    kind: SecretStore
    name: eso-gcpsm
  target:
    name: eso-gcpsm-negative-check
  data:
    - secretKey: denied
      remoteRef:
        key: kosmos-a-authentik-signing-key
        version: "1"
        decodingStrategy: None
YAML
sleep 5
k -n nautobot describe externalsecret eso-gcpsm-negative-check | grep -E 'SecretSyncedError|PermissionDenied'
test -z "$(k -n nautobot get secret eso-gcpsm-negative-check --ignore-not-found -o name)"
k -n nautobot delete externalsecret eso-gcpsm-negative-check
```

Expect `allowed: true` for `eso-gcpsm` and `allowed: false` for `nautobot-db`, `SecretSynced` on `externalsecret/nautobot-secret-key`, zero secret bytes printed to stdout, and `PermissionDenied` with no target `Secret` created on the disposable cross-secret check.

## Prove bucket access before installing PostgreSQL (`LAB-66`)

The rendered `backup-adc.yaml` and `restore-adc.yaml` Secrets contain only public `external_account` WIF configuration referencing the rotating projected JWT at `/projected/google-wif/token`—no static GCP service-account keys exist. The bucket smoke checks can also run before `NAUTOBOT_SECRET_KEY` publication (when `NAUTOBOT_SECRET_VERSION` is unset, `render.sh` omits `secret-key.yaml`).

```bash
k apply --server-side --dry-run=server -f "$work/rendered/backup-adc.yaml" -f "$work/rendered/restore-adc.yaml"
k apply --server-side -f "$work/rendered/backup-adc.yaml" -f "$work/rendered/restore-adc.yaml"

# Create temporary ServiceAccounts before CNPG owns these names in LAB-67.
k -n nautobot create serviceaccount nautobot-db
k -n nautobot-restore create serviceaccount nautobot-db-restore
k -n nautobot create --dry-run=server -f "$work/rendered/backup-smoke.yaml"
backup_job=$(k -n nautobot create -f "$work/rendered/backup-smoke.yaml" -o name)
k -n nautobot wait --for=condition=Complete "$backup_job" --timeout=150s
SMOKE_OBJECT=$(k -n nautobot logs "$backup_job")
[[ "$SMOKE_OBJECT" =~ ^smoke/[0-9a-f-]{36}\.txt$ ]]
export SMOKE_OBJECT

yq '(.spec.template.spec.containers[0].env[] | select(.name == "SMOKE_OBJECT").value) = strenv(SMOKE_OBJECT)' \
  "$work/rendered/restore-smoke.yaml" > "$work/restore-smoke-run.yaml"
k -n nautobot-restore create --dry-run=server -f "$work/restore-smoke-run.yaml"
restore_job=$(k -n nautobot-restore create -f "$work/restore-smoke-run.yaml" -o name)
k -n nautobot-restore wait --for=condition=Complete "$restore_job" --timeout=150s
k -n nautobot-restore logs "$restore_job"

# Confirm independent off-cluster read access with the custodian identity.
printf '%s' 'nautobot backup WIF smoke check' > "$work/smoke-expected"
gcloud storage cat "gs://$NAUTOBOT_BACKUP_BUCKET/$SMOKE_OBJECT" | cmp -s "$work/smoke-expected" -

# Clean up smoke Jobs and temporary ServiceAccounts before LAB-67 deploys CNPG.
k -n nautobot delete "$backup_job" --ignore-not-found
k -n nautobot-restore delete "$restore_job" --ignore-not-found
k -n nautobot delete serviceaccount nautobot-db
k -n nautobot-restore delete serviceaccount nautobot-db-restore
```

Expect `backup_job` to print `smoke/<pod-uid>.txt`, `restore_job` to print `Restore identity read succeeded and write was denied`, and the custodian byte comparison to exit `0`. The bucket lifecycle policy deletes `smoke/` objects after the retention period expires. Keep the `nautobot` and `nautobot-restore` namespaces and both `nautobot-backup-adc` Secrets in place for `LAB-67`, where `render.sh` also supplies `object-store.yaml`, `restore-object-store.yaml`, `scheduled-backup.yaml` (`03:40` daily, staggered 20 minutes after `authentik-daily`), `cnpg-backup-patch.yaml`, and `cnpg-restore-patch.yaml`.

### Unwind or re-pin before `LAB-67`

- To change the pinned `NAUTOBOT_SECRET_KEY` version, re-run `omni/nautobot/render.sh` into a fresh output directory with the verified numeric `NAUTOBOT_SECRET_VERSION` and reapply `secret-key.yaml`.
- To unwind ESO delivery before workloads depend on it, delete `externalsecret/nautobot-secret-key` and `$work/rendered/secret-store.yaml` (the `Orphan`/`Retain` target Secret remains untouched unless explicitly deleted).
- If a smoke check fails before CNPG is installed, inspect the failed Job's pod logs first (STS failures point to OIDC issuer, JWKS, subject, or audience; GCS `403` errors after STS exchange point to bucket IAM or custom-role propagation), then delete only the smoke Jobs and temporary `ServiceAccount`s. Preserve the bucket, Secret Manager versions, escrow copy, and existing WIF provider subjects.

## Deploy PostgreSQL and enable archiving (`LAB-67`)

Run from the repository root in `devenv shell` after `LAB-66` with `work` set to a private temporary directory (`umask 077`). Reuse the existing digest-pinned CloudNativePG **1.30.2** and Barman Cloud **0.16.0** operators in `cnpg-system` (only run [omni/authentik/install-operators.sh](../authentik/install-operators.sh) on a cold cluster rebuild when `cnpg-system` is absent). The database image is PostgreSQL **17.12** (`ghcr.io/cloudnative-pg/postgresql:17.12-standard-trixie@sha256:034bc0737e924b25221dacf499905f5775f4a5bcfc97e39558180bfad345b758`), scheduled across three distinct `local-path-ssd` workers via `required` pod anti-affinity.

```bash
k() { kubectl --context sebalabs-kosmos-a "$@"; }
apply() { k apply --server-side --field-manager=kosmos-nautobot "$@"; }

# Render with the GCP_PROJECT, WIF_AUDIENCE, and NAUTOBOT_BACKUP_BUCKET from LAB-66.
bash omni/nautobot/render.sh "$work/database"
yq eval-all 'select(fileIndex == 0) * select(fileIndex == 1)' \
  omni/nautobot/postgres.yaml "$work/database/cnpg-backup-patch.yaml" > "$work/postgres.yaml"

apply --dry-run=server -f omni/nautobot/postgres-network.yaml -f "$work/database/object-store.yaml"
apply -f omni/nautobot/postgres-network.yaml -f "$work/database/object-store.yaml"
apply --dry-run=server -f "$work/postgres.yaml"
apply -f "$work/postgres.yaml"
k -n nautobot wait --for=condition=Ready cluster/nautobot-db --timeout=360s
k -n nautobot get pod,pvc -l cnpg.io/cluster=nautobot-db -o wide

job=$(k -n nautobot create -f omni/nautobot/postgres-check.yaml -o name)
k -n nautobot wait --for=condition=Complete "$job" --timeout=145s
k -n nautobot logs "$job"
k -n nautobot delete "$job"

k -n nautobot wait --for=condition=ContinuousArchiving cluster/nautobot-db --timeout=180s
apply --dry-run=server -f "$work/database/scheduled-backup.yaml"
apply -f "$work/database/scheduled-backup.yaml"
k -n nautobot get backup
gcloud storage ls "gs://$NAUTOBOT_BACKUP_BUCKET/postgres/nautobot-db/**"
```

Expect three `Ready` instances, three `Bound` `local-path-ssd` claims on three distinct eligible SSD workers, and `nautobot|nautobot|UTF8|t|TLSv1.3|f|f` from `postgres-check.yaml` (`nautobot` database and role, `UTF8`, TLS `verify-full` with `ca.crt` from `nautobot/nautobot-db-ca`, non-superuser, primary). `ScheduledBackup/nautobot-daily` triggers an immediate initial base backup (`immediate: true`) and daily backups at `03:40` (staggered 20 minutes after `authentik-daily`), archiving base backups and WAL segments under `gs://$NAUTOBOT_BACKUP_BUCKET/postgres/nautobot-db/`.

Use these connection references in `LAB-68` for Nautobot web, Celery worker, and Celery beat pods:

| Setting | Value |
| --- | --- |
| Host and port | `nautobot-db-rw.nautobot.svc.cluster.local:5432` |
| Database | `nautobot` |
| Credentials | Keys `username` and `password` in Secret `nautobot/nautobot-db-app` |
| TLS | Enforce `sslmode=verify-full` and mount **only** `ca.crt` from Secret `nautobot/nautobot-db-ca` |
| Pod access | Label Nautobot web/worker/beat pods `app.kubernetes.io/name: nautobot` in `nautobot`. `postgres-network.yaml` restricts TCP `5432` strictly to `app.kubernetes.io/name: nautobot` and `cnpg.io/cluster: nautobot-db` replication, TCP `8000` to `cnpg-system`, and TCP `9187` on `cnpg.io/podRole: instance` pods to Prometheus (`monitoring` / `prometheus: prometheus-stack-prometheus`). |

### Take an on-demand backup

```bash
backup=$(k create -f - -o name <<'YAML'
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  generateName: nautobot-db-manual-
  namespace: nautobot
spec:
  cluster:
    name: nautobot-db
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
YAML
)
k -n nautobot wait --for=jsonpath='{.status.phase}'=completed "$backup" --timeout=300s
k -n nautobot get "$backup" -o jsonpath='{.status.backupId}{"\n"}'
```

### Restore to an isolated database (`nautobot-restore`)

Select a completed Barman `backupId` and an archived named PostgreSQL restore point. For a PITR drill, commit a marker row on the primary after the base backup completes, create a named restore point via `SELECT pg_walfile_name(pg_create_restore_point('nautobot_pitr_drill'))`, switch WAL with `SELECT pg_switch_wal()`, and confirm the WAL segment is present in `gs://$NAUTOBOT_BACKUP_BUCKET/postgres/nautobot-db/wals/` before restoring:

```bash
export BACKUP_ID RESTORE_POINT
yq eval-all '
  (select(fileIndex == 0) * select(fileIndex == 1)) |
  .spec.bootstrap.recovery.recoveryTarget = {
    "backupID": strenv(BACKUP_ID), "targetName": strenv(RESTORE_POINT)
  }
' omni/nautobot/postgres-restore.yaml "$work/database/cnpg-restore-patch.yaml" > "$work/restore.yaml"

apply --dry-run=server -f "$work/database/restore-object-store.yaml"
apply -f "$work/database/restore-object-store.yaml"
apply --dry-run=server -f "$work/restore.yaml"
apply -f "$work/restore.yaml"
k -n nautobot-restore wait --for=condition=Ready cluster/nautobot-db-restore --timeout=360s
```

Verify the recovered data against `nautobot-db-restore-rw.nautobot-restore.svc.cluster.local:5432` using `verify-full`, credentials from `nautobot-db-restore-app`, and `ca.crt` from `nautobot-db-restore-ca` (from a Job labeled `app.kubernetes.io/name: nautobot` in `nautobot-restore`). Keep production routes and `ScheduledBackup`s detached from `nautobot-restore`.

### Failover and disposable restore volume cleanup

Check primary lease, service endpoints, and node-affine PVC placement with:

```bash
k -n nautobot get cluster,lease nautobot-db
k -n nautobot get endpointslice -l kubernetes.io/service-name=nautobot-db-rw
k -n nautobot get pod,pvc -l cnpg.io/cluster=nautobot-db -o wide
```

Each `local-path-ssd` PV has `Retain` reclaim policy and node affinity to its SSD worker. Never alter production `nautobot/nautobot-db-*` PVs during a drill. To clean up a disposable `nautobot-restore` drill cluster after recording evidence:

1. Verify the exact PVC and bound PV belong exclusively to `nautobot-restore/nautobot-db-restore-1` (`claimRef.namespace == "nautobot-restore"` and `claimRef.name == "nautobot-db-restore-1"`).
2. Patch **only** that verified restore PV's `spec.persistentVolumeReclaimPolicy` to `Delete`, then delete `cluster/nautobot-db-restore` and `objectstore/nautobot-backups` in `nautobot-restore`.
3. Confirm the restore PVC and PV are deleted while all three production `nautobot/nautobot-db-*` PVCs and PVs remain `Bound`/`Retain`, keeping the `nautobot-restore` namespace, `NetworkPolicy`, and `nautobot-backup-adc` Secret for future drills.

## Private HTTPS hostname and edge plan (`LAB-66` approval → `LAB-68` rollout)

Nautobot is planned as an internal-only LAN HTTPS endpoint on the shared private Cilium Gateway (`workload-gateway/private-workloads`), following the `grafana.apps.jseba.dev` pattern rather than external exposure or Cloudflare tunnels. Do **not** apply the admission policy or router DNS edits below until the operator approves the hostname and client scope in `LAB-66` and the Nautobot service is ready for edge cutover in `LAB-68`.

| Setting | Proposed value |
| --- | --- |
| Canonical origin | `https://nautobot.apps.jseba.dev` |
| Shared Gateway & VIP | `workload-gateway/private-workloads` at `172.16.80.17` (L2 announced on `eno1np0`) |
| Gateway listener | `nautobot-https` (HTTPS `443`, `Terminate`, Secret `workload-gateway/nautobot-tls`, `HTTPRoute` allowed only from namespace `nautobot`, `--field-manager=nautobot-https`) |
| Public DNS-01 zone | `apps.jseba.dev.` (`kosmos-workload-apps` in `project-1ddac4e9-eb29-4bf1-b5b`) |
| ACME Issuers & keys | Namespaced `workload-gateway/nautobot-lets-encrypt-staging` and `workload-gateway/nautobot-lets-encrypt`, reusing `kosmos-pilot-acme` WIF and pre-provisioned RSA-3072 account Secrets (`pilot-lets-encrypt-staging-account` / `pilot-lets-encrypt-account`, `disableAccountKeyGeneration: true`), issuing RSA-3072 leaves |
| DNS-01 challenge path | Direct TXT record at `_acme-challenge.nautobot.apps.jseba.dev` in `kosmos-workload-apps` (no Cloudflare CNAME delegation or `cnameStrategy: Follow` required because `nautobot.apps.jseba.dev` sits directly under the NS-delegated `apps.jseba.dev` zone) |

### 1. Permitted LAN client scope on the shared Gateway (`LAB-66` decision)

`CiliumGatewayClassConfig/private-workloads` in [gateway.yaml](../workload-endpoints/gateway.yaml) sets `spec.service.loadBalancerSourceRanges` on the shared `cilium-gateway-private-workloads` LoadBalancer Service (`172.16.80.17`). Because all listeners on `private-workloads` (`pilot.apps.jseba.dev`, `sso.jseba-auth.dev`, `grafana.apps.jseba.dev`, and `nautobot.apps.jseba.dev`) share that generated Service:

- Retaining `172.16.8.29/32` (the approved operator workstation) covers browser access, Authentik OIDC browser redirects, and operator workstation runs of `networktocode.nautobot.gql_inventory` (`LAB-72`) without widening network exposure for Authentik or Grafana.
- If additional operator clients (such as a verified Wi-Fi workstation `/32` or dedicated admin host `/32`) require HTTPS access to Nautobot, approve their exact `/32` CIDRs in `LAB-66` rather than opening `172.16.0.0/16` across the shared VIP.
- In-cluster consumers (Nautobot Celery workers, Prometheus `ServiceMonitor`s, or future cluster controllers) should reach Nautobot over cluster-internal Service DNS gated by `NetworkPolicy` rather than hairpinning through the LAN VIP.

### 2. Preflight DNS checks (`LAB-66`)

Before approving `nautobot.apps.jseba.dev` in `LAB-66`, confirm public delegation for `apps.jseba.dev`, CAA compatibility with Let's Encrypt, and the absence of conflicting records:

```bash
dig +short NS apps.jseba.dev @1.1.1.1
dig +short CAA apps.jseba.dev @1.1.1.1
dig +short CAA jseba.dev @1.1.1.1
dig +short A nautobot.apps.jseba.dev @1.1.1.1
dig +short A nautobot.apps.jseba.dev @172.16.0.1
```

Expect the four Google Cloud DNS nameservers on `apps.jseba.dev`, no CAA restriction blocking `letsencrypt.org`, and empty `A` answers on both public and LAN resolvers prior to `LAB-68`.

### 3. cert-manager DNS-01 admission policy entries (apply in `LAB-68` after `LAB-66` approval)

[cloud-dns-policy.yaml](../workload-endpoints/https/cloud-dns-policy.yaml) restricts ambient Cloud DNS ACME credentials to an explicit `approvedHostname` map in two cluster-wide policies. After `LAB-66` approves `nautobot.apps.jseba.dev`, add the two Nautobot Issuer mappings to `variables.approvedHostname` in **both** `ValidatingAdmissionPolicy/pilot-acme-cloud-dns-issuers` (keyed by `[?object.metadata.name]`) and `ValidatingAdmissionPolicy/pilot-acme-cloud-dns-challenges` (keyed by `[?variables.issuerRef.name]`):

```yaml
          'pilot-lets-encrypt-staging': 'pilot.apps.jseba.dev',
          'pilot-lets-encrypt': 'pilot.apps.jseba.dev',
          'grafana-lets-encrypt-staging': 'grafana.apps.jseba.dev',
          'grafana-lets-encrypt': 'grafana.apps.jseba.dev',
          'authentik-lets-encrypt-staging': 'sso.jseba-auth.dev',
          'authentik-lets-encrypt': 'sso.jseba-auth.dev',
          'nautobot-lets-encrypt-staging': 'nautobot.apps.jseba.dev',
          'nautobot-lets-encrypt': 'nautobot.apps.jseba.dev'
```

Keeping these entries out of `cloud-dns-policy.yaml` until `LAB-66` approval ensures the cluster admission policy does not authorize Cloud DNS challenges for an unapproved hostname. During `LAB-68`, apply the updated policy first, validate issuance with `nautobot-lets-encrypt-staging` (`Certificate/nautobot-staging`), and only then issue `Certificate/nautobot` (`Secret/nautobot-tls`) via `nautobot-lets-encrypt`.

### 4. Router DNS override and ACME forwarding requirements (apply in `LAB-68`)

After `LAB-68` verifies HTTPS and Gateway routing from the permitted workstation with `curl --fail --resolve nautobot.apps.jseba.dev:443:172.16.80.17 https://nautobot.apps.jseba.dev/health/`, publish private LAN resolution in [ansible/host_vars/router.yml](../../ansible/host_vars/router.yml) mirroring `grafana.apps.jseba.dev`:

1. **`router_services_dns_static_hosts`** — answer `nautobot.apps.jseba.dev` (`A` + `PTR` via `host-record=`) with `172.16.80.17` in production mode only (`router_staging: false`), so isolated staging router builds never advertise production VIPs:
   ```yaml
     - hostname: nautobot
       domain: apps.jseba.dev
       rr: A
       server: 172.16.80.17
       production_only: true
   ```
2. **`router_services_dns_public_forward_names`** — forward `_acme-challenge.nautobot.apps.jseba.dev` directly from `dnsmasq` to `router_services_wildcard_public_resolver` so local ACME DNS-01 propagation checks resolve the public Cloud DNS TXT record instead of hitting the private `local=/nautobot.apps.jseba.dev/` zone:
   ```yaml
     - _acme-challenge.nautobot.apps.jseba.dev
   ```
3. **`router_services_local_zones`** — stub-forward `nautobot.apps.jseba.dev.` from `unbound` to `dnsmasq` and mark `local=/nautobot.apps.jseba.dev/` authoritative in `dnsmasq` (preventing forwarding loops while leaving sibling `*.apps.jseba.dev` names on normal public recursion; `router_services_adguard_upstream_zones` requires no change because AdGuard Home forwards default queries to `unbound`):
   ```yaml
     - nautobot.apps.jseba.dev
   ```

Preview with `just ansible-playbook router.yml --check --diff` before applying in `LAB-68`, then verify both `dig +short A nautobot.apps.jseba.dev @172.16.0.1` (`172.16.80.17`) and `dig +short NS _acme-challenge.nautobot.apps.jseba.dev @172.16.0.1` / public TXT resolution.
