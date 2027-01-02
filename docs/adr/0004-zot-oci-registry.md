# ADR 0004: Dedicated Project Zot OCI Registry, Keyless OIDC CI Publishing, KMS Cosign Verification, and Upstream Pull-Through Caching

* **Status**: Accepted
* **Date**: 2026-12-31
* **Linear Project**: `P-LAB-15` (`OCI Registry`, `LAB-151`), `P-LAB-16` (`OCI Registry Enhancements`)
* **Related**: `ADR 0001`, `ADR 0003`, `LAB-58`, `LAB-88`

## Context

`ADR 0003` enabled Forgejo's built-in `[packages]` registry at `https://git.apps.jseba.dev` (backed by in-cluster SeaweedFS S3 bucket `forgejo-storage`) as a low-friction Day-1 target for rootless internal container builds (`sebalabs/homelab-ci`, `sebalabs/atlantis`, and `sebalabs/woodpecker-openbao-bridge`). As explicitly anticipated in `k8s/apps/woodpecker/README.md` (*"Until a dedicated OCI registry replaces Forgejo's built-in container registry..."*), operating a Git forge's embedded package registry as the cluster's primary OCI service introduces six concrete architectural and operational limitations:

1. **Coarse Org-Wide Static Bot PATs & Missing Tag Immutability**: Forgejo scopes packages to the `sebalabs` organization rather than per-repository policies, cannot prevent organization `Owners` from pushing or overwriting tags directly, and forbids minting PATs via PAT-authenticated OpenTofu providers. Enforcing least-privilege CI access required creating synthetic human accounts (`forgejo-ci-pull`, `forgejo-ci-push`), maintaining an out-of-band shell script (`scripts/provision-forgejo-oci-push.sh`), storing long-lived static push tokens in OpenBao (`kv/services/woodpecker/registry-push`), and granting `forgejo-ci-push` write access across *every* package under `sebalabs/*` with zero push-once immutability on `sha-*` or `v*` tags.
2. **Coupled Blast Radius & Single-Pod Data-Path Proxy**: Because `seaweedfs-s3.seaweedfs.svc.cluster.local:8333` uses internal TLS (`seaweedfs-ca`), Forgejo must run with `SERVE_DIRECT = false` (`k8s/apps/forgejo/workload.yaml`), streaming every multi-hundred-MiB layer upload and pull through the single 1-replica `forgejo` pod (`Strategy: Recreate`). Restarting or upgrading Forgejo simultaneously interrupts Git transport, PR webhooks, Woodpecker OAuth2 login, and cluster/CI OCI image pulls.
3. **No Upstream Pull-Through Caching**: Forgejo serves only explicitly pushed artifacts. Every CI step and cold elastic worker wakeup (`kew01..03`) pulls upstream images (`cgr.dev`, `ghcr.io`, `gcr.io`, `docker.io`, `quay.io`, `registry.k8s.io`) directly over WAN, subject to public rate limits and transient upstream outages.
4. **Opaque Garbage Collection & Tag Retention**: Frequent CI builds (`:sha-<12>`, `:main`) and multi-stage `apko` + `crane append` workflows (which push and delete temporary `:sha-<12>-wolfi-base` / `:sha-<12>-base` tags) lack declarative retention policies and observable, windowed online S3 blob garbage collection.
5. **No Native Vulnerability Scanning or Cryptographic Signature Verification**: Forgejo performs zero CVE introspection (requiring external CI scanning that misses newly disclosed CVEs in already-built images) and cannot cryptographically verify Cosign signatures against trusted public keys.
6. **Decoupling OCI Artifacts from Future Non-OCI Package Formats**: While `kosmos-a` may eventually host non-OCI language or OS packages (e.g., RPMs, Wolfi/Alpine APKs, or PyPI wheels), bundling universal package protocols into one service forces heavy JVM/Python monoliths with weaker OCI v1.1 and workload-identity primitives. Selecting a best-in-class dedicated OCI registry first avoids compromising container security and supply-chain ergonomics.

## Decision Drivers

