# Approve Kanidm transition and service retirement after the Authentik pilot

Status: resolved
Type: task
Linear: [LAB-15](https://linear.app/sebalabs/issue/SEB-15/human-approve-kanidm-transition-and-service-retirement-after-the)
Blocked by: 10

Follow-up after initial deployment. Owners are the identity, router and application custodians. Reconcile the preflight inventory with live Kanidm usage, including undeclared OIDC clients, groups, service accounts and other consumers. The repo catalog alone cannot prove the server is unused.

- If there are consumers, agree on per-app issuer/callback/claim mappings, credential rotation, user re-enrollment or migration where supported, recovery access, owner signoff and rollback. Create and link per-app change issues as needed. Preserve the original issuer and DNS during validation and the agreed rollback window.
- If Kanidm is unused, record the evidence and take the straightforward retirement path. After migration and the rollback window (if applicable), confirm protected backup retention and authorize narrowly scoped cleanup of the Kanidm jail, DNS/PF/ACME and OpenTofu integration. Keep the initial Authentik hostname stable unless a separately planned issuer change is required.
- Handoff: document consumer signoffs or evidence of zero consumers, owners for cleanup, recovery checks and retirement decision. Keep Omni independent of the workload IdP.

## Consumer and recovery inventory

The December 8, 2026 Pacific reconciliation found no configured application consumers. LAB-14 proved Grafana's Authentik login and local administrator fallback. Grafana and Authentik returned HTTP 200 over trusted HTTPS during the inventory, and the Kubernetes operator authenticated via the Sidero Omni issuer. [Grafana pilot evidence](10-operator-pilot-oidc.md#viewer-access-for-authentik-users)

| Evidence | Result |
| --- | --- |
| Repository and live cluster | The pre-retirement catalog at `fa664af:tofu/kanidm/resources.auto.tfvars` declared zero OAuth clients. The live workload specs, Pods, HTTPRoutes, Ingresses, and nonsecret ConfigMaps contained no references to the Kanidm hostname, API base paths, or jail addresses. |
| Live Kanidm API | The existing `tofu-kanidm` credential saw zero OAuth resource servers, zero SCIM applications, and zero sync accounts. It saw one person, nine groups, and two service accounts including `anonymous`. Those counts reflect that credential's visibility. |
| Complete database inventory | The pre-rename and post-rename snapshots each contained 94 live entries. Neither contained OAuth resource-server, application, sync, LDAP, or RADIUS entries. Each contained one person with stored passkeys, 34 groups, and four service accounts. The only nonbuilt-in group was `tofu-kanidm-admins`. The only service account with a stored API token was `tofu-kanidm`. |
| Router runtime and logs | Kanidm 1.11.0 has IPv4 and IPv6 HTTPS listeners on jail port 8443. A socket snapshot showed no established client connections. Available post-rename daemon logs showed management requests and no OAuth protocol paths. The log and cluster checks cover their observed sources and time window. |
| Service access | Trusted HTTPS passed from the workstation over IPv4 and from the router directly to the jail over IPv6. The workstation had no route to the private Kanidm IPv6 prefix. The router publishes both exact Kanidm records. |

The latest online archive at inventory time was `backup-2026-12-08T22:00:00.658494032Z.json.gz`. Its SHA-256 is `473b99c3f879913211e014eeb83bf98ec675457bb7b64415732f26e9c8ae4a0b`. A separate database restored from that archive with Kanidm 1.11.0 and passed `configtest`. The temporary database was removed after the check. The live daemon PID and configuration digest matched before and after. The root-owned pre-rename archive at `/var/backups/kanidm-lab9.Zbeaup/cutover/backup.json.gz` passed gzip validation. Both recovery points were included in the iCloud archive below. [Kanidm backup requirements](https://kanidm.github.io/kanidm/stable/backup_and_restore.html) · [Router backup runbook](../../../ansible/README.md#backups)

## Retirement scope for review

1. The identity custodian confirms the observed lack of application consumers and owns retention of the post-rename snapshot, pre-rename rollback set, and recovery materials. The repository's active and primary worktrees did not contain a Kanidm OpenTofu state file. Confirm whether a separate authoritative copy exists before retiring the management integration. Preserve the administrator's recovery material and note the one management API token in the retirement inventory.
2. During the approved reversible retirement window, stop Kanidm while preserving its DNS, PF mappings, certificates, and protected database. Coordinate router convergence and renewal jobs during the window. Verify the Authentik and Grafana endpoints and independent Omni access. If a dependency surfaces, restart the retained jail at `kanidm.jseba-auth.dev` and verify trusted HTTPS with that consumer.
3. After the agreed window and protected backup signoff, the router custodian removes the Kanidm jail from Bastille desired state and retires the `router_kanidm` role, exact DNS A and AAAA records, Kanidm PF redirects, and dedicated ACME cron and files. The identity custodian retires the scoped Kanidm API credential and archives the OpenTofu catalog and any authoritative state before removing its active integration. Preserve the shared `jseba-auth.dev` DNS behavior, Authentik issuer and DNS-01 delegation, Grafana endpoint, and Omni authentication.

## Answer

The operator approved the unused-service retirement on December 8, 2026 Pacific and owns the age-encrypted archive in iCloud Drive at `Backups/Kanidm/kanidm-retirement-20261209T021225Z.tar.gz.sops.json`. The archive uses all three repository age recipients. macOS confirmed upload, and the iCloud copy decrypted and passed archive, manifest, and database digest checks before the jail was destroyed.

| Recovery material | Verification |
| --- | --- |
| iCloud ciphertext | SHA-256 `cb0b0e78b3a3c544cbec1c1b32cf46fdb06f9fc27011e9c7ea9a70ddd0186cbf` |
| Final database | SHA-256 `08dad5ccc4670c2fe49d084358b35c98bcb7a66e2446b6ae994165d2ff81ee5e`. The offline snapshot restored on Kanidm 1.11.0 to an isolated database and passed `configtest`. |
| Earlier recovery points and runtime | Recent online snapshots, the pre-rename rollback set, the exact `kanidm-server-1.11.0_1` package, jail and TLS settings, and router DNS, PF, and ACME artifacts. |
| Management history | The archive contains the router role, Kanidm OpenTofu catalog, and encrypted credentials and state key at pre-retirement commit `fa664afc2aedbb27fb2cf6360c8c5f2269ac62cd8c640d203e1a6a7e9cdd62a9`. The inspected OpenTofu roots used local state and contained no state file. |

The router withdrawal stopped Kanidm, removed its exact DNS records and PF redirects, and disabled certificate renewal. Bastille then destroyed the jail and both dedicated ZFS datasets. The dedicated ACME scripts, credentials and artifacts, and the superseded router-local recovery copies were removed after escrow verification. Kanidm rejected the revoked OpenTofu API token with HTTP 401. The Cloudflare token had also been used for Authentik's DNS-01 delegation, so its removal was scoped to the Kanidm files. The repository cleanup removes the Bastille jail declaration, Ansible role, encrypted Kanidm-only host variables, and OpenTofu root and command. Router playbook syntax checks passed for production and staging.

After destruction the approved workstation received trusted HTTPS 200 responses from Authentik readiness and Grafana health. Grafana started OAuth authorization at Authentik, the two HTTPRoutes reported Accepted and ResolvedRefs, and Omni authenticated independently with `system:masters`. After the LAN resolver cache expired, the former Kanidm hostname returned the existing wildcard A address `10.0.0.12` and no AAAA record. The public Authentik ACME delegation still resolved and no Kanidm TXT challenge was present. [Router recovery runbook](../../../ansible/README.md#retired-kanidm-recovery)
