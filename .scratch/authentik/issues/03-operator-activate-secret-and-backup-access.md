# Activate Authentik secret and backup access

Status: resolved
Type: task
Linear: [LAB-7](https://linear.app/sebalabs/issue/LAB-7/activate-authentik-secret-and-backup-access)
Blocked by: 02

Owner is the Google foundation/secret custodian with existing Omni access. Use the reviewed runbook from the blocking issue.

- Review and apply the cloud/IAM changes and the scoped ESO wiring. Generate a strong unique Authentik signing key privately, publish its value to the dedicated secret, and escrow the same key in protected off-cluster storage reachable during a cluster outage.
- Confirm the designated backup bucket/path, approved retention, backup and recovery objectives, and the workload and operator recovery permissions. Run the documented harmless bucket write/read check using an isolated test object and the intended workload identity.
- Handoff: record the secret version reference, namespace/Secret name, ESO Ready condition and expected key presence, backup destination/retention and access smoke result. Record the location/owner of the recovery instructions. Keep key material, tokens and passwords in the approved private store.
- PostgreSQL can proceed when backup access is verified. The Helm rollout also needs the synced stable signing key.

## Live plan for review

December 8, 2026. A full refresh-backed OpenTofu plan for Google project `project-1ddac4e9-eb29-4bf1-b5b` reported **10 to add, 1 to change, 0 to destroy**. It used a private copy of the existing encrypted foundation state from the endpoints worktree. The Kubernetes issuer and JWKS matched the saved state and the live federation provider.

| Change | Planned scope |
| --- | --- |
| Signing key | Create `kosmos-a-authentik-signing-key` and grant the Authentik ESO identity access to that secret. Grant the proposed custodian, `user:josh_gcp@jseba.dev`, version publishing and access on the same secret. The plan creates the container. Key material is published during activation. |
| Backup bucket | Create `gs://kosmos-a-authentik-backups-194267936710` in `US-CENTRAL1` with public access prevention, uniform IAM, seven-day minimum retention and seven-day soft delete. The `smoke/` lifecycle rule expires test objects after eight days. |
| Backup IAM | Create two custom roles and bind them at the backup bucket. `authentik/authentik-db` receives write and cleanup permissions. `authentik-restore/authentik-db-restore` and the proposed custodian receive read permissions. |
| Federation | Update the existing provider's `attribute_condition` to admit the ESO, writer, and restore subjects alongside the six existing subjects. |

The read refresh observed `etag` changes in the pilot ACME DNS, OpenBao seal, OpenBao CA issuer, and pilot ExternalDNS discovery IAM records. The plan scheduled zero changes to those records.

## Answer

Activation completed on December 8, 2026. The reviewed plan created ten resources and updated the federation provider. Cloud Storage initially rejected the three custom-role bindings during IAM propagation. A fresh plan from the advanced state contained only those three bindings and applied successfully. Live IAM matched the reviewed associations, and the final refresh-backed OpenTofu plan reported no changes.

| Handoff | Verified result |
| --- | --- |
| State | The authoritative encrypted state advanced on its original lineage in the endpoints worktree's `tofu/gcp` root. Use the Authentik-aware configuration with that state for future plans. |
| Signing key | `projects/194267936710/secrets/kosmos-a-authentik-signing-key/versions/1` is enabled. ESO reports `SecretSynced` for `authentik/authentik-signing-key`. The `AUTHENTIK_SECRET_KEY` bytes in Kubernetes match the pinned version. |
| ESO permission | Kubernetes SubjectAccessReviews confirmed ESO can request a token for `authentik/eso-gcpsm` and is denied for `authentik/default` and `authentik/authentik-db`. The preliminary `kubectl --as` check through Omni used the operator identity. |
| Key escrow | `Backups/Authentik/kosmos-a-authentik-signing-key.sops.json` in iCloud Drive, owned by the operator. macOS confirmed upload. The artifact uses the repository age recipients, and its decrypted bytes match the published key. Follow the [recovery runbook](../../../omni/authentik/README.md#escrow-and-publish-the-signing-key) to retrieve it. |
| Backup destination | `gs://kosmos-a-authentik-backups-194267936710/postgres` with Barman server name `authentik-db`. The private bucket enforces seven-day minimum retention and seven-day soft delete. The proposed Barman recovery window is 30 days. LAB-8 measures the achieved recovery point after installing PostgreSQL. |
| Backup access | The cluster writer created, listed, and read `smoke/83cd3aae-16e7-45b2-9bbd-8fbf411a0a15.txt`. The isolated restore identity read the same marker and received a write denial. The Google Cloud custodian, `josh_gcp@jseba.dev`, read the same bytes independently of the cluster. The smoke Jobs and temporary service accounts were removed. The bucket lifecycle expires the marker after eight days. |

The CloudNativePG deployment and database restore drill can proceed in LAB-8.