1. **Keyless OIDC Workload Identity for CI Publishing**: Eliminate static registry push secrets (`forgejo-oci-push`) from OpenBao and Kubernetes `Secret`s by authenticating `woodpecker-registry-publish` directly with short-lived projected Kubernetes `ServiceAccount` OIDC JWTs (`https://oidc.apps.jseba.dev`), matching `woodpecker-gitops-publish`'s keyless AWS IRSA model (`ADR 0003`).
2. **Cryptographic Cosign Verification & Isolated Signing Trust**: Sign internal OCI images with a dedicated hardware/cloud-backed asymmetric key inaccessible to PR pipelines and strictly separate from Layer-0/Layer-1 `alias/sebalabs-k8s-gitops-cosign` (so an image publisher can never forge a `sebalabs/gitops-manifests` signature), and verify signature validity cryptographically inside the registry against the trusted public key—not merely checking whether *some* signature artifact is attached.
3. **S3-as-Single-Source-of-Truth & Single-Stage GitOps**: Store self-describing OCI Image Layouts directly on in-cluster SeaweedFS S3 (`khdd01` RAIDZ2) with zero dual-state PostgreSQL/S3 PITR coupling and 100% declarative configuration rendered on first pod boot without imperative post-boot API scripts.
4. **Vendor-Neutral Governance, `PSA restricted`, & Pure-RPM Host Integrity**: Uphold `ADR 0001` (zero out-of-tree binaries in read-only `/usr` on openSUSE Leap Micro 6.2; `SELinux Enforcing`; `PSA restricted`) and `ADR 0003` (Linux Foundation / CNCF `Apache-2.0` governance without proprietary EULAs, telemetry, or component caps).
5. **Zero Circular Cold-Cluster Bootstrap**: Keep Layer-0 Flux and Layer-1 Argo CD manifest reconciliation (`sebalabs/gitops-manifests`) and cold-recovery dependencies (`sebalabs/cluster-autoscaler`, `sebalabs/nautobot`) anchored in AWS ECR so an in-cluster OCI registry outage never blocks bare-metal cluster recovery (`LAB-58`).

## Decision

### 1. Dedicated Cloud-Native OCI Registry: `Project Zot` (`v2.1.x`)

We adopt **Project Zot** (`project-zot/zot`, CNCF Sandbox, licensed `Apache-2.0`) as the dedicated internal OCI registry and upstream pull-through cache on `kosmos-a`, exposed privately at `https://registry.apps.jseba.dev` in namespace `zot` and retiring Forgejo's built-in `[packages]` registry (`[packages] ENABLED = false`).

