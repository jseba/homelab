# ADR 0003: Self-Hosted Forgejo, Woodpecker CI, Hardened Kubernetes Execution, and GitHub Break-Glass Recovery

* **Status**: Accepted
* **Date**: 2026-12-25
* **Linear Project**: `P-LAB-13` (`Git Forge & CI`, `LAB-125`)
* **Related**: `ADR 0001`, `LAB-58`, `LAB-88`

## Context

`kosmos-a` currently hosts its canonical Git repository (`jseba/homelab`, initialized with Git `object-format=sha256` per `LAB-88`) and its GitOps OCI publish pipeline (`.github/workflows/publish-gitops-oci.yml`) on GitHub. Both Layer-0 Flux (`k8s/bootstrap/`) and Layer-1 Argo CD (`k8s/apps/`) already reconcile the cluster from a single-layer, Cosign-signed OCI artifact in private AWS Elastic Container Registry (`oci://530259686333.dkr.ecr.us-west-2.amazonaws.com/sebalabs/gitops-manifests`), keeping cluster reconciliation decoupled from GitHub's Git server at pull time.

However, relying on GitHub for primary source hosting, pull-request validation, container image publishing, and everyday GitOps pushes leaves routine homelab engineering dependent on a commercial SaaS control plane, forces validation jobs onto ephemeral third-party runners far from our internal toolchain and SeaweedFS cache, and blocks private internal OCI builds (`homelab-ci`, `idrac-externalgrpc`) from living alongside the cluster that runs them. We now want a self-hosted Git forge, OCI/package registry, and Kubernetes-native CI platform running on `kosmos-a` while preserving the cluster's converged bare-metal security boundaries (`ADR 0001`), keeping `jseba/homelab` natively in `object-format=sha256`, and ensuring a full in-cluster forge or CI outage can never break Layer-0/Layer-1 bootstrap recovery (`LAB-58`, `LAB-88`).

## Decision Drivers

1. **Native Git `object-format=sha256` Compatibility (`LAB-88`)**: The forge, Git transport layers (HTTPS and SSH), and CI checkout plugins must natively support 64-character SHA-256 object IDs without rewriting `jseba/homelab` history or breaking local developer worktrees.
2. **Non-Profit / Permissive Governance & Lean Always-On Footprint**: Avoid commercial/VC-steered forks and multi-gigabyte monoliths on a 5-node always-on residential rack (`kcp01..03`, `kssd01`, `khdd01`) where baseline RAM and thermal headroom are finite.
3. **First-Party Kubernetes Execution & Platform Observability**: CI steps must execute as standard Kubernetes pods that automatically feed `/var/log/pods` into `logging-agents/vector` (without weakening `ValidatingAdmissionPolicy/logging-agents-vector`), carry per-step resource requests that drive elastic `cluster-autoscaler` (`kew01..03`) wakeups, and run Node-free OCI toolchain images without runtime `github.com` Action clones.
4. **Leap Micro 6.2 Host Integrity & Converged Control-Plane Isolation**: Preserve `ADR 0001`'s pure-RPM read-only `/usr` transactional Btrfs rollback invariant, Cilium `1.20.5`'s default BPF socket load balancing (`kubeProxyReplacement: true`), and `kcp01..03` `etcd` kernel isolation without introducing fragile out-of-tree runtime shims on Day 1.
5. **Least-Privilege Credential Separation & Zero Circular Bootstrap**: Untrusted PR/feature CI steps must never reach AWS ECR push credentials, AWS KMS Cosign signing keys, S3 backup buckets, OpenBao secrets, or control-plane namespaces, and Layer-0 Flux -> Layer-1 Argo CD recovery must remain 100% independent of in-cluster Forgejo and Woodpecker availability.

## Decision

### 1. Canonical Git Forge & OCI/Package Registry: `Forgejo`

We adopt **Forgejo** (governed by the non-profit `Codeberg e.V.`, licensed `GPLv3+`) as the canonical self-hosted Git forge and internal OCI/package registry on `kosmos-a`, running rootless under `PSA restricted` in namespace `forgejo` with its built-in Actions tab disabled (`[actions] ENABLED = false`).

