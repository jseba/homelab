# Prepare Authentik secret delivery and off-cluster backup infrastructure

Status: resolved
Type: task
Linear: [LAB-6](https://linear.app/sebalabs/issue/LAB-6/prepare-authentik-secret-delivery-and-off-cluster-backup)
Blocked by: 01

Extend the existing `tofu/gcp` and `omni/secrets` patterns for Authentik. Prepare the reviewable Tofu and Kubernetes changes and document the console/IAM handoff for the operator.

- Use a dedicated Google Secret Manager secret for the persistent Authentik signing key and an `authentik` namespace-scoped ESO Store with its own federated service account and per-secret IAM. Map the payload to `AUTHENTIK_SECRET_KEY` in the workload Secret. This allows recovery without restoring in-cluster OpenBao first. CNPG will own its own DB app credential Secret.
- Prepare a dedicated off-cluster backup bucket or isolated equivalent, with backup/restore permissions and retention. Prefer keyless workload identity. For CNPG/Barman on Omni, validate non-GKE Google ADC/WIF support for the pinned plugin. If incompatible, document and implement the fallback contract for scheduled PostgreSQL-native encrypted backups and restore, and state the resulting RPO. Record nonsecret identifiers, expected permission checks and which values the operator must enter.
- Acceptance: rendered and reviewed changes and an operator runbook with commands, expected outputs, rollback, and key escrow/recovery. The runbook must say which inputs are needed and where to confirm delivery without printing payloads.

[Barman object store authentication](https://cloudnative-pg.io/plugin-barman-cloud/docs/object_stores/)

## Answer

Prepared the scoped signing-key and GCS backup resources in [the Google Cloud root](../../../tofu/gcp/authentik.tf), the namespaced [ESO store](../../../omni/secrets/authentik-store.yaml), and the [activation and recovery runbook](../../../omni/authentik/README.md). The proposed policy uses a 30-day Barman recovery window with a seven-day GCS deletion floor and seven-day soft delete. The Google Cloud custodian is an explicit plan input.

The OpenTofu configuration validated against the locked Google provider and passed a mocked IAM plan. Sixteen rendered resources and patches passed schema validation against the live Kubernetes and ESO schemas and the pinned CNPG and Barman CRDs. The Barman Cloud v0.16.0 sidecar exercised file-based external-account ADC and token refresh with simulated Google STS in an isolated container. The source for CNPG v1.30.1 and the plugin confirms the volume flows into both the backup sidecar and the recovery Job sidecar.

LAB-7 owns the real foundation plan and apply, key publication and escrow, ESO sync check, and live writer and read-only recovery access checks. LAB-8 owns WAL archival, scheduled backups, and the PostgreSQL restore test.
