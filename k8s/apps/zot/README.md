# Project Zot OCI Registry (`k8s/apps/zot/`)

Dedicated internal OCI registry and upstream pull-through cache for `kosmos-a` (`ADR 0004` / `LAB-160`), exposed privately at `https://registry.apps.jseba.dev` via `Gateway/private-workloads` (`172.16.80.17:443`).

## Architecture
- **Runtime ([workload.yaml](workload.yaml))**: Digest-pinned rootless `ghcr.io/project-zot/zot-linux-amd64:v2.1.24-nonroot` (`UID/GID 65532`, `replicas: 1`, `Recreate`, `PSA restricted`, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `RuntimeDefault` seccomp, `automountServiceAccountToken: false`).
- **Storage**: `100Gi` HA `piraeus-replicated` PVC (`zot-data` at `/var/lib/zot`) holding self-describing OCI Image Layouts (`dedupe: true`, `remoteCache: false`), embedded BoltDB search/metadata index, Trivy vulnerability DBs (`extensions.search.cve.trivy`), and boot-seeded Cosign public keys (`_cosign/`).
- **Bootstrap (`init-bootstrap`)**: Copies `ConfigMap/zot-cosign-pub` (`alias/sebalabs-k8s-oci-cosign` PEM) into `/var/lib/zot/_cosign/` and renders `/run/zot/config.json` (`0600`, in-memory `emptyDir`) injecting the Authentik OIDC `client_secret` from `Secret/zot-oidc-secret` without storing secrets in Git.
- **Tri-Modal Authentication**:
  - **Human SSO (`http.auth.openid`)**: Authentik `kosmos-zot` (`oidc/zot`); `zot-admins`/`platform-admins` map to `adminPolicy`, `forgejo-users` receive read access.
  - **Keyless CI Publishing (`http.auth.bearer.oidc`)**: Validates Kubernetes projected `ServiceAccount` JWTs from `https://oidc.apps.jseba.dev` (`audiences: ["zot"]`). `system:serviceaccount:woodpecker-registry-publish:oci-publisher` receives `["read", "create", "update"]` (zero `"delete"`) strictly on `production/sebalabs/**` gated by CEL `req.action != 'update' || req.tag == 'main'`.
  - **Authenticated Pulls (`http.auth.htpasswd`)**: Anonymous pulls denied (`disableAnonymousCatalog: true`). OpenBao `kv/services/zot/pull` syncs `Secret/zot-htpasswd` into `zot` and `.dockerconfigjson` `Secret/zot-oci-pull` mirrored via least-privilege `Role/zot-oci-pull-reader` (`resourceNames: ["zot-oci-pull"]`) into `woodpecker`, `woodpecker-runs`, `woodpecker-gitops-publish`, `woodpecker-registry-publish`, and `atlantis`.
- **Trust Tiers & Admission Guardrail ([admission-guardrail.yaml](admission-guardrail.yaml))**:
  - `production/<org>/<repo>/<image>:<tag>`: protected `main` keyless push + AWS KMS Cosign signed; keep `main`, `v*`, and last `20` `sha-*`.
  - `branches/<org>/<repo>/<image>:<tag>`: reserved read-only on Day 1 (`168h` TTL); hard-denied outside `woodpecker-runs` by `ValidatingAdmissionPolicy/zot-production-tier-guardrail`.
  - `cache/<upstream>/...`: Day-1 `onDemand: true` pull-through cache (`docker.io`, `ghcr.io`, `gcr.io`, `quay.io`, `cgr.dev`, `registry.k8s.io`; `720h` TTL with `keepUntagged`).
- **Observability & Network ([network-policy.yaml](network-policy.yaml), [monitoring.yaml](monitoring.yaml))**:
  - Default-deny `NetworkPolicy` + `CiliumNetworkPolicy` admitting Gateway ingress, Prometheus `/metrics` scraping, and CI/Atlantis pulls; egress limited to DNS, Authentik OIDC, and outbound HTTPS `443` (OIDC JWKS, Trivy DBs, upstream pull-through registries).

## Credential Rotation
- **Zot pull service account (`kv/services/zot/pull`)**: Increment `zot_pull_secret_version` in `tofu/openbao/zot_secrets.tf`, apply via Atlantis, force-sync `ExternalSecret/zot-htpasswd` and `zot-oci-pull` across `zot`, `woodpecker*`, and `atlantis`, then restart `deploy/zot` if htpasswd hot-reload does not pick up the new hash immediately.
- **Authentik OIDC secret (`oidc/zot`)**: Managed declaratively by `tofu/authentik/zot.tf`; restart `deploy/zot` after rotation so `init-bootstrap` re-renders `/run/zot/config.json`.