| Candidate | Git `object-format=sha256` | Governance & License | Baseline Footprint | Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **Forgejo** | Native (`sha256` repos, UI, HTTPS/SSH, push mirrors) | Non-profit `Codeberg e.V.` (`GPLv3+`) | `~350 MiB` RAM (single Go binary + CNPG) | **Selected** |
| **Gitea** | Disqualified (incomplete/broken SHA-256 support) | Commercial `Gitea Ltd.` (`MIT` + enterprise features) | `~350 MiB` RAM | **Rejected** |
| **OneDev** | Disqualified (embedded **JGit** lacks `sha256` object format) | Single-vendor (`MIT` + enterprise) | `~1–2 GiB` JVM RAM | **Rejected** |
| **Gitness** | Disqualified (lacks native `sha256` repo support; narrower forge/mirror/OCI scope) | Commercial `Harness` (`Apache-2.0`) | `~300–500 MiB` RAM | **Rejected** |
| **GitLab CE** | Supported | Commercial open-core (`MIT` / `EE`) | `~6–8 GiB` baseline RAM (Puma, Sidekiq, Gitaly, Registry) | **Rejected** (excessive always-on memory/ops tax on 5-node core) |

* **Declarative Configuration**: Configure `app.ini` declaratively with `[actions] ENABLED = false` (making Woodpecker CI the single CI status and execution surface), native `object-format=sha256` repository creation enabled, `[mirror] ENABLED = true`, private-by-default repositories, and SSH clone domain `ssh.git.apps.jseba.dev`.
* **SSO**: Authenticate users via declarative Authentik OIDC (`tofu/authentik/forgejo.tf`, callback `https://git.apps.jseba.dev/user/oauth2/authentik/callback`) with admin group mapping and `client_secret` written directly into OpenBao `oidc/forgejo`, matching the `tofu/authentik/nautobot.tf` pattern.

### 2. Kubernetes-Native CI Engine: `Woodpecker CI` (`v3.x`)

We adopt digest-pinned **Woodpecker CI `v3.x`** (`Apache-2.0`, post-`CVE-2026-61549` release) as the cluster's CI engine in namespace `woodpecker`, authenticating via Forgejo OAuth2 (chained seamlessly to Authentik SSO) and reporting granular per-workflow commit statuses (`ci/woodpecker/<event>/<workflow>`) to Forgejo PRs and branch protections.

* **Why Woodpecker CI over Forgejo Actions**:
  * **First-party Pod-per-step Kubernetes backend**: Woodpecker natively schedules each workflow step as a Kubernetes Pod without relying on Forgejo Actions' experimental `plugin.v1alpha` runner protocol or `act_runner` container-daemon wrappers.
  * **Automatic Vector `/var/log/pods` log ingestion**: Step pods write CRI logs directly to `/var/log/pods`, where `logging-agents/vector` ingests them into VictoriaLogs automatically while preserving `ValidatingAdmissionPolicy/logging-agents-vector` (`k8s/apps/logging/vector-admission.yaml`).
  * **Native elastic R640 scaling**: Per-step CPU and memory requests let `cluster-autoscaler` (`idrac-externalgrpc`) wake sleeping elastic standby workers (`kew02` `U13` -> `kew03` `U15` -> `kew01` `U11` per `k8s/apps/cluster-autoscaler/autoscaler-config.yaml`) automatically during burst CI load and attach ephemeral `piraeus-replicated` workspace PVCs over VLAN 240 TCP.
  * **Node-free OCI steps & zero `github.com` runtime clones**: Workflows execute directly inside digest-pinned OCI step images (including an internal `git.apps.jseba.dev/sebalabs/homelab-ci` image matching `devenv.nix` tool versions) instead of cloning third-party Node.js Action repositories from `github.com` at runtime.
  * **Native SHA-256 Git checkout**: Digest-pinned `woodpeckerci/plugin-git` clones 64-character `object-format=sha256` repositories cleanly over internal Forgejo endpoints.

### 3. Hardened CI Runtime Isolation, Day-1 `gVisor` Deferral, & Rootless Builders

