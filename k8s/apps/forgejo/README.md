# Forgejo on `kosmos-a`

Self-hosted SHA-256 Git forge and OCI/package registry (`ADR 0003`, `LAB-128`), reconciled by Argo CD (`AppProject/core-services`) from AWS ECR `sebalabs/gitops-manifests`.

## Architecture

- **Database ([postgres.yaml](postgres.yaml), [backup.yaml](backup.yaml))**: 3-instance HA CloudNativePG PostgreSQL `17.12` cluster (`forgejo-db`) on `piraeus-local-flash` across three distinct always-on flash hosts, enforcing `TLSv1.3` (`hostnossl` rejected), PDB, `enableSuperuserAccess: false`, and keyless AWS IRSA Barman Cloud WAL archiving + daily `ScheduledBackup` (`04:10 UTC`, 30d retention) to `s3://sebalabs-k8s-forgejo-backups-530259686333/postgres` (`serverName: forgejo-db-g1`).
- **Application ([workload.yaml](workload.yaml))**: Digest-pinned rootless `codeberg.org/forgejo/forgejo:17.0.5-rootless` running under `PSA restricted` (`UID/GID 1000`, `readOnlyRootFilesystem: true`, `RuntimeDefault` seccomp, `automountServiceAccountToken: false`). Bare Git repositories live on HA `piraeus-replicated` flash (`forgejo-data`, `50Gi`), while Git LFS, attachments, avatars, and OCI/package registry blobs offload to in-cluster SeaweedFS S3 (`seaweedfs-s3.seaweedfs.svc.cluster.local:8333`, bucket `forgejo-storage`) over internal TLS trusting [seaweedfs-ca.yaml](seaweedfs-ca.yaml).
- **Declarative Bootstrap**: `init-bootstrap` combines the system public CA bundle with `seaweedfs-ca`, renders `app.ini` (`0600`) from `ConfigMap/forgejo-app-ini` + mounted ESO secrets (`forgejo-app-secrets`, `forgejo-s3-secrets`, `forgejo-oidc-secret`, `forgejo-db-app`), runs `forgejo migrate`, reconciles the break-glass local admin `forgejo-admin`, and configures the Authentik OIDC auth source (`authentik`, `kosmos-forgejo`, `--group-claim-name groups`, `--required-claim-name groups`, `--required-claim-value forgejo-users`, `--admin-group "forgejo-admins"`, and `--group-team-map` + `--group-team-map-removal` syncing `forgejo-sebalabs-owners` → `sebalabs/Owners`, `forgejo-sebalabs-maintainers` → `sebalabs/maintainers`, and `platform-admins` → `sebalabs/platform-admins`). Built-in Forgejo Actions are disabled (`[actions] ENABLED = false`), new repositories default to private `object-format=sha256`, and push-mirroring is enabled.
- **Endpoints & Network Policy ([httproute.yaml](httproute.yaml), [ssh-service.yaml](ssh-service.yaml), [network-policy.yaml](network-policy.yaml))**:
  - HTTPS Web UI, Git-over-HTTPS, and OCI/package registry: `https://git.apps.jseba.dev` via `Gateway/private-workloads` (`172.16.80.17:443`).
  - Git-over-SSH: `ssh://git@ssh.git.apps.jseba.dev:22` via dedicated Cilium L2 LoadBalancer `Service/forgejo-ssh` (`172.16.80.19:22` → `2222`, `allocateLoadBalancerNodePorts: false`, `loadBalancerSourceRanges` pinned to trusted LAN/Tailscale sources).