| Candidate | Machine Push Auth | Cosign Verification | State & Backing Store | Governance & License | Baseline Footprint | Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Project Zot (`v2.1.x`)** | **Keyless OIDC JWT** (`http.auth.bearer.oidc` + CEL) | **Cryptographic public-key check** (`extensions.trust`) | **S3 single source of truth** (pure OCI layout + derived BoltDB cache; zero Postgres) | CNCF / Linux Foundation (`Apache-2.0`) | `~200–450 MiB` RAM (1 static Go binary; `~1.5–2 GiB` burst limit for Trivy) | **Selected** |
| **Harbor (`v2.14+`)** | Static/rotatable Robot Account secrets (`goharbor/harbor`) | Presence-only pull gate (no built-in public-key crypto check) | Dual-state (3-node CNPG Postgres + Redis + S3; requires coordinated PITR) | CNCF Graduated (`Apache-2.0`) | `~1.6–2.4 GiB` RAM (6–7 Deployments + CNPG + Redis) | **Runner-Up / Rejected** (lacks native keyless OIDC push & crypto Cosign check; adds dual-state DB/S3 PITR surface) |
| **Project Quay** | Static Robot Accounts | External admission check | Dual-state (Quay PG + Clair v4 PG + Redis + S3) | Red Hat open-source (`Apache-2.0`) | `~4–6+ GiB` RAM | **Rejected** (OpenShift-centric SCC friction under `PSA restricted`; heavy dual-DB stack) |
| **CNCF Distribution (`v3`)** | Basic `htpasswd` or external token server | None | S3 blobs (single upstream per proxy instance) | CNCF Sandbox (`Apache-2.0`) | `~60–100 MiB` RAM | **Rejected** (no UI, no CVE scanning, no native OIDC/CEL RBAC or retention engine) |
| **Pulp 3 (`pulp_container`)** | Static RBAC credentials | None | Postgres + Redis + S3 (`pulp-api`/`content`/`worker`s) | Community / Red Hat (`GPLv2+`) | `~2.2–3.5 GiB` RAM | **Rejected** (multi-format curation complexity unwarranted for pure OCI registry role) |
| **Sonatype Nexus CE** | Static roles/tokens | None in free tier | Postgres + S3 + JVM | Proprietary CE EULA (`v3.77+`, **40k component / 100k req/day write-block cap**) | `~3.5–4.5 GiB` JVM RAM | **Disqualified** (proprietary cap/telemetry violates `ADR 0003` Driver #2) |
| **Forgejo `[packages]`** | Org-wide static bot PAT (`forgejo-ci-push`) | None | Forgejo CNPG + SeaweedFS S3 (`SERVE_DIRECT = false`) | Codeberg e.V. (`GPLv3+`) | Shared with `forgejo` pod | **Retiring** (coarse org scope, no proxy cache, no Trivy/Cosign/immutability) |

* **Runtime Hardening & Availability Posture (`k8s/apps/zot/`)**:
  * Run digest-pinned rootless **`ghcr.io/project-zot/zot-linux-amd64:*-nonroot`** under `pod-security.kubernetes.io/enforce: restricted` (`runAsNonRoot: true`, `UID/GID 1000` or `65532`, `fsGroupChangePolicy: OnRootMismatch`, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `RuntimeDefault` seccomp, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false`).
  * Deploy as a 1-replica `Deployment` (`strategy.type: Recreate`, `remoteCache: false`) using embedded **BoltDB** on a `20Gi` `piraeus-replicated` PVC (`zot-cache` mounted at `/var/lib/zot`). Accepting a brief `~5–15s` reschedule window during `03:00–05:00 UTC` `kured` rolling reboots avoids running Redis and a SipHash-sharded `StatefulSet` (`cluster.members`) while preserving a clean path to multi-replica scale-out if ever needed.
* **Storage Architecture (`LAB-160` Implementation Update — `piraeus-replicated` PVC for Embedded Trivy)**:
  * During `LAB-160` implementation, verifying `project-zot/zot@v2.1.24` (`pkg/cli/server/root.go`) surfaced an upstream validation check that explicitly rejects enabling embedded Trivy (`extensions.search.cve`) whenever a remote `storage.storageDriver` (`s3`) is configured (`"failed to enable cve scanning due to incompatibility with remote storage, please disable cve"`).
  * To retain in-process Trivy CVE scanning alongside ZUI and cryptographic Cosign verification without standing up an external scanner service, Zot stores its OCI Image Layout, embedded BoltDB index, Trivy DBs, and `_cosign` public keys directly on a **`100Gi` HA `piraeus-replicated` PVC (`zot-data` mounted at `/var/lib/zot`)** (`dedupe: true`, `remoteCache: false`, zero CNPG database, zero SeaweedFS S3 proxy dependency). The unused `zot` SeaweedFS S3 identity / `kv/services/zot/s3` secret provisioned in `LAB-156` will be retired during `LAB-163` cleanup.
* **Enabled Zot Extensions, Retention, & Windowed Online GC**:
  * **`ui` (`ZUI`) & `search`**: Serves the web explorer and GraphQL API with **Aqua Trivy** compiled in-process (background vulnerability scanning + periodic DB updates; pod memory limit sized to `2Gi` above a `384Mi` request to absorb Trivy layer-scan bursts cleanly).
  * **`trust`**: Enables cryptographic `cosign: true` verification against declaratively seeded `.pub` keys.
  * **`metrics` & `log`**: Exposes Prometheus `/metrics` (`ServiceMonitor/zot` + `PrometheusRule/zot` in `monitoring`) and emits structured JSON stdout/audit logs automatically ingested by `logging-agents/vector` into VictoriaLogs.
  * **Retention & Online GC**: Configures per-tier retention policies matching the registry's three top-level trust prefixes—retaining `main` and `v*` indefinitely plus the `20` most recently pushed `sha-*` tags across `production/**` (`keepUntagged: false`), expiring ephemeral branch tags older than `168h` (`7d`) across reserved `branches/**` (`pushedWithin: "168h"`, `keepUntagged: false`), and retaining recently pulled digests across `cache/**` (`pulledWithin: "720h"`, `keepUntagged: true`)—paired with non-blocking online garbage collection (`gc: true`, `gcDelay: "2h"`, `gcInterval: "24h"`) and bucket-wide blob deduplication (`dedupe: true`).

### 2. Trust-Tier Path Hierarchy, Tri-Modal Identity Model, & CEL Tag Immutability

To separate signed release artifacts, future ephemeral PR/branch test images, and upstream mirrors cleanly as `sebalabs` expands beyond a single monorepo, all Zot repository paths are partitioned under three top-level trust-tier prefixes:

| Trust Tier | Canonical URI Pattern | Tag & Lifecycle Rules | Day-1 Write Policy & Cluster Admission |
| :--- | :--- | :--- | :--- |
| **Production** | `registry.apps.jseba.dev/production/<org>/<repo>/<image>:<tag>` *(e.g., `production/sebalabs/homelab/homelab-ci`)* | `:main` mutable pointer; `:sha-<12>` and `:v*` strictly push-once immutable; KMS Cosign signed; keep `main`/`v*` + last `20` `sha-*` | **Protected `main` only** (`woodpecker-registry-publish:oci-publisher`, zero `"delete"` verb); **admitted** in all cluster namespaces |
| **Branches** *(Reserved)* | `registry.apps.jseba.dev/branches/<org>/<repo>/<image>:<tag>` *(branch/PR slug encoded in `<tag>`, e.g., `:pr-42-sha-<12>`)* | Branch/PR slug kept in `<tag>` (avoiding `feat/foo` slash depth shifts, uppercase OCI regex failures, and per-branch ZUI repo sprawl); `168h` TTL | **Locked read-only on Day 1** (zero tokens in `woodpecker-runs` until Follow-Up #2); **hard-denied** outside `woodpecker-runs` by `ValidatingAdmissionPolicy` |
| **Upstream Cache** | `registry.apps.jseba.dev/cache/<upstream>/<path>:<tag\|digest>` | Lazy `onDemand: true` pull-through mirror; `720h` unused TTL (`keepUntagged: true`) | Hydrated automatically by Zot `extensions.sync`; **admitted** in cluster namespaces |

* **Fail-Closed Cluster Admission Guardrail (`ValidatingAdmissionPolicy/zot-production-tier-guardrail`)**: Enforce across every namespace except `woodpecker-runs` that any pod `containers`, `initContainers`, or `ephemeralContainers` image referencing `registry.apps.jseba.dev/` must begin with `registry.apps.jseba.dev/production/` or `registry.apps.jseba.dev/cache/`—categorically blocking `registry.apps.jseba.dev/branches/*` from ever running in Layer-0 or Layer-1 production namespaces with zero external admission webhook pods.

Zot unifies three distinct authentication flows without installing out-of-tree binaries onto Leap Micro 6.2 hosts or storing static CI push tokens:

```text
[Human Operator (LAN / Tailscale)]
  │  Browser login via Authentik OIDC (kosmos-zot -> oidc/zot)
  │  • zot-admins / platform-admins -> adminPolicy; forgejo-users -> read
  ▼
[Project Zot — https://registry.apps.jseba.dev (Gateway/private-workloads 172.16.80.17:443)]
  ├── Tiers: /production/<org>/<repo>/<img:tag> | /branches/<org>/<repo>/<img:br-tag> | /cache/<upstream>/...
  ├── Authoritative OCI Layout (dedupe: true) ──▶ [SeaweedFS S3: bucket zot-storage (TLS seaweedfs-ca)]
  └── Derived BoltDB / Trivy / _cosign ─────────▶ [PVC/zot-cache (piraeus-replicated, 20Gi)]
  ▲                                      ▲
  │ (1) Authenticated Read-Only Pulls    │ (2) Keyless Protected-Branch Push & KMS Sign (production/**)
  │ • OpenBao kv/services/zot/pull       │ • Namespace: woodpecker-registry-publish (PSA restricted)
  │   {username, token, htpasswd}        │ • SA: oci-publisher (automountServiceAccountToken: false)
  │ • ESO -> Secret/zot-htpasswd (zot)   │ • MutatingAdmissionPolicy injects ONLY onto publish-*:
  │ • ESO -> Secret/zot-oci-pull         │     1. /projected/zot/token (aud: "zot", exp: 3600s)
  │   (woodpecker*, atlantis)            │        -> init-zot-docker-config renders tmpfs $DOCKER_CONFIG
  │ • Anonymous access DENIED            │        -> Zot http.auth.bearer.oidc verifies via oidc.apps.jseba.dev
  │ • ValidatingAdmissionPolicy blocks   │        -> Scoped strictly to production/sebalabs/** (zero delete;
  │   branches/* outside woodpecker-runs │           CEL freezes all tags except floating main)
  │                                      │     2. /projected/aws/token (aud: "sts.amazonaws.com")
  │                                      │        -> IRSA role sebalabs-k8s-oci-publisher
  │                                      │        -> AWS KMS alias/sebalabs-k8s-oci-cosign (ECC_NIST_P256)
  │                                      │        -> cosign sign -> Zot _cosign cryptographic verification
[kubelet & General CI Step Pods]       [Woodpecker Registry Publisher Agent (!role=registry-publisher)]
```

1. **Keyless CI Publishing (`http.auth.bearer.oidc`)**:
   * Configure `http.auth.bearer` (`realm: "https://registry.apps.jseba.dev/zot/auth/token"`, `service: "registry.apps.jseba.dev"`) with an `oidc` trust entry for `issuer: "https://oidc.apps.jseba.dev"` (`audiences: ["zot"]`), validating `claims.iss == "https://oidc.apps.jseba.dev"` and mapping `username: "claims.sub"` via CEL.
   * In `woodpecker-registry-publish` (`k8s/apps/woodpecker/registry-publisher-policy.yaml`), replace `Secret/forgejo-oci-push` completely with `ServiceAccount/oci-publisher` (`automountServiceAccountToken: false`).
   * `MutatingAdmissionPolicy/woodpecker-registry-publish-defaults` injects a projected `serviceAccountToken` (`audience: "zot"`, `expirationSeconds: 3600`) at `/projected/zot/token` **strictly onto non-clone `publish-*` step containers**, paired with a rootless `init-zot-docker-config` initContainer writing an in-memory (`emptyDir.medium: Memory`) `/run/zot-auth/config.json` (`DOCKER_CONFIG=/run/zot-auth`). Distroless and shell-less builders (`ko`, `crane`, `oras`, `cosign`) automatically exchange the projected JWT against `/zot/auth/token` with zero static push secrets in OpenBao or `etcd`.
2. **Offline Layer Assembly & Strict Push-Once CEL Tag Immutability (Zero CI `delete` Permission)**:
   * Rather than weakening Zot's immutability rules to preserve `crane push` + `crane append` + `crane delete` of temporary remote base tags (`:sha-<12>-wolfi-base`, `:sha-<12>-base`), multi-layer `apko` pipelines (`homelab-ci`, `atlantis`, and `k8s/apps/woodpecker/toolchain/build.sh`) assemble `.out/base.tar` + `.out/extra-layer.tar` **offline on disk** into `.out/image.tar` inside an unprivileged build step via a deterministic Python stdlib helper (`scripts/append-oci-layer.py`, `mtime=0` gzip/tar headers, updating `rootfs.diff_ids` and manifest metadata) validated by `crane validate --tarball .out/image.tar` before `publish-*` executes a single `crane push .out/image.tar "$IMAGE_REPO:sha-$short_sha"` and `crane tag ... main`. This also upgrades PR validation (`toolchain-validate.yaml`, `atlantis-image-validate.yaml`) to validate the final assembled tarball.
   * Because CI never pushes or deletes temporary tags, `http.accessControl.repositories["production/sebalabs/**"]` **omits `"delete"` completely**—granting `system:serviceaccount:woodpecker-registry-publish:oci-publisher` strictly `["read", "create", "update"]` gated by an exception-free CEL condition:
     ```cel
     req.action != "update" || req.tag == "main"
     ```
   * Only the floating `:main` pointer may be updated; **every other tag (`:sha-<12>`, `:v*`, or arbitrary tags) under `production/**` is strictly push-once immutable and undeletable by CI**, with old `sha-*` cleanup owned solely by Zot's internal retention scheduler. Meanwhile, `http.accessControl.repositories["branches/sebalabs/**"]` grants **zero write permissions on Day 1**, keeping `woodpecker-runs` completely token-free until branch-image workflows are introduced.
3. **Human SSO (`http.auth.openid`)**:
   * Provision a confidential `Authentik` OAuth2/OIDC provider (`tofu/authentik/zot.tf`, `client_id = "kosmos-zot"`, redirect `https://registry.apps.jseba.dev/zot/auth/callback/openid`, `client_secret` written to OpenBao `oidc/zot` and synced via `ExternalSecret/zot-oidc-secret`), mapping Authentik `groups` (`zot-admins` / `platform-admins` -> `adminPolicy`; `forgejo-users` -> read access across `production/**`, `branches/**`, and `cache/**`) and enabling `extensions.apikey` for interactive workstation CLI sessions if needed.
4. **Authenticated Cluster & CI Step Pulls (`http.auth.htpasswd`)**:
   * Deny anonymous pulls (`anonymousPolicy` omitted) even behind private LAN ingress.
   * Store a single high-entropy read-only pull credential `{username: "zot-pull", token, htpasswd}` in OpenBao `kv/services/zot/pull` (storing the pre-salted bcrypt `htpasswd` line alongside `token` so periodic 15-minute ESO refreshes never regenerate random bcrypt salts or churn `etcd`).
   * Sync `Secret/zot-htpasswd` into `zot` (`zot-pull` granted `["read"]` on `**`, plus `["create"]` on `cache/**` if pull-through on-demand hydration requires it—or anonymous/pull-triggered `onDemand` sync) and mirror `.dockerconfigjson` (`Secret/zot-oci-pull`) into `woodpecker`, `woodpecker-runs`, `woodpecker-gitops-publish`, `woodpecker-registry-publish`, and `atlantis`, keeping Leap Micro 6.2 hosts free of out-of-tree `kubelet` credential-provider binaries.

### 3. Dedicated AWS KMS Cosign Signing (`alias/sebalabs-k8s-oci-cosign`) & Declarative Truststore

To cryptographically sign and verify internal OCI images without coupling image builds to Layer-0/Layer-1 GitOps manifest trust or exposing `openbao` network egress to CI pods:

* **Isolated KMS Key & Keyless IRSA Role (`tofu/aws-admin/`)**:
  * Provision a dedicated asymmetric KMS key **`alias/sebalabs-k8s-oci-cosign`** (`key_usage = "SIGN_VERIFY"`, `customer_master_key_spec = "ECC_NIST_P256"`, `prevent_destroy = true`) and IAM role **`sebalabs-k8s-oci-publisher`** federated to `https://oidc.apps.jseba.dev` (`aud = "sts.amazonaws.com"`, `sub = "system:serviceaccount:woodpecker-registry-publish:oci-publisher"`).
  * Scope `sebalabs-k8s-oci-publisher` strictly to `kms:Sign`, `kms:GetPublicKey`, and `kms:DescribeKey` on `alias/sebalabs-k8s-oci-cosign` **only**—zero permissions on `alias/sebalabs-k8s-gitops-cosign`, AWS ECR, S3 backup buckets, or Secrets Manager.
  * `MutatingAdmissionPolicy/woodpecker-registry-publish-defaults` injects `/projected/aws/token` (`audience: "sts.amazonaws.com"`) and `OCI_COSIGN_KMS_KEY=awskms:///arn:aws:kms:us-west-2:530259686333:alias/sebalabs-k8s-oci-cosign` onto `publish-*` steps (`publish-sign-*` executing `cosign sign --yes --key "$OCI_COSIGN_KMS_KEY" "registry.apps.jseba.dev/production/sebalabs/<repo>/<image>@$digest"` and verifying signature round-trip).
* **Why `ECC_NIST_P256` is Required for Zot Verification (Matching `ADR 0003`)**:
  * Upstream Zot's Cosign verifier (`pkg/extensions/imagetrust/cosign.go`, `GetPublicKeyVerifier`) loads public keys via `sigstoreSigs.LoadVerifier(key, crypto.SHA256)` with a hardcoded `crypto.SHA256` digest—the exact same Sigstore Go API constraint as `fluxcd/source-controller#2266`. Because AWS KMS binds `ECC_NIST_P384` to `ECDSA_SHA_384` and `ECC_NIST_P521` to `ECDSA_SHA_512`, `P-384`/`P-521` KMS signatures fail Zot's `VerifyCosignSignature` with a digest mismatch.
  * `ECC_NIST_P256` (`ECDSA_SHA_256`) is therefore adopted as the interim classical baseline, with zero-downtime dual-key rollover to FIPS 204 `ML_DSA_65` / `ML_DSA_87` planned once upstream `cosign` (`awskms://`) and `project-zot/zot` ship GA PQC verifier support.
* **Declarative Boot-Time Public-Key Seeding**:
  * When `storage.remoteCache` is `false`, Zot's `imagetrust` extension selects `PublicKeyLocalStorage`, reading PEM public keys directly from `{storage.rootDirectory}/_cosign/` (`/var/lib/zot/_cosign/`).
  * Commit the exported `alias/sebalabs-k8s-oci-cosign` public key PEM in `ConfigMap/zot-cosign-pub` (`k8s/apps/zot/`) and copy it atomically into `/var/lib/zot/_cosign/` inside Zot's `init-bootstrap` container on every pod start—eliminating imperative `POST /v2/_zot/ext/cosign` bootstrap calls and ensuring cryptographic verification (`isSigned: true`, `isTrusted: true` in ZUI/GraphQL) converges automatically on clean-slate rebuilds.

### 4. Day-1 Pull-Through Proxy Caching (`extensions.sync`)

We enable Zot's **`extensions.sync`** (`onDemand: true`, `tlsVerify: true`, `"compat": ["docker2s2"]`, exponential retry backoff, and referrer/signature syncing) on Day 1 under explicit `/cache/<upstream>/...` namespaces:

| Upstream Registry | Zot Pull-Through Prefix | Auth Strategy |
| :--- | :--- | :--- |
| `https://registry-1.docker.io` (`docker.io`) | `registry.apps.jseba.dev/cache/docker.io/<org>/<repo>` | Optional authenticated pull credentials (`kv/services/zot/upstream-auth`) to avoid anonymous Docker Hub rate limits |
| `https://ghcr.io` | `registry.apps.jseba.dev/cache/ghcr.io/<org>/<repo>` | Anonymous (optional token support in `credentialsFile`) |
| `https://gcr.io` | `registry.apps.jseba.dev/cache/gcr.io/<project>/<repo>` | Anonymous |
| `https://quay.io` | `registry.apps.jseba.dev/cache/quay.io/<org>/<repo>` | Anonymous |
| `https://cgr.dev` | `registry.apps.jseba.dev/cache/cgr.dev/<org>/<repo>` | Anonymous public images (`chainguard/*`); optional `chainctl` pull token if needed |
| `https://registry.k8s.io` | `registry.apps.jseba.dev/cache/registry.k8s.io/<path>` | Anonymous |

* **Day-1 Explicit Opt-In, Phase-2 Host `hosts.toml` Mirrors**: On Day 1, host `/etc/containerd/certs.d` on Leap Micro 6.2 nodes remains untouched so Layer-0 bootstrap and node daemonsets retain zero dependency on Zot while cache behavior, retention (`keepUntagged: true`), and S3 throughput are validated via explicit `registry.apps.jseba.dev/cache/...` references. Transparent `containerd` `hosts.toml` mirrors (with automatic upstream fallback via `server = "https://..."` in `ansible/roles/leap_micro_node`) remain an explicit Phase-2 opt-in.

### 5. Private Ingress, Layer-0/Layer-1 Boundaries, & Forgejo `[packages]` Retirement

* **Private LAN / Tailscale Exposure (`172.16.80.17:443`)**:
  * Add `zot-https` (`registry.apps.jseba.dev`, TLS secret `zot-tls`, restricted to `HTTPRoute`s in namespace `zot`) on `Gateway/private-workloads` (`k8s/bootstrap/workload-endpoints/gateway.yaml`), preserving its trusted workstation + Tailscale `loadBalancerSourceRanges` (never exposed on public `172.16.80.20`).
  * Extend both `sebalabs-acme-route53-issuers` and `sebalabs-acme-route53-challenges` (`k8s/bootstrap/workload-endpoints/https/route53-policy.yaml`) for `workload-gateway/zot-lets-encrypt{-staging,}` -> `registry.apps.jseba.dev`, issue staging-verified `RSA 3072` `Certificate/zot` (`zot-tls`), and publish `registry.apps.jseba.dev` -> `172.16.80.17` plus `_acme-challenge.registry.apps.jseba.dev` in `ansible/host_vars/router.yml`.
  * Permit destination namespace `zot` in `AppProject/core-services` (`k8s/bootstrap/argocd/projects/core-services.yaml`) without altering any Layer-0 `!` namespace deny.
* **Retiring Forgejo `[packages]` Post-Cutover**:
  * After `production/sebalabs/homelab/{homelab-ci,atlantis,woodpecker-openbao-bridge}` are published, KMS-Cosign-signed, verified in Zot, and digest-pinned across `.woodpecker/` and `k8s/apps/` (bridged via dual `forgejo-oci-pull,zot-oci-pull` pull secrets during migration to prevent bootstrap deadlocks), set `[packages] ENABLED = false` in `k8s/apps/forgejo/workload.yaml` (`has_packages = false` in `tofu/forgejo/repositories.tf`).
  * Retire `forgejo-ci-pull`, `forgejo-ci-push`, `oci-pull`, `oci-push` (`tofu/forgejo/{users,teams}.tf`), `scripts/provision-forgejo-oci-push.sh`, `Secret/forgejo-oci-{pull,push}`, and OpenBao `kv/services/woodpecker/{registry,registry-push}`.

### 6. Explicit Non-Goals

* Moving Layer-0/Layer-1 `sebalabs/gitops-manifests` (or cold-recovery `sebalabs/cluster-autoscaler` / `sebalabs/nautobot`) out of AWS ECR into in-cluster Zot, which would introduce a circular cold-boot dependency (`LAB-58`).
* Installing out-of-tree `kubelet` `CredentialProviderConfig` binaries onto Leap Micro 6.2 hosts (`ADR 0001`).
* Deploying Redis or a multi-replica SipHash-sharded `StatefulSet` (`cluster.members`) for Zot on Day 1.
* Projecting Zot push tokens into `woodpecker-runs` or opening write permissions on `branches/**` on Day 1 before a workflow actively requires ephemeral branch-image pushes.
* Enabling transparent node-wide `/etc/containerd/certs.d/*/hosts.toml` rewrites on Day 1 prior to validating Zot `sync` cache stability.
* Hosting non-OCI package protocols (RPM, Alpine APK, PyPI, npm, Cargo, OpenTofu modules) inside Zot; future non-OCI formats will be evaluated separately without compromising the OCI registry.
* Enforcing registry-layer pull-blocking CVE gates inside Zot (vulnerability and signature enforcement belong in Woodpecker CI validation, `ValidatingAdmissionPolicy/zot-production-tier-guardrail`, and digest-pinned GitOps manifests).

### 7. Follow-Ups (`P-LAB-16` — `OCI Registry Enhancements`)

1. **Per-Repo / Per-Branch OIDC JWT Issuer in `woodpecker-openbao-bridge` (`LAB-152`)**: Because Kubernetes `ServiceAccount` tokens (`oidc.apps.jseba.dev`) attest only to `namespace` + `serviceaccount`—and upstream Woodpecker `v3.x` does not yet mint native job OIDC tokens (`woodpecker-ci/woodpecker#4837`)—extend `woodpecker-openbao-bridge` (which already verifies Woodpecker's Ed25519 HTTP-signed pipeline context fail-closed) with a lightweight OIDC JWT minting endpoint (or brokered OpenBao `identity/oidc/token/*` role) emitting verified `org`, `repo`, `branch`, `event`, and `pr` claims. Adding this issuer to Zot's `http.auth.bearer.oidc` list lets CEL policies enforce cryptographic **per-repository and per-branch** write isolation across `branches/<org>/<repo>/**` and `production/<org>/<repo>/**` as additional repositories join `sebalabs`.
2. **Deferred `branches/**` Token Projection in `woodpecker-runs` (`LAB-159`)**: Keep `woodpecker-runs` completely token-free on Day 1 (`ADR 0003`). Once multi-step PR smoke-testing of candidate container images is needed, update `MutatingAdmissionPolicy/woodpecker-runs-psa-restricted-defaults` to inject short-lived branch push credentials (preferably backed by `LAB-152`'s job-scoped JWT) **strictly** onto `publish-branch-*` step containers—keeping `clone`, `lint`, `test`, and `build-*` steps at zero registry write credentials—and enable write rules on `branches/sebalabs/**` using branch-slugged tags (`:pr-<num>-sha-<12>` / `:br-<slug>-sha-<12>`).
3. **Phase-2 Transparent Host `containerd` `hosts.toml` Mirrors & Optional Spegel P2P (`LAB-153`)**: After validating Day-1 `registry.apps.jseba.dev/cache/<upstream>/...` hit/miss behavior and SeaweedFS S3 throughput, manage `/etc/containerd/certs.d/*/hosts.toml` declaratively via `ansible/roles/leap_micro_node` (retaining upstream `server = "https://..."` fallback), and evaluate pairing Zot with **Spegel** stateless P2P node-cache mirroring to accelerate cold `kew01..03` elastic worker wakeups.
4. **Post-Quantum (`FIPS 204 ML-DSA`) KMS Cosign Key Rollover (`LAB-154`)**: Execute zero-downtime dual-key rollover from interim `ECC_NIST_P256` (`alias/sebalabs-k8s-oci-cosign`) to `ML_DSA_65` / `ML_DSA_87` once upstream `cosign` (`awskms://`) and `project-zot/zot` (`pkg/extensions/imagetrust/cosign.go`) ship GA PQC signature verification.
5. **Dedicated Non-OCI Package Service (`LAB-155`)**: Evaluate a focused companion service when non-OCI package formats (Leap Micro RPMs, Wolfi/Alpine APKs, PyPI wheels, or OpenTofu modules) are required, keeping OCI and non-OCI concerns decoupled.

## Consequences

* **Positive**: Eliminates long-lived static OCI push credentials from OpenBao and Kubernetes via `oidc.apps.jseba.dev` projected ServiceAccount JWTs; enforces CEL push-once tag immutability on `sha-<12>` and `v*` digests; adds isolated AWS KMS Cosign signing (`alias/sebalabs-k8s-oci-cosign`) with real cryptographic public-key verification and embedded Trivy CVE visibility in ZUI; caches upstream OCI images locally on `khdd01` SeaweedFS S3; decouples OCI registry availability and S3 blob streaming from Forgejo; and adds zero PostgreSQL/Redis operational or AWS Barman backup surface area (`~200–450 MiB` baseline RAM, automatic S3 state reconstruction on clean-slate rebuild).
* **Trade-Offs Accepted**: Single-replica Zot (`Strategy: Recreate`, embedded BoltDB cache) incurs a brief `~5–15s` reschedule blip when `kured` drains its host node during `03:00–05:00 UTC` maintenance windows; embedded in-process Trivy scanning shares the `zot` pod's `2Gi` memory limit rather than isolating scans in separate worker pods; `ECC_NIST_P256` is required as an interim classical KMS signing curve until upstream `cosign` and `zot` (`pkg/extensions/imagetrust/cosign.go` hardcoded `crypto.SHA256`) ship GA FIPS 204 ML-DSA support; and `kubelet` pulls retain one ESO-synced read-only `htpasswd` secret (`zot-oci-pull`) to preserve Leap Micro 6.2's pure-RPM host invariant.
