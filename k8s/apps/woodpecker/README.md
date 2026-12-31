# Woodpecker CI on `kosmos-a`

Self-hosted Kubernetes-native CI engine (`ADR 0003`, `LAB-130`–`LAB-132`), reconciled by Argo CD (`AppProject/core-services`) from AWS ECR `sebalabs/gitops-manifests`.

## Architecture

- **Database ([postgres.yaml](postgres.yaml), [backup.yaml](backup.yaml))**: 3-instance HA CloudNativePG PostgreSQL `17.12` cluster (`woodpecker-db`) on `piraeus-local-flash` across three distinct always-on flash hosts, enforcing `TLSv1.3` (`hostnossl` rejected), PDB, `enableSuperuserAccess: false`, and keyless AWS IRSA Barman Cloud WAL archiving + daily `ScheduledBackup` (`04:20 UTC`, 30d retention) to `s3://sebalabs-k8s-woodpecker-backups-530259686333/postgres` (`serverName: woodpecker-db-g1`), with `woodpecker-restore/woodpecker-backups` provisioned for isolated PITR drills.
- **Woodpecker Server ([server.yaml](server.yaml), [httproute.yaml](httproute.yaml))**: Digest-pinned `woodpeckerci/woodpecker-server:v3.21.0` (post-`CVE-2026-61549`) running under `PSA restricted` at `https://ci.apps.jseba.dev` (`HTTPRoute` on `Gateway/private-workloads`). Connects to `woodpecker-db-rw` with `sslmode=verify-full` via an init-rendered `0600` tmpfs DSN file, integrates natively with Forgejo (`https://git.apps.jseba.dev`, OAuth2 credentials synced via OpenBao `kv/services/woodpecker/forgejo`), uses digest-pinned `woodpeckerci/plugin-git:2.12.1` for SHA-256 Git clones, reports per-workflow PR statuses (`ci/woodpecker/<event>/<workflow>`), caps pipeline logs (`10000` lines), disables non-admin agent registration, exposes internal Prometheus metrics on `:9001/metrics`, and delegates pipeline secret resolution to `woodpecker-openbao-bridge` via `WOODPECKER_SECRET_EXTENSION_ENDPOINT` (`WOODPECKER_SECRET_EXTENSION_NETRC=false`, `WOODPECKER_EXTENSIONS_ALLOWED_HOSTS=woodpecker-openbao-bridge.woodpecker.svc.cluster.local`).
- **OpenBao CI Secret Bridge ([bridge.yaml](bridge.yaml), `services/woodpecker-openbao-bridge/`)**:
  - Digest-pinned distroless Go HTTP secret-extension bridge (`git.apps.jseba.dev/sebalabs/woodpecker-openbao-bridge`) built via `ko` on `main` through `woodpecker-registry-publish`.
  - Runs under `PSA restricted` (`readOnlyRootFilesystem: true`, `automountServiceAccountToken: false`) with an explicit projected `audience: openbao` ServiceAccount token bound to OpenBao's read-only `woodpecker-openbao-bridge` ACL (strictly scoped to the dedicated `ci/` KV v2 mount under `shared` + `sebalabs`; zero access to `kv/` or `oidc/`).
  - Verifies Woodpecker's Ed25519 HTTP signature (`httpsign`) fail-closed, validates org allowlist (`sebalabs`), resolves 3-layer `Scope × Trust Tier` paths (`shared/{branches,protected}`, `orgs/<org>/{branches,protected}`, `repos/<org>/<repo>/{branches,protected,tags}` with narrow-wins override, skipping `_placeholder` sentinels scaffolded by `tofu/forgejo/`), and propagates optional KV v2 `custom_metadata` (`images`, `events`).
  - Default-deny `NetworkPolicy` restricts ingress strictly to `woodpecker-server:8080` (`woodpecker-runs` and publisher namespaces cannot reach the bridge or OpenBao). AWS IRSA (`woodpecker-gitops-publish`) and `forgejo-oci-push` (`woodpecker-registry-publish`) remain on Kubernetes admission injection.