We defer **`gVisor` (`runsc`)** on Day 1 and instead enforce defense-in-depth Kubernetes, SELinux, network, and scheduling isolation for general CI execution in a dedicated `woodpecker-runs` namespace, while standardizing exclusively on rootless, daemonless build tools.

* **Why Day-1 `gVisor` (`runsc`) is Deferred**:
  * **Leap Micro 6.2 pure-RPM `/usr` integrity**: `ADR 0001` keeps OS, `containerd`, SELinux policies, and kernel packages inside read-only `/usr` managed solely by official RPMs so `transactional-update` + `health-checker` roll back atomically on Btrfs snapshots. Dropping out-of-tree `runsc` and `containerd-shim-runsc-v1` binaries into `/usr/local` breaks that pure-RPM rollback model or requires maintaining custom RPM builds across OS updates.
  * **Cilium default socket LB compatibility**: `kosmos-a` runs Cilium `1.20.5` with `kubeProxyReplacement: true` and default BPF socket-level load balancing (`k8s/bootstrap/cilium/values.yaml`). Enabling `gVisor`'s userspace `netstack` introduces networking/socket-LB friction and syscall overhead not justified for a single-tenant private homelab executing operator-owned repositories.
  * **Forward compatibility**: Kubernetes `RuntimeClass` remains a clean future opt-in (`backend_options.kubernetes.runtimeClassName`) if `kosmos-a` ever runs untrusted multi-tenant third-party code.
* **Layered Isolation Controls (`woodpecker-runs`)**:
  * **Pod Security Admission (`restricted`)**: `woodpecker-runs` enforces `pod-security.kubernetes.io/enforce: restricted`—every step pod runs `runAsNonRoot: true`, `UID/GID 1000`, `fsGroup: 1000` (on ephemeral `piraeus-replicated` workspace PVCs), `allowPrivilegeEscalation: false`, `RuntimeDefault` seccomp, and `capabilities.drop: ["ALL"]`.
  * **Host kernel & storage guardrails**: `SELinux Enforcing` (`container_t` MCS isolation via `enable_selinux = true` in `containerd`) and cluster-wide `ValidatingAdmissionPolicy/restrict-hostpath-volumes` (`ansible/roles/kubeadm_cluster/templates/hostpath-guardrail.yaml.j2`).
  * **Zero Kubernetes API identity (`CVE-2026-61549` mitigation)**: Default ServiceAccounts in `woodpecker-runs` set `automountServiceAccountToken: false`, and Woodpecker server/agent configuration plus admission policy block arbitrary `backend_options.kubernetes.serviceAccountName` overrides from pipeline YAML.
  * **Control-plane node affinity avoidance**: General step pods carry preferred node affinity favoring `kssd01` (always-on SSD worker) and elastic workers `kew01..03`, keeping routine builds off the converged `kcp01..03` `etcd` host kernels while preserving fallback schedulability during `kssd01` maintenance.
  * **Default-deny `CiliumNetworkPolicy`**: Permits only Forgejo clone/registry endpoints, SeaweedFS S3 (`seaweedfs-s3.seaweedfs.svc` for `woodpecker-cache`), cluster DNS, and external HTTPS (`443`), denying `kube-apiserver`, internal control-plane/admin namespaces (`openbao`, `argocd`, `flux-system`, `cluster-autoscaler`), LAN management networks, and iDRAC BMCs.
* **Rootless, Daemonless Builders**:
  * Standardize container and artifact builds strictly under `PSA restricted` (`UID 1000`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `SELinux Enforcing`) on **`oras`** (OCI manifest/artifact publishing), **`ko`** (Go binaries such as `services/idrac-externalgrpc`), and **Chainguard `apko`** (declarative Wolfi/APK OCI images such as `homelab-ci`).
  * Explicitly forbid privileged Docker-in-Docker (`DinD`) and rootless `BuildKit` (whose user-namespace/`fuse-overlayfs`/`CAP_SYS_ADMIN` requirements conflict with `PSA restricted` and `SELinux Enforcing`).
  * Defer `kaniko` Dockerfile builds until Leap Micro ships `containerd 2.x` with Kubernetes Pod User Namespaces (`hostUsers: false`): `containerd 1.7.33` rejects `hostUsers: false`, and Kaniko unpacks base image layers into `/` requiring in-container `UID 0` (incompatible with `PSA restricted` `runAsNonRoot: true`).

