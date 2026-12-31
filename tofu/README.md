# OpenTofu State Management & Root Boundaries

All OpenTofu roots in this repository store **client-side AWS KMS encrypted state** (`aes_gcm` + `alias/sebalabs-tofu-state`, enforced for both state and plans) in one out-of-band Amazon S3 bucket (`s3://sebalabs-tofu-state-530259686333`, `us-west-2`, native S3 lockfile `use_lockfile = true`):

| Root | Trust Tier | S3 State Key | SOPS Keys | Wrapper | Responsibilities |
| --- | --- | --- | --- | --- | --- |
| `tofu/aws-admin` | **Tier 0 (out-of-cluster ONLY)** | `aws-admin/terraform.tfstate` | Yes (`*.sops.json`) | `just tofu-aws-admin` | CloudTrail/alerts, K8s & GitHub OIDC + CloudFront JWKS, KMS keys (`openbao_seal`, `gitops_cosign`), `sebalabs/gitops-manifests` ECR & publisher/Flux roles, `apps.jseba.dev` DNS zone, `openbao`/`etcd` DR backup buckets, static bootstrap Secrets Manager payloads & core ESO roles, Atlantis IRSA roles & IAM permission boundaries. **Never managed in-cluster.** |
| `tofu/aws` | Tier 1 (workload) | `aws/terraform.tfstate` | None | `just tofu-aws` | Routine app AWS resources: app S3 backup buckets & CNPG backup/restore IRSA roles (`authentik`, `nautobot`, `seaweedfs`, `forgejo`, `woodpecker`), `forgejo-git-backup` write-only role, app ECR repos (`nautobot`, `cluster-autoscaler`), and app ESO roles. Reads Tier-0 OIDC/Secrets metadata via read-only `data` sources. |
| `tofu/openbao` | Tier 1 (in-cluster) | `openbao/terraform.tfstate` | None | `just tofu-openbao` | OpenBao KV v2 mounts (`kv/`, `oidc/`, `ci/`), Kubernetes auth roles, and least-privilege ACL policies. Defaults to read-only `openbao-tofu` on `plan`/`refresh` and `openbao-tofu-apply` on `apply`. |
| `tofu/authentik` | Tier 1 (in-cluster) | `authentik/terraform.tfstate` | None | `just tofu-authentik` | Authentik OAuth2 providers, applications, and OIDC client secret publishing to OpenBao `oidc/`. (Users, groups, and roles remain owned by `k8s/apps/authentik/rbac-blueprint.yaml`.) |
| `tofu/forgejo` | Tier 1 (in-cluster) | `forgejo/terraform.tfstate` | None | `just tofu-forgejo` | Declarative Forgejo CI bot accounts, org teams (`maintainers`, `platform-admins`, `oci-pull`, `oci-push`), repositories, `main` branch protection, and OpenBao `ci/` `_placeholder` scaffolding. |

## Security Invariants

- **Tier-0 / Tier-1 AWS boundary**: `tofu/aws-admin` stays strictly out-of-cluster via local AWS SSO (`sebalabs-admin`) + hardware `age`/YubiKey decryption so neither cluster compromise nor in-cluster Atlantis can mutate KMS root keys, OIDC federation, CloudTrail, GitOps Cosign publishers, DR backup buckets, or SOPS secrets.
- **Fail-closed live JWKS check (`tofu/aws-admin`)**: `just tofu-aws-admin` decrypts `tofu/aws-admin/tfvars.sops.json` into memory and compares `kubernetes_jwks_json` against the live cluster's `/openid/v1/jwks` before `plan`/`apply`/`refresh`, failing closed on mismatch or unreachable cluster. Run `just aws-refresh-jwks` after any Kubernetes signing key rotation (`AWS_TOFU_SKIP_LIVE_JWKS_CHECK=1` only for intentional offline operations).
- **Short-lived OpenBao tokens**: `tofu/openbao`, `tofu/authentik`, and `tofu/forgejo` wrappers ([tofu/lib/tofu-common.sh](lib/tofu-common.sh)) mint 10-minute Kubernetes ServiceAccount tokens (`--audience=openbao`), authenticate against `https://openbao.apps.jseba.dev`, and revoke the resulting OpenBao token in an `EXIT` trap.

## Out-of-Band State Bucket Bootstrap

Provisioned once out-of-band so no OpenTofu root owns its own state bucket or KMS state key:

```bash
just tofu-bootstrap-aws-state
```

Verify encrypted remote state objects (never plaintext):

```bash
for prefix in aws-admin aws openbao authentik forgejo; do
  aws --profile sebalabs-admin --region us-west-2 s3 cp \
    "s3://sebalabs-tofu-state-530259686333/$prefix/terraform.tfstate" - | \
    jq -e 'has("encrypted_data") and has("encryption_version") and (has("resources") | not)' >/dev/null
  echo "$prefix: encrypted OK"
done
```