- **Encrypted Bare-Repository Backups ([git-backup.yaml](git-backup.yaml), [secrets.yaml](secrets.yaml))**: Daily `PSA restricted` `CronJob/forgejo-git-backup` (`04:25 UTC`, co-scheduled on the `forgejo` pod's node with `PVC/forgejo-data` mounted `readOnly: true`) using a 3-stage privilege-separated pipeline:
  1. `snapshot-git`: walks every bare repository under `/var/lib/gitea/git/repositories/*/*.git`, exports atomic `git bundle create --all` files (supporting both `sha256` and `sha1`, plus empty-repo markers), and builds a deterministic `.tar.gz` archive.
  2. `encrypt-age`: encrypts the archive via SOPS binary mode (`ghcr.io/getsops/sops:v3.13.3-alpine`) using **only public `age` recipients** (`age1pq1...` ML-KEM-768+X25519 + recovery `age1mju7...`, synced from OpenBao `kv/services/forgejo/backup` via `ExternalSecret/forgejo-backup-recipients`, zero decryption keys in-cluster), then deletes the plaintext tarball before exiting.
  3. `upload-s3`: uploads only ciphertext (`.tar.gz.sops.json`) and its `.sha256` digest to `s3://sebalabs-k8s-forgejo-backups-530259686333/git-repos/<timestamp>/` via keyless AWS IRSA (`forgejo:forgejo-git-backup` → write-only `sebalabs-k8s-forgejo-git-backup`, 30-day S3 lifecycle).
- **Observability ([monitoring.yaml](monitoring.yaml), [postgres-network.yaml](postgres-network.yaml))**: Prometheus `ServiceMonitor/forgejo` (`/metrics`), `PodMonitor/forgejo-postgres`, and `PrometheusRule/forgejo` alerts in `monitoring` (including `ForgejoGitBackupFailed` and `ForgejoGitBackupStale` >30h).

## Cold-Restore Runbook (`forgejo-restore` Drill & Disaster Recovery)

1. **Restore PostgreSQL via CNPG Barman Cloud PITR ([postgres-restore.yaml](postgres-restore.yaml))**:
   `forgejo-restore` already carries `ObjectStore/forgejo-backups` (read-only IRSA role `sebalabs-k8s-forgejo-restore`) and `NetworkPolicy/forgejo-postgres-restore-ingress`. Apply the on-demand restore template (optionally setting `.spec.bootstrap.recovery.recoveryTarget` for a specific `backupID` or `targetTime` / `targetName`):

   ```sh
   kubectl --context k8s-admin apply -f k8s/apps/forgejo/postgres-restore.yaml
   kubectl --context k8s-admin -n forgejo-restore wait --for=condition=Ready cluster/forgejo-db-restore --timeout=360s
   ```

2. **Download & Decrypt Bare-Repository Archive (Trusted Operator Workstation)**:
   Download the matching timestamp from `s3://sebalabs-k8s-forgejo-backups-530259686333/git-repos/<timestamp>/`, verify the SHA-256 digest, decrypt with SOPS/age (`~/.config/sops/age/keys.txt` or hardware key), and unpack:

   ```sh
   aws --profile sebalabs-admin s3 cp \
     "s3://sebalabs-k8s-forgejo-backups-530259686333/git-repos/${STAMP}/forgejo-repos.tar.gz.sops.json" .
   aws --profile sebalabs-admin s3 cp \
     "s3://sebalabs-k8s-forgejo-backups-530259686333/git-repos/${STAMP}/forgejo-repos.tar.gz.sops.json.sha256" .
   shasum -a 256 -c forgejo-repos.tar.gz.sops.json.sha256
   sops decrypt --input-type json --output-type binary forgejo-repos.tar.gz.sops.json > forgejo-repos.tar.gz
   tar -xzf forgejo-repos.tar.gz -C restore-stage/
   ```

3. **Reconstruct Bare Repositories & Verify `git fsck --full`**:
   For each entry in `restore-stage/manifest.tsv`:
   - If `state == bundle`: `git clone --mirror restore-stage/repos/<rel>/repo.bundle <target>/<rel>` (Git automatically preserves `object-format=sha256` from the bundle header) and restore `HEAD`, `config`, and `description`, then run `git -C <target>/<rel> fsck --full`.
   - If `state == empty`: `git init --bare --object-format="$(cat restore-stage/repos/<rel>/object-format)" <target>/<rel>` and restore `HEAD`, `config`, and `description`.
   - Cross-check restored repository paths, `object_format_name`, issues, and pull request rows in `forgejo-db-restore` (`forgejo-db-restore-rw.forgejo-restore.svc.cluster.local:5432`, `SSL_MODE=verify-full`).

4. **Tear Down Disposable Restore Resources**:
   ```sh
   kubectl --context k8s-admin delete -f k8s/apps/forgejo/postgres-restore.yaml
   ```

## Clean-Slate Rebuild Notes

- **Barman `serverName` generation**: Because `sebalabs-k8s-forgejo-backups-530259686333` has `prevent_destroy = true` and S3 versioning enabled, increment `spec.plugins[0].parameters.serverName` (`forgejo-db-g1` → `forgejo-db-g2`) in [postgres.yaml](postgres.yaml) before any clean-slate `initdb` rebuild (and update `serverName` in [postgres-restore.yaml](postgres-restore.yaml) once the new generation is active) so fresh timeline-1 WAL segments never collide with retained objects.
- **SeaweedFS CA refresh**: If `seaweedfs/seaweedfs-ca-tls` is regenerated during a clean-slate SeaweedFS rebuild, refresh the public `ca.crt` PEM in [seaweedfs-ca.yaml](seaweedfs-ca.yaml).
- **Cold-cluster bootstrap sequence**: Bring up Layer-0 Flux (pulling from AWS ECR `sebalabs/gitops-manifests:main` via keyless IRSA + AWS KMS Cosign) → OpenBao unseal & ESO (`kv/`, `oidc/`, `ci/`) → Argo CD → SeaweedFS → Authentik → Forgejo (restore PostgreSQL + bare repos if recovering state, or bootstrap clean) → re-seed Forgejo bot PATs/webhooks via `scripts/provision-forgejo-{tofu,oci-push}.sh` and `scripts/provision-atlantis-forgejo.sh` → Woodpecker → Atlantis.

## GitHub → AWS ECR Break-Glass Failover & Failback Runbook

Layer-0 Flux (`OCIRepository/homelab-manifests`) and Layer-1 Argo CD reconcile exclusively from AWS ECR (`530259686333.dkr.ecr.us-west-2.amazonaws.com/sebalabs/gitops-manifests:main`) verified by the shared AWS KMS Cosign key (`alias/sebalabs-k8s-gitops-cosign`). Neither depends on Forgejo or Woodpecker being online.

### Failover (During a Forgejo or Woodpecker Outage)

1. **Confirm local OpenTofu break-glass remains available**: `just tofu-{aws-admin,aws,openbao,authentik,forgejo}` talks directly to AWS S3/KMS, OpenBao, and Authentik without Forgejo or Atlantis.
2. **Push emergency GitOps changes to private `github.com/jseba/homelab` (`main`)**:
   Both Forgejo (`sebalabs/homelab`) and GitHub (`jseba/homelab`) use native SHA-256 object format (`GIT_DEFAULT_HASH=sha256`), so commit hashes match 1:1.
   ```sh
   git push github HEAD:main
   ```
3. **Dispatch the manual break-glass AWS ECR publish workflow**:
   `.github/workflows/publish-gitops-oci.yml` omits `on: push` so normal push-mirroring never races Woodpecker. Dispatch it explicitly via GitHub CLI (uses GitHub OIDC → `sebalabs-github-gitops-publisher` and signs with `alias/sebalabs-k8s-gitops-cosign`):
   ```sh
   gh workflow run publish-gitops-oci.yml --ref main --repo jseba/homelab
   gh run watch --repo jseba/homelab --exit-status
   ```
4. **Verify Flux + Argo CD convergence while Forgejo/Woodpecker are down**:
   ```sh
   kubectl --context k8s-admin -n flux-system annotate ocirepository/homelab-manifests \
     reconcile.fluxcd.io/requestedAt="$(date -u +%Y-%m-%dT%H:%M:%SZ)" --overwrite
   kubectl --context k8s-admin -n flux-system get ocirepository/homelab-manifests \
     -o 'custom-columns=NAME:.metadata.name,READY:.status.conditions[?(@.type=="Ready")].status,VERIFIED:.status.conditions[?(@.type=="SourceVerified")].status,MSG:.status.conditions[?(@.type=="Ready")].message'
   kubectl --context k8s-admin -n argocd get applications
   ```
   Confirm `READY=True`, `VERIFIED=True`, and the target Argo CD `Application` converges to the newly published ECR digest.

### Failback (Reconciling Parity After Forgejo & Woodpecker Recover)

1. Confirm `forgejo` and `woodpecker` pods are `1/1 Running` and `Synced / Healthy` in Argo CD.
2. Push a PR branch containing the exact break-glass commit(s) (plus any follow-up cleanup) to canonical `origin` (`git@ssh.git.apps.jseba.dev:sebalabs/homelab.git`), obtain `@sebalabs/platform-admins` approval where `CODEOWNERS` applies, and merge to `main` via fast-forward.
3. Verify:
   - Woodpecker `.woodpecker/publish-gitops-oci.yaml` publishes and KMS-signs the canonical `main` commit to AWS ECR.
   - Forgejo's push-mirror fast-forwards `github/main` cleanly to match `origin/main` with zero force-push (`git fetch origin github && git rev-parse origin/main github/main`).

## Credential Rotation Runbook

All Forgejo runtime and automation credentials live in OpenBao (`kv/` or `oidc/`) and sync via ESO (`refreshInterval: 15m`; force immediate sync with `kubectl --context k8s-admin -n <ns> annotate externalsecret/<name> force-sync="$(date +%s)" --overwrite`).

| Secret / Identity | OpenBao Path | Rotation Procedure |
| --- | --- | --- |
| App crypto keys & break-glass `forgejo-admin` | `kv/services/forgejo/app` (`secret_key`, `internal_token`, `jwt_secret`, `lfs_jwt_secret`, `admin_password`) | Update in OpenBao → force-sync `ExternalSecret/forgejo-app-secrets` → `kubectl -n forgejo rollout restart deploy/forgejo`. *(Warning: rotating `secret_key` invalidates DB-encrypted mirror tokens/webhooks; re-apply `tofu/forgejo` afterward.)* |
| SeaweedFS S3 backend (`forgejo-storage`) | `kv/services/forgejo/s3` (`access_key`, `secret_key`) | Rotate keypair in SeaweedFS IAM → update OpenBao → force-sync `ExternalSecret/forgejo-s3-secrets` → restart `deploy/forgejo`. |
| Authentik OIDC client | `oidc/forgejo` (`client_secret`) | Managed by `tofu/authentik` (`atlantis` or `just tofu-authentik`) → force-sync `ExternalSecret/forgejo-oidc-secret` → restart `deploy/forgejo` so `init-bootstrap` updates the auth source. |
| Bare-repo backup `age` recipients | `kv/services/forgejo/backup` (`age_recipients`) | Public recipients only; update OpenBao → force-sync `ExternalSecret/forgejo-backup-recipients` → trigger a test `kubectl -n forgejo create job --from=cronjob/forgejo-git-backup ...` and verify decrypt. |
| `forgejo-tofu` site-admin PAT | `kv/services/forgejo/tofu` | Re-run [scripts/provision-forgejo-tofu.sh](../../../scripts/provision-forgejo-tofu.sh), revoke the superseded token in Forgejo, and confirm `atlantis plan -p forgejo` (or `just tofu-forgejo plan`). |
| `forgejo-ci-pull` (`read:package`) | `kv/services/woodpecker/registry` (`username`, `token`) | Mint replacement `read:package` token for `forgejo-ci-pull` → update OpenBao → force-sync `ExternalSecret/forgejo-oci-pull` in `woodpecker`, `woodpecker-runs`, `woodpecker-gitops-publish`, `woodpecker-registry-publish`, and `atlantis` → revoke old token. |
| `forgejo-ci-push` (`write:package`) | `kv/services/woodpecker/registry-push` (`username`, `token`) | Re-run [scripts/provision-forgejo-oci-push.sh](../../../scripts/provision-forgejo-oci-push.sh) → force-sync `ExternalSecret/forgejo-oci-push` in `woodpecker` and `woodpecker-registry-publish` → revoke old token. |
| `atlantis-bot` PAT & 4 webhook HMACs | `kv/services/atlantis/{forgejo,webhook-*}` | Re-run [scripts/provision-atlantis-forgejo.sh](../../../scripts/provision-atlantis-forgejo.sh) → force-sync `ExternalSecret`s in `atlantis` → restart `atlantis-{aws,openbao,authentik,forgejo}` → apply `tofu/forgejo` if webhook secrets changed. |
| GitHub push-mirror PAT | `tofu/forgejo` (`github_mirror_token` / OpenBao) | Rotate fine-grained GitHub PAT (`Contents: Read and write` on `jseba/homelab`) and apply via `tofu/forgejo`. |