### 4. Storage, HA Databases, & Dual-Path Off-Cluster Backups

| Data Domain | Runtime Storage | HA & Encryption | Off-Cluster Backup & Recovery |
| :--- | :--- | :--- | :--- |
| **Forgejo DB** (`forgejo-db` in `forgejo`) | `piraeus-local-flash` (`autoPlace: 1`, `WaitForFirstConsumer`) | 3-instance HA CNPG PostgreSQL `17.12` across 3 always-on flash hosts, TLSv1.3 (`hostnossl` rejected), PDB, `enableSuperuserAccess: false` | Keyless AWS IAM OIDC / IRSA (`sebalabs-k8s-forgejo-backup` federated to `forgejo:forgejo-db` via `oidc.apps.jseba.dev`, Barman Cloud `s3Credentials.inheritFromIAMRole: true`) continuous WAL + daily `ScheduledBackup` to `s3://sebalabs-k8s-forgejo-backups-530259686333/postgres` (versioned, `AES256`, TLS-only, `BlockPublicAccess`, `prevent_destroy = true`, 30d Barman retention); clean-namespace PITR in `forgejo-restore` (`sebalabs-k8s-forgejo-restore` read-only role) |
| **Woodpecker DB** (`woodpecker-db` in `woodpecker`) | `piraeus-local-flash` | Same 3-instance HA CNPG PostgreSQL `17.12` + TLSv1.3 + PDB pattern | Keyless AWS IRSA (`sebalabs-k8s-woodpecker-backup` federated to `woodpecker:woodpecker-db`) Barman Cloud continuous WAL + daily `ScheduledBackup` to `s3://sebalabs-k8s-woodpecker-backups-530259686333/postgres`; clean-namespace PITR in `woodpecker-restore` (`sebalabs-k8s-woodpecker-restore` read-only role) |
| **Hot Bare Git Repositories** (`forgejo`) | `piraeus-replicated` (`autoPlace: 2`, `disklessOnRemaining: true`) | 2-way DRBD 9.1 flash replication over VLAN 240 TCP | Daily `PSA restricted` `CronJob` (`forgejo:forgejo-git-backup` assuming `sebalabs-k8s-forgejo-git-backup` via IRSA) creating deterministic bare-repo archives encrypted with only an **`age` public recipient key** (zero decryption private key stored in-cluster) and uploaded to `s3://sebalabs-k8s-forgejo-backups-530259686333/git-repos/` |
| **Git LFS, Attachments, Avatars, & Forgejo OCI/Package Registry** | In-cluster **SeaweedFS S3** (`khdd01`, `6×20 TB` `k8s-hdd-01` RAIDZ2) | Dedicated `forgejo-storage` bucket + scoped S3 identity over internal TLS (`seaweedfs-s3.seaweedfs.svc`, `seaweedfs-ca`) | Protected by RAIDZ2 redundancy; reproducible OCI artifacts and push-mirrored Git history avoid duplicating large mutable blob caches to AWS S3 |
| **Woodpecker CI Caches & Artifacts** | In-cluster **SeaweedFS S3** (`khdd01`) | Dedicated `woodpecker-cache` bucket + scoped S3 identity over internal TLS (`seaweedfs-ca`) | Ephemeral/rebuildable cache; excluded from AWS S3 backup scope |

* **Clean-Slate `initdb` Rule**: Matching `k8s/apps/seaweedfs/postgres.yaml` and `tofu/aws/backups.tf`, both `forgejo-db` and `woodpecker-db` increment their Barman `serverName` generation suffix (`-g1` -> `-g2`) before any clean-slate `initdb` rebuild so fresh timeline-1 WAL segments never collide with versioned objects retained in S3.
* **OpenBao Secret Isolation**: `tofu/openbao/policies.tf` binds `eso-openbao-forgejo` (`forgejo:eso-openbao`) exclusively to `oidc/data/forgejo` and `kv/data/services/forgejo/*`, and `eso-openbao-woodpecker` (`woodpecker:eso-openbao`) exclusively to `kv/data/services/woodpecker/*`, both trusting `openbao-ca` via namespace label `k8s.jseba.dev/openbao-ca: "true"`.