- **Hardened General Kubernetes Agent ([agent-general.yaml](agent-general.yaml), [network-policy.yaml](network-policy.yaml), [seaweedfs-ca.yaml](seaweedfs-ca.yaml))**:
  - Digest-pinned `woodpeckerci/woodpecker-agent:v3.21.0` with namespace-scoped RBAC strictly inside `woodpecker-runs` (enforcing `pod-security.kubernetes.io/enforce: restricted`).
  - Step pods use ephemeral `10Gi` **`piraeus-replicated-ephemeral`** (`reclaimPolicy: Delete`, `Immediate` binding) RWO workspace PVCs (`WOODPECKER_BACKEND_K8S_STORAGE_RWX=false`), `WOODPECKER_BACKEND_K8S_SECCTX_NONROOT=true`, `WOODPECKER_BACKEND_K8S_PULL_SECRET_NAMES=forgejo-oci-pull`, and preferred node affinity favoring `kssd01` and elastic R640 workers (`kew01..03`) over `kcp01..03` `etcd` hosts.
  - **Defense-in-depth `CVE-2026-61549` & PSA hardening**: `WOODPECKER_BACKEND_K8S_SERVICE_ACCOUNT_NAME_ALLOW_FROM_STEP=false`, `ServiceAccount/default` (`automountServiceAccountToken: false`), `MutatingAdmissionPolicy/woodpecker-runs-psa-restricted-defaults` (injecting `runAsNonRoot`, UID/GID/fsGroup `1000`, `RuntimeDefault` seccomp, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false`, `init-workdir`, and read-only `ConfigMap/seaweedfs-ca` at `/etc/ssl/seaweedfs/ca.crt` + `SEAWEEDFS_CA_BUNDLE`), and `ValidatingAdmissionPolicy/woodpecker-runs-guardrail` rejecting any non-default `serviceAccountName` or mounted API token.
  - **Read-only Forgejo OCI pull secret ([secrets.yaml](secrets.yaml))**: `ExternalSecret/forgejo-oci-pull` syncs the `read:package`-scoped `forgejo-ci-pull` credential from OpenBao `kv/services/woodpecker/registry` in `woodpecker`, then mirrors ONLY `Secret/forgejo-oci-pull` into `woodpecker-runs`, `woodpecker-gitops-publish`, and `woodpecker-registry-publish` via least-privilege ESO Kubernetes `SecretStore`s (`resourceNames: ["forgejo-oci-pull"]`).
  - **Network isolation**: Default-deny `NetworkPolicy` + `CiliumNetworkPolicy` in `woodpecker-runs` admitting only DNS, Forgejo (`git.apps.jseba.dev`), SeaweedFS S3 (`woodpecker-cache`), and public internet HTTPS (`443` excluding RFC1918 LAN, Tailscale, and iDRAC BMC CIDRs); denies `kube-apiserver` and all internal platform/admin namespaces.
- **Isolated `main`-Only GitOps Publisher Agent ([agent-gitops-publisher.yaml](agent-gitops-publisher.yaml), [gitops-publisher-policy.yaml](gitops-publisher-policy.yaml))**:
  - Dedicated `woodpecker-agent-gitops-publish` agent advertising exclusive required label `WOODPECKER_AGENT_LABELS=platform=linux/amd64,!role=gitops-publisher` (so it never accepts general or unlabeled PR tasks) with RBAC strictly scoped to `woodpecker-gitops-publish` (`PSA restricted`), ephemeral `5Gi` `piraeus-replicated-ephemeral` PVCs, and `forgejo-oci-pull`.
  - `MutatingAdmissionPolicy/woodpecker-gitops-publish-defaults` pins `ServiceAccount/ecr-publisher` (`automountServiceAccountToken: false`), enforces `PSA restricted` + `init-workdir`, and injects a projected `sts.amazonaws.com` OIDC token (`/projected/aws/token`) + `AWS_ROLE_ARN=arn:aws:iam::530259686333:role/sebalabs-k8s-gitops-publisher` + `GITOPS_COSIGN_KMS_KEY=awskms:///arn:aws:kms:us-west-2:530259686333:alias/sebalabs-k8s-gitops-cosign` strictly onto non-clone publish containers (zero static AWS keys; `plugin-git` receives zero AWS tokens).
  - `ValidatingAdmissionPolicy/woodpecker-gitops-publish-guardrail` denies any Pod not created by `woodpecker-agent-gitops-publish` (or break-glass `system:masters`), enforces `ecr-publisher` with no K8s API token, and rejects any Woodpecker-created pod whose `CI_PIPELINE_EVENT` is not `push`/`manual` or whose `CI_COMMIT_BRANCH` is not `main`.
  - Default-deny `NetworkPolicy` + `CiliumNetworkPolicy` limits `woodpecker-gitops-publish` pods exclusively to DNS, Forgejo (`git.apps.jseba.dev`), and public HTTPS (`443` for AWS STS / ECR / KMS).
- **Isolated Protected-Branch Forgejo OCI Registry Publisher ([agent-registry-publisher.yaml](agent-registry-publisher.yaml), [registry-publisher-policy.yaml](registry-publisher-policy.yaml))**:
  - Dedicated `woodpecker-agent-registry-publish` agent advertising exclusive required label `WOODPECKER_AGENT_LABELS=platform=linux/amd64,!role=registry-publisher` with RBAC strictly scoped to `woodpecker-registry-publish` (`PSA restricted`), ephemeral `10Gi` `piraeus-replicated-ephemeral` PVCs, and `forgejo-oci-pull`.
  - **Forgejo OCI Publish Policy**: Until a dedicated OCI registry replaces Forgejo's built-in container registry, OCI image pushes to `git.apps.jseba.dev/sebalabs/*` are restricted by policy and Kubernetes admission to CI jobs running on protected branches (`main`) via `forgejo-ci-push` (`sebalabs/oci-push` team, `units_map: {"repo.packages": "write"}`, `write:package` PAT in OpenBao `kv/services/woodpecker/registry-push`, provisioned via [scripts/provision-forgejo-oci-push.sh](../../../scripts/provision-forgejo-oci-push.sh)). Never store Forgejo push credentials as Woodpecker repo secrets and avoid manual operator pushes (Forgejo cannot yet block org `Owners` from pushing packages directly).
  - `ExternalSecret/forgejo-oci-push` mirrors `kv/services/woodpecker/registry-push` **exclusively** into `woodpecker-registry-publish` via `Role/forgejo-oci-push-reader` (`resourceNames: ["forgejo-oci-push"]`); `woodpecker-runs` and `woodpecker-gitops-publish` have zero RBAC access to push credentials.
  - `MutatingAdmissionPolicy/woodpecker-registry-publish-defaults` hardens pods to `PSA restricted` (`ServiceAccount/default`, `automountServiceAccountToken: false`), adds `init-workdir`, and mounts `Secret/forgejo-oci-push` at `/run/secrets/forgejo-push/config.json` (`DOCKER_CONFIG=/run/secrets/forgejo-push`) **strictly onto non-clone `publish-*` step containers** (so `clone` and `build-*` steps never see push credentials).
  - `ValidatingAdmissionPolicy/woodpecker-registry-publish-guardrail` (`failurePolicy: Fail`) enforces that only `woodpecker-agent-registry-publish` (or `system:masters`) creates pods in `woodpecker-registry-publish`, rejects non-`default` ServiceAccounts or mounted K8s API tokens, admits only `CI_PIPELINE_EVENT in ('push', 'manual')`, `CI_COMMIT_BRANCH == 'main'`, and `CI_REPO.startsWith('sebalabs/')`, and denies mounting `forgejo-oci-push` on any non-`publish-*` or `plugin-git` container.
  - Default-deny `NetworkPolicy` + `CiliumNetworkPolicy` limits `woodpecker-registry-publish` pods strictly to DNS, Forgejo (`git.apps.jseba.dev`), and public HTTPS (`443` excluding RFC1918 LAN, Tailscale, and iDRAC BMCs).
- **Observability ([monitoring.yaml](monitoring.yaml), [postgres-network.yaml](postgres-network.yaml))**: Prometheus `ServiceMonitor/woodpecker` (`:9001/metrics`), `PodMonitor/woodpecker-postgres`, and `PrometheusRule/woodpecker`. Step pod stdout/stderr in `woodpecker-runs` flows automatically from `/var/log/pods` through `logging-agents/vector` into VictoriaLogs.

## Internal `homelab-ci` Toolchain Image

The rootless (`UID/GID 1000`, `linux/amd64`) CI toolchain image is defined declaratively with Chainguard `apko` on Wolfi OS in [toolchain/apko.yaml](toolchain/apko.yaml) plus [toolchain/build-extra-layer.sh](toolchain/build-extra-layer.sh) (SHA-256-verified `koalaman/shellcheck` `v0.11.0` + Ansible `community.general` `10.7.0`).

- **Automated CI build & publish**:
  - PRs touching `k8s/apps/woodpecker/toolchain/**` run `.woodpecker/toolchain-validate.yaml` in `woodpecker-runs` (full `apko build` + extra layer verification, zero push credentials).
  - Protected `main` merges (and manual `main` dispatches) run `.woodpecker/publish-toolchain-oci.yaml` in `woodpecker-registry-publish` (`role: registry-publisher`), publishing immutable `git.apps.jseba.dev/sebalabs/homelab-ci:sha-<short>` and `:main` via admission-injected `DOCKER_CONFIG`.
- **Currently pinned digest (`v2`)**: `git.apps.jseba.dev/sebalabs/homelab-ci:v2@sha256:bd29384757031ad21316b0b750ebf13ec439c98aebd6f8fa692dac922c1b7147` (stored on SeaweedFS S3 `forgejo-storage`).
- **Included tools**: `kubectl` (`1.36`), `helm` (`3.19`), `yq` (`4.x`), `jq`, `shellcheck` (`0.11.0`), `python3` (`3.14`) + `pyyaml`, `ansible-core` + `community.general` (`10.7.0`), `tofu` (`1.11`), `sops`, `age`, `oras`, `cosign`, `aws` CLI v2, GNU `tar` (`--sort=name --mtime='@0'`), `git` (native SHA-256), `bash`, `curl`, `openssl`, `ca-certificates`.
- **Local linting**: `devenv.nix` includes `woodpecker-cli` (`woodpecker-cli lint .woodpecker/`).

## Reusable `PSA restricted` Builder & Cache Patterns

All general PR CI steps execute inside `woodpecker-runs` (`PSA restricted`, `UID/GID 1000`, `SELinux Enforcing`, `capabilities.drop: ["ALL"]`, zero Docker daemon, zero OCI push credentials). Protected-branch image publishes run in `woodpecker-registry-publish` (`labels: {platform: linux/amd64, role: registry-publisher}`), where admission automatically mounts `$DOCKER_CONFIG` (`/run/secrets/forgejo-push/config.json`) ONLY on `publish-*` steps. Because Leap Micro 6.2 ships `containerd 1.7.33` without `hostUsers: false` user-namespace support, `ko`, Chainguard `apko`, `crane`, and `oras` are standardized for 100% rootless in-cluster builds (deferring `kaniko` until `containerd 2.x`).

### 1. Validation Step (`homelab-ci`)

```yaml
steps:
  - name: validate
    image: git.apps.jseba.dev/sebalabs/homelab-ci:v2@sha256:bd29384757031ad21316b0b750ebf13ec439c98aebd6f8fa692dac922c1b7147
    commands:
      - python3 -m unittest discover -s tests
      - kubectl kustomize k8s/apps/woodpecker >/dev/null
      - shellcheck k8s/apps/woodpecker/toolchain/build.sh
```

### 2. Rootless Go OCI Publish (`ko`, protected `main` only)

```yaml
labels:
  platform: linux/amd64
  role: registry-publisher

steps:
  - name: publish-idrac-externalgrpc
    image: ghcr.io/ko-build/ko:v0.19.2@sha256:559af34476e41aed95c567f08a85f1748882077bf1842c6ffa4c9a536be5d529
    environment:
      KO_DOCKER_REPO: git.apps.jseba.dev/sebalabs
      KO_DEFAULTBASEIMAGE: gcr.io/distroless/static-debian12:nonroot
      HOME: /tmp
      GOPATH: /tmp/go
      GOCACHE: /tmp/gocache
    commands:
      - test -r "$DOCKER_CONFIG/config.json"
      - cd services/idrac-externalgrpc
      - /ko-app/ko build --platform=linux/amd64 --bare --tags="sha-$(printf '%s' "$CI_COMMIT_SHA" | cut -c1-12)" ./cmd/idrac-externalgrpc
```

### 3. Rootless Declarative OCI Build & Publish (`apko` + `crane`, protected `main` only)

Build the Wolfi tarball in an unprivileged `build-*` step (zero push credentials), then push and append any extra layers in a `publish-*` step (admission injects `$DOCKER_CONFIG`):

```yaml
labels:
  platform: linux/amd64
  role: registry-publisher

steps:
  - name: build-wolfi-base
    image: cgr.dev/chainguard/apko@sha256:04091d503307c4218fe57975bf97db540494e9370a554d3df4695423cf1174e9
    environment:
      HOME: /tmp
      SOURCE_DATE_EPOCH: "1766707200"
    entrypoint:
      - /usr/bin/apko
      - build
      - --sbom=false
      - --cache-dir=.apko-cache
      - k8s/apps/woodpecker/toolchain/apko.yaml
      - git.apps.jseba.dev/sebalabs/homelab-ci:build
      - .out/base.tar

  - name: publish-toolchain-oci
    image: gcr.io/go-containerregistry/crane:debug@sha256:dfb14543fc9d2b6231e50af38bb6631f60b21e5f93489c18b1f92f1f23e712b1
    entrypoint:
      - /busybox/sh
      - -eu
      - -c
      - |
        test -r "$DOCKER_CONFIG/config.json"
        /ko-app/crane push .out/base.tar "git.apps.jseba.dev/sebalabs/homelab-ci:sha-$(printf '%s' "$CI_COMMIT_SHA" | cut -c1-12)"
```

### 4. SeaweedFS S3 Dependency Cache (`woodpecker-cache`)

`MutatingAdmissionPolicy/woodpecker-runs-psa-restricted-defaults` automatically mounts the public internal SeaweedFS CA at `/etc/ssl/seaweedfs/ca.crt` and exports `SEAWEEDFS_CA_BUNDLE=/etc/ssl/seaweedfs/ca.crt`. Pass scoped `woodpecker-cache` S3 credentials via Woodpecker repo/org secrets:

```yaml
steps:
  - name: s3-cache
    image: git.apps.jseba.dev/sebalabs/homelab-ci:v2@sha256:bd29384757031ad21316b0b750ebf13ec439c98aebd6f8fa692dac922c1b7147
    environment:
      AWS_EC2_METADATA_DISABLED: "true"
      AWS_DEFAULT_REGION: us-east-1
      AWS_CA_BUNDLE: /etc/ssl/seaweedfs/ca.crt
      AWS_ACCESS_KEY_ID:
        from_secret: woodpecker_cache_access_key
      AWS_SECRET_ACCESS_KEY:
        from_secret: woodpecker_cache_secret_key
    commands:
      - aws --endpoint-url https://seaweedfs-s3.seaweedfs.svc.cluster.local:8333 s3 cp cache.tar.gz "s3://woodpecker-cache/${CI_REPO_NAME}/cache.tar.gz"
```

## PostgreSQL PITR Restore Runbook (`woodpecker-restore`)

`backup.yaml` pre-provisions `ObjectStore/woodpecker-backups` in `woodpecker-restore` using read-only AWS IRSA role `sebalabs-k8s-woodpecker-restore` against `s3://sebalabs-k8s-woodpecker-backups-530259686333/postgres` (`serverName: woodpecker-db-g1`).

1. **Create a disposable recovery CNPG `Cluster` in `woodpecker-restore`** (optionally set `spec.bootstrap.recovery.recoveryTarget.targetTime` or `backupID`):
   ```sh
   kubectl --context k8s-admin apply -f - <<'EOF'
   apiVersion: postgresql.cnpg.io/v1
   kind: Cluster
   metadata:
     name: woodpecker-db-restore
     namespace: woodpecker-restore
   spec:
     instances: 1
     imageName: ghcr.io/cloudnative-pg/postgresql:17.12-system-trixie
     storage:
       storageClass: piraeus-local-flash
       size: 5Gi
     enableSuperuserAccess: false
     bootstrap:
       recovery:
         source: origin
     externalClusters:
       - name: origin
         plugin:
           name: barman-cloud.cloudnative-pg.io
           parameters:
             barmanObjectName: woodpecker-backups
             serverName: woodpecker-db-g1
   EOF
   kubectl --context k8s-admin -n woodpecker-restore wait --for=condition=Ready cluster/woodpecker-db-restore --timeout=360s
   ```
2. **Verify recovered repositories, pipelines, and `server_config` rows**, then delete the disposable cluster:
   ```sh
   kubectl --context k8s-admin -n woodpecker-restore delete cluster/woodpecker-db-restore
   ```
3. **Production cutover**: To restore `woodpecker-db` in-place after catastrophic database loss, scale `woodpecker-server` to `0`, bootstrap `woodpecker-db` from `woodpecker-backups` (incrementing `serverName` to `woodpecker-db-g2` for subsequent WAL archiving), then restore `woodpecker-server` to `1`.

## Credential & CI Secret Rotation Runbook

Runtime secrets sync from OpenBao `kv/` via ESO (`refreshInterval: 15m`; force sync with `kubectl --context k8s-admin -n <ns> annotate externalsecret/<name> force-sync="$(date +%s)" --overwrite`), while pipeline secrets are served live from OpenBao's dedicated `ci/` KV v2 mount via `woodpecker-openbao-bridge`.

| Secret / Key | Source | Rotation Procedure |
| --- | --- | --- |
| Agent shared secret | OpenBao `kv/services/woodpecker/agent` (`agent_secret`) | Write new high-entropy secret in OpenBao → force-sync `ExternalSecret/woodpecker-agent-secret` → `kubectl -n woodpecker rollout restart deploy/woodpecker-server deploy/woodpecker-agent-general deploy/woodpecker-agent-gitops-publish deploy/woodpecker-agent-registry-publish`. |
| Forgejo OAuth2 client | OpenBao `kv/services/woodpecker/forgejo` (`client_id`, `client_secret`) | Regenerate OAuth2 secret in Forgejo (`OAuth2 Applications` → Woodpecker) → update OpenBao → force-sync `ExternalSecret/woodpecker-forgejo-oauth` → restart `deploy/woodpecker-server`. |
| SeaweedFS cache S3 keypair | OpenBao `kv/services/woodpecker/s3` (`access_key`, `secret_key`) | Rotate `woodpecker-cache` keypair in SeaweedFS IAM → update OpenBao → force-sync `ExternalSecret/woodpecker-s3-secrets` (and update any `ci/` pipeline cache bundle referencing it). |
| `forgejo-oci-pull` (`read:package`) | OpenBao `kv/services/woodpecker/registry` | Mint new `read:package` token for `forgejo-ci-pull` → update OpenBao → force-sync `ExternalSecret/forgejo-oci-pull` in `woodpecker`, `woodpecker-runs`, `woodpecker-gitops-publish`, `woodpecker-registry-publish`, and `atlantis` → revoke old token. |
| `forgejo-oci-push` (`write:package`) | OpenBao `kv/services/woodpecker/registry-push` | Re-run [scripts/provision-forgejo-oci-push.sh](../../../scripts/provision-forgejo-oci-push.sh) → force-sync `ExternalSecret/forgejo-oci-push` in `woodpecker` and `woodpecker-registry-publish` → revoke old token. |
| `woodpecker-openbao-bridge` Ed25519 HTTP-signature key | `woodpecker-db` (`server_config` key `extension_signature_private_key`) | Woodpecker generates/persists the Ed25519 signing key in `woodpecker-db` and exposes the PKIX PEM public key at `http://woodpecker-server.woodpecker.svc.cluster.local:8000/api/signature/public-key`. To rotate, delete the `extension_signature_private_key` row from `server_config` and restart `deploy/woodpecker-server`; `woodpecker-openbao-bridge` auto-refreshes the public key on signature mismatch (30s min interval) or immediately via `kubectl -n woodpecker rollout restart deploy/woodpecker-openbao-bridge`. |
| Pipeline secrets (`ci/` KV v2) | OpenBao `ci/{shared,orgs/sebalabs,repos/sebalabs/<repo>}/{branches,protected,tags}/*` | Update via `bao kv put ci/...` (preserving optional `images`/`events` in `bao kv metadata put`). Zero pod restarts needed; `woodpecker-openbao-bridge` reads OpenBao live on each pipeline request. |
| GitOps ECR / KMS publisher | AWS IRSA (`sebalabs-k8s-gitops-publisher`) | Keyless short-lived projected OIDC tokens (`sts.amazonaws.com`); zero static AWS credentials to rotate. |

## Break-Glass GitOps Publishing During a Woodpecker Outage

If Woodpecker or Forgejo is unavailable, see the **GitHub → AWS ECR Break-Glass Failover & Failback Runbook** in [k8s/apps/forgejo/README.md](../forgejo/README.md) to push emergency GitOps changes to `github.com/jseba/homelab` and dispatch `.github/workflows/publish-gitops-oci.yml` via `gh workflow run`.

## Clean-Slate Rebuild Notes

- **Barman `serverName` generation**: Before any clean-slate `initdb` rebuild of `woodpecker-db`, increment `serverName` (`woodpecker-db-g1` → `woodpecker-db-g2`) in [postgres.yaml](postgres.yaml) so fresh timeline-1 WAL segments never collide with versioned objects retained in `s3://sebalabs-k8s-woodpecker-backups-530259686333/postgres`.
- **SeaweedFS CA refresh**: If `seaweedfs/seaweedfs-ca-tls` is regenerated during a clean-slate rebuild, refresh `ca.crt` in [seaweedfs-ca.yaml](seaweedfs-ca.yaml).
