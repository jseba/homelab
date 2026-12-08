# Activate Authentik HTTPS and verify service recovery

Status: resolved
Type: task
Linear: [LAB-13](https://linear.app/sebalabs/issue/LAB-13/activate-authentik-https-and-verify-service-recovery)
Blocked by: 06, 08

Attach the Authentik service to the approved private HTTPS endpoint after bootstrap is complete. Verify the TLS chain, original host/scheme and redirects, readiness, permitted LAN/tailnet access, and that the setup path no longer enrolls a new initial administrator. Preserve the independent Omni access path.

- Run an isolated restore from an off-cluster post-bootstrap backup with the escrowed signing key and pinned app version. Use an isolated namespace and endpoint with automation/outbound notifications disabled as appropriate. Prove the restored Authentik deploys and its persisted configuration is present with read-only runtime checks. Provide the isolated login instructions and evidence for the operator to complete the credentialed check in the pilot issue. Record the measured recovery time, available restore point and any gaps.
- Acceptance: health and TLS synth checks plus backup failure monitoring have named owners, the restore procedure is reproducible, and the rollback runbook covers route removal and database restore after a schema-changing release. Preserve backups and retained PVCs during rollback.

[Backup and restore](https://docs.goauthentik.io/sys-mgmt/ops/backup-restore/) · [Monitoring](https://docs.goauthentik.io/sys-mgmt/ops/monitoring/)

## Activation preparation

The operator selected completion of [LAB-12](08-operator-bootstrap-admin.md) before route activation. The Authentik origin is persisted and initial setup is complete. The prepared route uses `authentik-server:80` and the `authentik-https` listener. Its Cilium ingress policy selects the Authentik server on TCP 9000. The Gateway's source range is `172.16.8.29/32`.

The pinned chart render changed only the trusted proxy CIDRs. The Helm preview and both server-side admission dry runs passed. The operator confirmed the fresh MFA login and recovery credential custody before activation.

The first live header check observed the same-node connection from `10.244.0.118`, the announcer's `CiliumInternalIP`. The route was withdrawn while updating Authentik's trusted peers. The Helm values include the reserved `ingress` addresses `10.244.0.26/32` and `10.244.1.6/32` and each announcer's `CiliumInternalIP`, `10.244.0.118/32` and `10.244.1.76/32`.

## Route activation

On December 8, 2026, Authentik Helm revision 3 rolled out the server and worker. The Gateway listener was Programmed with one route. The HTTPRoute reported Accepted and ResolvedRefs.

- The LAN resolver returned `172.16.80.17` and no AAAA record. The workstation at `172.16.8.29` got HTTP 200 from `/-/health/ready/` with TLS verification enabled. The root redirected to the normal login flow on `https://sso.jseba-auth.dev`, which returned HTTP 200.
- Authentik logged the canonical host, HTTPS scheme, and client `172.16.8.29` when the workstation supplied forged forwarded headers. A direct request from the former pilot host at `172.16.228.2` timed out at the VIP.
- `GET /setup` redirected to the normal login flow, and the initial setup executor returned `ak-stage-access-denied`. The independent Omni Kubernetes identity check and worker access succeeded. The disposable break-glass session was absent after cleanup.

[Application route and rollback](../../../omni/authentik/README.md#private-https-edge)

## Answer

### Authentik recovery drill

The December 8, 2026 drill restored the post-bootstrap Barman base backup `20261208T214504`, completed at `21:45:11Z`. The Google Cloud custodian verified `backup.info` and `data.tar.gz` in the off-cluster bucket. The read-only restore identity recovered through `lab13_20261208214613`, created at approximately `21:46:13Z` in WAL segment `000000010000000000000025`. The custodian verified the archived segment five seconds after requesting a WAL switch. The five-minute archive timeout plus upload lag governs ordinary shipping.

| Milestone | Time |
| --- | --- |
| Database became Ready after restore Cluster creation | 59 seconds |
| Isolated Authentik became Ready after starting Helm | 33 seconds |
| Restore Cluster creation to Authentik Ready | 4 minutes 46 seconds |
| Restore Cluster creation through app and loopback verification | 7 minutes 48 seconds, including staging and verification retries |

The iCloud age escrow decrypted and matched the live signing key byte for byte. The clone used that key, Authentik `2026.11.0`, and the restored CNPG database with hostname verification and TLS 1.3. A read-only database transaction verified the persisted canonical Base URL, the active `josh_admin` and `akadmin` accounts, a confirmed TOTP enrollment, pilot role assignment `2`, and dashboard grant `272`. On the Omni loopback forward, readiness and the login flow returned HTTP 200 and the initial-setup executor denied enrollment.

The clone ran without a Gateway route, worker, scheduled backup, or app egress beyond its database and cluster DNS. The checked restore covered PostgreSQL state and the signing key. Worker tasks and additional application media were outside this login drill. [Isolated restore and cleanup](../../../omni/authentik/README.md#restore-authentik-for-a-login-check) · [Schema rollback](../../../omni/authentik/README.md#roll-back-after-a-schema-changing-release)

After the operator verified the restored login, the isolated release, database, signing Secret, and runtime access objects were removed. The Local Path provisioner confirmed deletion of the disposable volume directory on `talos-ckb-axc`, and the clone's PVC and PV were gone. The three original production claims were still Bound with the same UIDs and PVs. The named WAL segment and source backup remained readable in Cloud Storage, and production Authentik returned readiness HTTP 200 over trusted HTTPS. The restore namespace, read-only credential and ObjectStore are available for future drills. [Credentialed check](10-operator-pilot-oidc.md#recovered-authentik-login)

### Monitoring

The scheduled HTTPS synthetic returned readiness HTTP 200 at `21:55:04Z` and verified the served certificate chain, hostname, and 89.9 days of remaining validity. It reaches the Gateway from inside the cluster. A separate request from the approved workstation verified trusted HTTPS through private DNS and the VIP.

Prometheus scraped all three production PostgreSQL instances successfully. The latest Barman backup timestamp matched the fresh verified backup. The four Authentik alert rules loaded, evaluated successfully, and were inactive in the healthy state. Nine Prometheus rule scenarios covered healthy and failed HTTPS checks, newer failed and superseded backups, stale backups, and healthy and stalled WAL. Josh owns the synthetic, backup and WAL checks. The Google Cloud recovery custodian is `josh_gcp@jseba.dev`. [Monitoring and response](../../../omni/authentik/README.md#monitoring)

The disposable TLS probe failed with `CERTIFICATE_VERIFY_FAILED`. A temporary rule based on the failed Job fired in Prometheus and reached Alertmanager with `cluster=kosmos-a`. Removing the failed Job cleared the alert with the rule still loaded. The temporary resources were removed. Alertmanager's only configured receiver is `null`, so alerts are visible in the monitoring stack and external notifications are disabled. The credentialed restore login is tracked separately in LAB-14.