### 5. Private Network Exposure, Dedicated SSH L2 VIP, & Layer-0/Layer-1 Boundaries

* **Private LAN / Tailscale HTTPS (`172.16.80.17:443`)**:
  * Expose `https://git.apps.jseba.dev` (Forgejo Web UI, Git-over-HTTPS, OCI/package registry) and `https://ci.apps.jseba.dev` (Woodpecker UI/API) as new listeners on `Gateway/private-workloads` (`172.16.80.17`, `k8s/bootstrap/workload-endpoints/gateway.yaml`), preserving its restricted `loadBalancerSourceRanges` (trusted workstation + Tailscale subnet router `172.16.0.68/32` / `100.64.0.0/10`).
  * Extend both AWS Route 53 ACME `ValidatingAdmissionPolicy` maps (`sebalabs-acme-route53-issuers` and `sebalabs-acme-route53-challenges` in `k8s/bootstrap/workload-endpoints/https/route53-policy.yaml`, region `us-west-2`, `hostedZoneID: Z007954423FUHXI9D1JD9`) for `workload-gateway/forgejo-lets-encrypt{-staging,}` (`git.apps.jseba.dev`) and `workload-gateway/woodpecker-lets-encrypt{-staging,}` (`ci.apps.jseba.dev`), issuing staging-verified `RSA 3072` certificates (`forgejo-tls`, `woodpecker-tls`) in `workload-gateway`.
  * Neither Forgejo nor Woodpecker is exposed on public internet ingress (`172.16.80.20`).
* **Dedicated Cilium L2 SSH VIP (`172.16.80.19:22`)**:
  * `k8s/bootstrap/cilium/render.sh` pins Gateway API `v1.6.3` `standard-install.yaml`, which intentionally omits the experimental `TCPRoute` CRD. Rather than adopting experimental Gateway API CRDs in Layer-0, Git-over-SSH (`tcp/22`) is exposed at `ssh.git.apps.jseba.dev` via a dedicated `Service/forgejo-ssh` (`type: LoadBalancer`, `loadBalancerClass: io.cilium/l2-announcer`, `allocateLoadBalancerNodePorts: false`, matching trusted `loadBalancerSourceRanges`) bound to `CiliumLoadBalancerIPPool/forgejo-ssh` (`172.16.80.19/32`, pinned by `serviceSelector` to `forgejo/forgejo-ssh`).
  * `172.16.80.19` is allocated from the pre-reserved `172.16.80.17..24` workload VIP pool documented in `ansible/README.md` (with `172.16.80.17` assigned to `private-workloads` and `172.16.80.18` assigned to `openbao-private`) and verified unused via a wired ARP conflict probe on `router.int.jseba.dev` prior to Cilium L2 announcement.
  * LAN DNS (`ansible/host_vars/router.yml`) publishes `git.apps.jseba.dev` and `ci.apps.jseba.dev` -> `172.16.80.17`, `ssh.git.apps.jseba.dev` -> `172.16.80.19`, and `_acme-challenge.{git,ci}.apps.jseba.dev` public forward rules.
* **Argo CD `AppProject` Boundary (`LAB-58`)**:
  * Extend `AppProject/core-services` (`k8s/bootstrap/argocd/projects/core-services.yaml`) to permit destination namespaces `forgejo`, `forgejo-restore`, `woodpecker`, `woodpecker-restore`, `woodpecker-runs`, and `woodpecker-gitops-publish` while leaving every Layer-0 `!` namespace deny untouched.

### 6. Keyless `main`-Only AWS ECR Publishing, Interim KMS Cosign Signing, & GitHub Break-Glass Recovery

To publish and sign `k8s/` manifests to AWS ECR (`sebalabs/gitops-manifests`) from self-hosted CI without exposing push/signing credentials to PR jobs or creating a circular dependency during cold-cluster recovery, we split general CI from GitOps publishing and demote GitHub to a continuously synchronized break-glass mirror:

```text
[Developer Workstation (LAN / Tailscale)]
  │  git push (SHA-256) via https://git.apps.jseba.dev (172.16.80.17:443)
  │                      or ssh://ssh.git.apps.jseba.dev (172.16.80.19:22)
  ▼
[Forgejo — namespace: forgejo (piraeus-replicated + SeaweedFS S3 + CNPG HA)]
  │
  ├──(1) PR / feature CI webhook──▶ [Woodpecker General Agent -> namespace: woodpecker-runs]
  │                                   • PSA restricted, SELinux container_t, no SA token
  │                                   • Prefers kssd01 + elastic kew01..03 (off kcp01..03)
  │                                   • Zero AWS / ECR / KMS / OpenBao credentials
  │
  ├──(2) Protected main push──────▶ [Woodpecker Publisher Agent (role=gitops-publisher)]
  │                                   └─▶ namespace: woodpecker-gitops-publish (PSA restricted)
  │                                         • SA ecr-publisher -> IRSA (oidc.apps.jseba.dev)
  │                                         • IAM role: sebalabs-k8s-gitops-publisher
  │                                         • ECR push on sebalabs/gitops-manifests + KMS Cosign sign
  │                                         • tar --sort=name --mtime='@0' + oras push + cosign sign
  │                                                          │
  └──(3) Automated push-mirror────▶ [Private GitHub Mirror]  │
        (Contents-only fine PAT)     github.com/jseba/homelab│
                                      • on: push REMOVED     │
                                      • on: workflow_dispatch│ (Break-glass ONLY when
                                        (GitHub OIDC -> AWS  ├─ Forgejo/Woodpecker offline;
                                         ECR push + Cosign)  │  same KMS Cosign key)
                                                             ▼
                                    [AWS ECR: 530259686333.dkr.ecr.us-west-2.amazonaws.com/sebalabs/gitops-manifests]
                                                             │
                                      (Zero in-cluster Forgejo/Woodpecker dependency at pull time)
                                                             ▼
                                    [Layer-0 Flux (AWS IRSA + Cosign verify) ──▶ Layer-1 Argo CD (ESO ECRAuthorizationToken)]
```

* **Isolated `woodpecker-gitops-publish` Boundary**:
  * A dedicated minimal Woodpecker agent (`WOODPECKER_AGENT_LABELS=role=gitops-publisher`) holds namespace-scoped RBAC to create pods *only* in `woodpecker-gitops-publish` (`PSA restricted`), mounting a projected `sts.amazonaws.com` ServiceAccount token for `woodpecker-gitops-publish:ecr-publisher`.
  * `tofu/aws/oidc.tf` and `tofu/aws/ecr.tf` register `system:serviceaccount:woodpecker-gitops-publish:ecr-publisher` against the cluster's `oidc.apps.jseba.dev` IAM OIDC provider (CloudFront OAC + private S3 JWKS) to assume `sebalabs-k8s-gitops-publisher`, granting `ecr:GetAuthorizationToken` and scoped push actions (`BatchCheckLayerAvailability`, `BatchGetImage`, `CompleteLayerUpload`, `GetDownloadUrlForLayer`, `InitiateLayerUpload`, `PutImage`, `UploadLayerPart`) on `sebalabs/gitops-manifests` **only** (explicitly denied S3 backup buckets, AWS Secrets Manager, `sebalabs/nautobot`, and `sebalabs/cluster-autoscaler`).
  * A `ValidatingAdmissionPolicy` + Woodpecker protected/trusted pipeline settings enforce that the general agent cannot schedule into `woodpecker-gitops-publish` or reference `ecr-publisher`, and only protected `main`-branch publish pipelines can target `role=gitops-publisher`.
  * A strict `CiliumNetworkPolicy` on `woodpecker-gitops-publish` limits egress exclusively to Forgejo clone access, cluster DNS, and AWS STS / ECR / KMS HTTPS endpoints (`443`).
