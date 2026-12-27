# Woodpecker CI on `kosmos-a`

Self-hosted Kubernetes-native CI engine (`ADR 0003`, `LAB-130`–`LAB-132`), reconciled by Argo CD (`AppProject/core-services`) from AWS ECR `sebalabs/gitops-manifests`.

## Architecture

- **Database ([postgres.yaml](postgres.yaml), [backup.yaml](backup.yaml))**: 3-instance HA CloudNativePG PostgreSQL `17.12` cluster (`woodpecker-db`) on `piraeus-local-flash` across three distinct always-on flash hosts, enforcing `TLSv1.3` (`hostnossl` rejected), PDB, `enableSuperuserAccess: false`, and keyless AWS IRSA Barman Cloud WAL archiving + daily `ScheduledBackup` (`04:20 UTC`, 30d retention) to `s3://sebalabs-k8s-woodpecker-backups-530259686333/postgres` (`serverName: woodpecker-db-g1`), with `woodpecker-restore/woodpecker-backups` provisioned for isolated PITR drills.
- **Woodpecker Server ([server.yaml](server.yaml), [httproute.yaml](httproute.yaml))**: Digest-pinned `woodpeckerci/woodpecker-server:v3.21.0` (post-`CVE-2026-61549`) running under `PSA restricted` at `https://ci.apps.jseba.dev` (`HTTPRoute` on `Gateway/private-workloads`). Connects to `woodpecker-db-rw` with `sslmode=verify-full` via an init-rendered `0600` tmpfs DSN file, integrates natively with Forgejo (`https://git.apps.jseba.dev`, OAuth2 credentials synced via OpenBao `kv/services/woodpecker/forgejo`), uses digest-pinned `woodpeckerci/plugin-git:2.12.1` for SHA-256 Git clones, reports per-workflow PR statuses (`ci/woodpecker/<event>/<workflow>`), caps pipeline logs (`10000` lines), disables non-admin agent registration, and exposes internal Prometheus metrics on `:9001/metrics`.
- **Hardened General Kubernetes Agent ([agent-general.yaml](agent-general.yaml), [network-policy.yaml](network-policy.yaml), [seaweedfs-ca.yaml](seaweedfs-ca.yaml))**:
  - Digest-pinned `woodpeckerci/woodpecker-agent:v3.21.0` with namespace-scoped RBAC strictly inside `woodpecker-runs` (enforcing `pod-security.kubernetes.io/enforce: restricted`).
  - Step pods use ephemeral `10Gi` **`piraeus-replicated-ephemeral`** (`reclaimPolicy: Delete`, `Immediate` binding) RWO workspace PVCs (`WOODPECKER_BACKEND_K8S_STORAGE_RWX=false`), `WOODPECKER_BACKEND_K8S_SECCTX_NONROOT=true`, `WOODPECKER_BACKEND_K8S_PULL_SECRET_NAMES=forgejo-oci-pull`, and preferred node affinity favoring `kssd01` and elastic R640 workers (`kew01..03`) over `kcp01..03` `etcd` hosts.
  - **Defense-in-depth `CVE-2026-61549` & PSA hardening**: `WOODPECKER_BACKEND_K8S_SERVICE_ACCOUNT_NAME_ALLOW_FROM_STEP=false`, `ServiceAccount/default` (`automountServiceAccountToken: false`), `MutatingAdmissionPolicy/woodpecker-runs-psa-restricted-defaults` (injecting `runAsNonRoot`, UID/GID/fsGroup `1000`, `RuntimeDefault` seccomp, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false`, `init-workdir`, and read-only `ConfigMap/seaweedfs-ca` at `/etc/ssl/seaweedfs/ca.crt` + `SEAWEEDFS_CA_BUNDLE`), and `ValidatingAdmissionPolicy/woodpecker-runs-guardrail` rejecting any non-default `serviceAccountName` or mounted API token.
  - **Read-only Forgejo OCI pull secret ([secrets.yaml](secrets.yaml))**: `ExternalSecret/forgejo-oci-pull` syncs the `read:package`-scoped `forgejo-ci-pull` credential from OpenBao `kv/services/woodpecker/registry` in `woodpecker`, then mirrors ONLY `Secret/forgejo-oci-pull` into `woodpecker-runs` and `woodpecker-gitops-publish` via least-privilege ESO Kubernetes `SecretStore`s (`resourceNames: ["forgejo-oci-pull"]`).
  - **Network isolation**: Default-deny `NetworkPolicy` + `CiliumNetworkPolicy` in `woodpecker-runs` admitting only DNS, Forgejo (`git.apps.jseba.dev`), SeaweedFS S3 (`woodpecker-cache`), and public internet HTTPS (`443` excluding RFC1918 LAN, Tailscale, and iDRAC BMC CIDRs); denies `kube-apiserver` and all internal platform/admin namespaces.
- **Isolated `main`-Only GitOps Publisher Agent ([agent-gitops-publisher.yaml](agent-gitops-publisher.yaml), [gitops-publisher-policy.yaml](gitops-publisher-policy.yaml))**:
  - Dedicated `woodpecker-agent-gitops-publish` agent advertising exclusive required label `WOODPECKER_AGENT_LABELS=platform=linux/amd64,!role=gitops-publisher` (so it never accepts general or unlabeled PR tasks) with RBAC strictly scoped to `woodpecker-gitops-publish` (`PSA restricted`), ephemeral `5Gi` `piraeus-replicated-ephemeral` PVCs, and `forgejo-oci-pull`.
  - `MutatingAdmissionPolicy/woodpecker-gitops-publish-defaults` pins `ServiceAccount/ecr-publisher` (`automountServiceAccountToken: false`), enforces `PSA restricted` + `init-workdir`, and injects a projected `sts.amazonaws.com` OIDC token (`/projected/aws/token`) + `AWS_ROLE_ARN=arn:aws:iam::530259686333:role/sebalabs-k8s-gitops-publisher` + `GITOPS_COSIGN_KMS_KEY=awskms:///arn:aws:kms:us-west-2:530259686333:alias/sebalabs-k8s-gitops-cosign` strictly onto non-clone publish containers (zero static AWS keys; `plugin-git` receives zero AWS tokens).
  - `ValidatingAdmissionPolicy/woodpecker-gitops-publish-guardrail` denies any Pod not created by `woodpecker-agent-gitops-publish` (or break-glass `system:masters`), enforces `ecr-publisher` with no K8s API token, and rejects any Woodpecker-created pod whose `CI_PIPELINE_EVENT` is not `push`/`manual` or whose `CI_COMMIT_BRANCH` is not `main`.
  - Default-deny `NetworkPolicy` + `CiliumNetworkPolicy` limits `woodpecker-gitops-publish` pods exclusively to DNS, Forgejo (`git.apps.jseba.dev`), and public HTTPS (`443` for AWS STS / ECR / KMS).
- **Observability ([monitoring.yaml](monitoring.yaml), [postgres-network.yaml](postgres-network.yaml))**: Prometheus `ServiceMonitor/woodpecker` (`:9001/metrics`), `PodMonitor/woodpecker-postgres`, and `PrometheusRule/woodpecker`. Step pod stdout/stderr in `woodpecker-runs` flows automatically from `/var/log/pods` through `logging-agents/vector` into VictoriaLogs.

## Internal `homelab-ci` Toolchain Image

The rootless (`UID/GID 1000`, `linux/amd64`) CI toolchain image is defined declaratively with Chainguard `apko` on Wolfi OS in [toolchain/apko.yaml](toolchain/apko.yaml) and built/published without a Docker daemon via [toolchain/build.sh](toolchain/build.sh) (which appends a SHA-256-verified static `koalaman/shellcheck` `v0.11.0` layer via `crane append`).

- **Published digest (`v2`)**: `git.apps.jseba.dev/sebalabs/homelab-ci:v2@sha256:bd29384757031ad21316b0b750ebf13ec439c98aebd6f8fa692dac922c1b7147` (stored on SeaweedFS S3 `forgejo-storage`).
- **Included tools**: `kubectl` (`1.36`), `helm` (`3.19`), `yq` (`4.x`), `jq`, `shellcheck` (`0.11.0`), `python3` (`3.14`) + `pyyaml`, `ansible-core` + `community.general` (`10.7.0`), `tofu` (`1.11`), `sops`, `age`, `oras`, `cosign`, `aws` CLI v2, GNU `tar` (`--sort=name --mtime='@0'`), `git` (native SHA-256), `bash`, `curl`, `openssl`, `ca-certificates`.
- **Local linting**: `devenv.nix` includes `woodpecker-cli` (`woodpecker-cli lint .woodpecker/`).

## Reusable `PSA restricted` Builder & Cache Patterns

All general CI steps execute inside `woodpecker-runs` (`PSA restricted`, `UID/GID 1000`, `SELinux Enforcing`, `capabilities.drop: ["ALL"]`, zero Docker daemon). Because Leap Micro 6.2 ships `containerd 1.7.33` without `hostUsers: false` user-namespace support, `ko`, Chainguard `apko`, and `oras` are standardized for 100% rootless in-cluster builds (deferring `kaniko` until `containerd 2.x`).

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

### 2. Rootless Go OCI Build (`ko`)

```yaml
steps:
  - name: build-idrac-externalgrpc
    image: ghcr.io/ko-build/ko:v0.19.2@sha256:559af34476e41aed95c567f08a85f1748882077bf1842c6ffa4c9a536be5d529
    environment:
      KO_DOCKER_REPO: git.apps.jseba.dev/sebalabs
      KO_DEFAULTBASEIMAGE: gcr.io/distroless/static-debian12:nonroot
      HOME: /tmp
      GOPATH: /tmp/go
      GOCACHE: /tmp/gocache
      DOCKER_CONFIG: /tmp/docker
      FORGEJO_OCI_USER:
        from_secret: forgejo_oci_user
      FORGEJO_OCI_TOKEN:
        from_secret: forgejo_oci_token
    commands:
      - mkdir -p "$DOCKER_CONFIG" "$GOCACHE"
      - /ko-app/ko login git.apps.jseba.dev -u "$FORGEJO_OCI_USER" --password-stdin <<< "$FORGEJO_OCI_TOKEN"
      - cd services/idrac-externalgrpc
      - /ko-app/ko build --platform=linux/amd64 --bare --tags="${CI_COMMIT_SHA:0:12}" ./cmd/idrac-externalgrpc
```

### 3. Rootless Declarative OCI Build (Chainguard `apko`)

`cgr.dev/chainguard/apko` is distroless (no `/bin/sh`), so prepare `.docker/config.json` on the shared ephemeral workspace in a prior `homelab-ci` step and invoke `/usr/bin/apko` directly via `entrypoint:`:

```yaml
steps:
  - name: prepare-oci-auth
    image: git.apps.jseba.dev/sebalabs/homelab-ci:v2@sha256:bd29384757031ad21316b0b750ebf13ec439c98aebd6f8fa692dac922c1b7147
    environment:
      FORGEJO_OCI_USER:
        from_secret: forgejo_oci_user
      FORGEJO_OCI_TOKEN:
        from_secret: forgejo_oci_token
    commands:
      - mkdir -p .docker .apko-cache && chmod 0700 .docker
      - AUTH_B64="$(printf '%s:%s' "$FORGEJO_OCI_USER" "$FORGEJO_OCI_TOKEN" | base64 | tr -d '\n')"
      - printf '{"auths":{"git.apps.jseba.dev":{"auth":"%s"}}}\n' "$AUTH_B64" > .docker/config.json
      - chmod 0600 .docker/config.json

  - name: build-apko-image
    image: cgr.dev/chainguard/apko@sha256:04091d503307c4218fe57975bf97db540494e9370a554d3df4695423cf1174e9
    environment:
      HOME: /tmp
      DOCKER_CONFIG: .docker
      SOURCE_DATE_EPOCH: "1766707200"
    entrypoint:
      - /usr/bin/apko
      - publish
      - --sbom=false
      - --cache-dir=.apko-cache
      - k8s/apps/woodpecker/toolchain/apko.yaml
      - "git.apps.jseba.dev/sebalabs/homelab-ci:v1-wolfi-base"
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

## Clean-Slate Rebuild Notes

- **Barman `serverName` generation**: Before any clean-slate `initdb` rebuild of `woodpecker-db`, increment `serverName` (`woodpecker-db-g1` → `woodpecker-db-g2`) in [postgres.yaml](postgres.yaml) so fresh timeline-1 WAL segments never collide with versioned objects retained in `s3://sebalabs-k8s-woodpecker-backups-530259686333/postgres`.