* **Unified AWS KMS Cosign Signing (`ECC_NIST_P256` Interim Baseline & PQC Migration Path)**:
  * Because public Sigstore Fulcio keyless OIDC does not trust self-hosted Kubernetes OIDC issuers (`oidc.apps.jseba.dev`), steady-state Woodpecker publishing (`sebalabs-k8s-gitops-publisher`) and break-glass GitHub Actions publishing (`sebalabs-github-gitops-publisher`) share a dedicated **AWS KMS asymmetric signing key** (`customer_master_key_spec = "ECC_NIST_P256"`, `key_usage = "SIGN_VERIFY"`, `ECDSA_SHA_256`, provisioned in `tofu/aws/kms.tf` with `kms:Sign`, `kms:GetPublicKey`, and `kms:DescribeKey` granted strictly to those two publisher roles).
  * Layer-0 Flux (`k8s/bootstrap/flux-system/oci-repository.yaml`) verifies every pushed digest uniformly against the exported KMS public key via `spec.verify.secretRef`, preserving uninterrupted Cosign verification across both steady-state Woodpecker publishes and break-glass GitHub publishes with zero static private signing keys in CI or in-cluster.
  * **Why `ECC_NIST_P256` is accepted strictly as an interim baseline**:
    * *Post-quantum ML-DSA deferred on upstream tooling*: Although AWS KMS natively supports FIPS 204 `ML_DSA_65` / `ML_DSA_87` (`ML_DSA_SHAKE_256`), upstream `cosign` (`awskms://`) and `fluxcd/source-controller:v1.10.3`'s embedded Cosign verifier do not yet ship GA FIPS 204 ML-DSA / Sigstore Bundle v2 verification.
    * *`ECC_NIST_P384` / `ECC_NIST_P521` blocked by Flux verifier hash hardcoding*: AWS KMS enforces strict curve-to-hash pairing (`P-384` → `ECDSA_SHA_384`, `P-521` → `ECDSA_SHA_512`), whereas `fluxcd/source-controller` currently hardcodes `crypto.SHA256` when loading static `secretRef` Cosign public keys (`fluxcd/source-controller#2266`), causing `P-384` and `P-521` KMS signatures to fail Flux verification with a hash mismatch.
    * *Symmetric KMS `HMAC_512` deferred*: While AWS KMS `HMAC_512` is quantum-resistant today with clean IAM `GenerateMac`/`VerifyMac` separation, Flux `OCIRepository.spec.verify` does not natively verify KMS HMACs without introducing a custom in-cluster verifier/promotion controller.
  * **Layer-1 Argo CD boundary**: Upstream Argo CD currently lacks native OCI signature verification (`argoproj/argo-cd#22609`), so Argo CD continues pulling `sebalabs/gitops-manifests:main` via `ECRAuthorizationToken` (`argocd:eso-aws`), protected by strict ECR IAM write isolation (`sebalabs-k8s-gitops-publisher` and `sebalabs-github-gitops-publisher` as sole writers) and CloudTrail `PutImage` auditing until upstream Argo CD adds native OCI verification or a verified-digest promotion gate is adopted.
  * **PQC rotation plan**: Once `cosign` (`awskms://`) and `fluxcd/source-controller` ship GA FIPS 204 ML-DSA verification (resolving `fluxcd/source-controller#2266` and PQC bundle support), provision a new `ML_DSA_65` / `ML_DSA_87` KMS key in `tofu/aws/kms.tf`, add its `.pub` entry alongside the `P-256` key in Flux's `secretRef` Secret for zero-downtime rollover, cut over both publishers, and retire the interim `ECC_NIST_P256` key.
* **Break-Glass GitHub Push Mirror (Zero Circular Bootstrap)**:
  * Forgejo continuously push-mirrors canonical repositories (`git push --mirror` on push plus periodic sync) to private `github.com/jseba/homelab` using a fine-grained Contents-only credential synced from OpenBao.
  * `.github/workflows/publish-gitops-oci.yml` removes its `on: push` trigger and retains **only** `on: workflow_dispatch` (preserving its existing keyless GitHub OIDC IAM role `sebalabs-github-gitops-publisher` pinned to immutable `sub` claim `repo:jseba@8493711/homelab@1484206901:ref:refs/heads/main` in `tofu/aws/variables.tf`). Steady-state mirrored commits never trigger racing duplicate ECR pushes.
  * During a full in-cluster Forgejo/Woodpecker outage or bare-metal cold rebuild, Layer-0 Flux (`sebalabs-k8s-flux-source-controller`) and Layer-1 Argo CD (`argocd:eso-aws` via `ECRAuthorizationToken`) continue converging from AWS ECR `sebalabs/gitops-manifests`; operators can push emergency fixes directly to private GitHub and dispatch `.github/workflows/publish-gitops-oci.yml` manually to push and KMS Cosign-sign `sebalabs/gitops-manifests:main`, then reconcile commit parity back into Forgejo upon recovery.

### 7. Explicit Non-Goals

* Enabling Forgejo's built-in Actions runner (`[actions] ENABLED = true`) or `plugin.v1alpha` runner shims.
* Installing Day-1 `gVisor` (`runsc`), privileged Docker-in-Docker (`DinD`), or rootless `BuildKit` on Leap Micro 6.2 hosts.
* Installing experimental Gateway API CRDs (`TCPRoute`) in Layer-0 to multiplex Git SSH onto `172.16.80.17`.
* Exposing Forgejo (`git.apps.jseba.dev`, `ssh.git.apps.jseba.dev`) or Woodpecker (`ci.apps.jseba.dev`) on public internet ingress (`172.16.80.20`).
* Pointing Layer-0 Flux or Layer-1 Argo CD directly at in-cluster Forgejo Git or OCI endpoints instead of out-of-cluster AWS ECR `sebalabs/gitops-manifests`.
* Maintaining a custom in-cluster OCI verification/promotion controller on Day 1 solely to work around Flux's lack of native KMS `HMAC_512` / `ML_DSA_*` support or `fluxcd/source-controller#2266`.
* Storing `age` backup decryption private keys, Cosign private signing keys, or static AWS IAM access keys (`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`) inside `kosmos-a`.

## Consequences

* **Positive**: Brings canonical SHA-256 Git hosting, OCI/package storage, and Kubernetes-native CI onto `kosmos-a` under non-profit/permissive governance at a fraction of GitLab CE's memory footprint; integrates cleanly with Vector `/var/log/pods` logging, SeaweedFS S3, Authentik SSO, CNPG Barman Cloud S3 HA backups, AWS IRSA (`oidc.apps.jseba.dev`), Route 53 ACME policies, and elastic R640 autoscaling; preserves Leap Micro 6.2's pure-RPM `/usr` rollback model and Cilium's default socket LB; preserves native Layer-0 Flux Cosign verification across both steady-state Woodpecker and break-glass GitHub publishes while isolating ECR push and KMS signing credentials from PR builds; and retains an always-ready off-cluster break-glass recovery path via private GitHub and AWS ECR.
* **Trade-Offs Accepted**: Operating two focused applications (Forgejo + Woodpecker CI) with separate 3-instance CNPG clusters and namespaces adds modest manifest and S3 backup-bucket surface area over an all-in-one monolith; accepting an interim classical AWS KMS `ECC_NIST_P256` Cosign signing key (`tofu/aws/kms.tf`) trades post-quantum signature resistance on Day 1 for native `fluxcd/source-controller` compatibility (forced by `fluxcd/source-controller#2266` blocking `P-384`/`P-521` and upstream Cosign/Flux lacking GA FIPS 204 `ML_DSA_*` support, with zero-downtime key rollover planned once upstream PQC lands); Layer-1 Argo CD remains protected by ECR IAM write isolation rather than native OCI signature checks (`argoproj/argo-cd#22609`); deferring `gVisor` limits `woodpecker-runs` to trusted/operator-owned repositories until an opt-in `RuntimeClass` is introduced; allocating `172.16.80.19` consumes one of the seven reserved workload VIPs (`172.16.80.17..24`) for Git SSH; and rootless `ko`/`apko`/`oras` pipelines disallow Docker-socket build idioms in favor of explicit OCI build steps.
