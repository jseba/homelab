# Approve the private Authentik hostname, DNS and certificate access

Status: resolved
Type: task
Linear: [LAB-9](https://linear.app/sebalabs/issue/LAB-9/approve-the-private-authentik-hostname-dns-and-certificate-access)
Blocked by: 01

Owner is the router/DNS and certificate custodian. Use the edge target and ownership found during the platform check.

- Approve the private hostname, address, client access and certificate trust model.
- Provide exact DNS-01 authorization or delegation and record the LAN DNS, routing and rollback responsibilities.
- Keep Kanidm available through the Authentik pilot and subsequent retirement.

## Answer

On December 8, 2026 Pacific, the operator selected `sso.jseba-auth.dev` for Authentik, `kanidm.jseba-auth.dev` for Kanidm through retirement, and `172.16.8.29/32` as the sole allowed Authentik pilot source. The workstation's `en0` holds that IPv4 address. The operator also approved the Kanidm domain rename and passkey re-enrollment.

### Kanidm migration

- The router's `kanidm` jail runs Kanidm 1.11.0. Its old exact LAN records pointed `sso.jseba-auth.dev` to `172.16.0.70` and `fd26:a8:6010::70`. Before the move, the old name served trusted HTTPS and the scoped automation account saw zero OAuth clients.
- Staged and issued the new Let's Encrypt certificate through the router's `_lego` client. Stopped Kanidm, saved the original database files, took an offline gzip backup, and restored it into a separate database. The restore completed both index phases and Kanidm initialized its query and identity server in `configtest` against the copy. The router retains the root-only rollback files at `/var/backups/kanidm-lab9.Zbeaup/cutover/`. The standalone verification subcommand hit `SchemaViolation(InvalidAttribute("class"))` on the first rehearsal; the first attempt restarted the original service before any rename.
- Ran `kanidmd domain rename`, installed the new domain/origin and TLS generation, and updated the router's exact dnsmasq A and AAAA records and renewal configuration. The renewal command recognized the new certificate and skipped issuance until due. The certificate expires on March 8, 2027 UTC.
- From the workstation, trusted HTTPS returned `true` for `/status` over IPv4 and IPv6, and `/ui/login` returned HTTP 200. The existing scoped automation token also returned HTTP 200 and zero OAuth clients. The private resolver returned both jail addresses for `kanidm.jseba-auth.dev`. The old name now falls through to the existing `10.0.0.12` wildcard with no AAAA answer.
- Enrolled passkeys are bound to the former origin. Affected users need to use their available recovery method and enroll passkeys at the new origin. The protected pre-cutover archive contains WebAuthn credentials. The operator can use the router's documented break-glass recovery procedure if necessary. [Kanidm domain rename](https://kanidm.github.io/kanidm/stable/domain_rename.html) · [Router recovery procedure](../../../ansible/README.md#break-glass-account-recovery)

### Authentik edge handoff

| Item | Approved configuration |
| --- | --- |
| HTTPS origin and edge | `https://sso.jseba-auth.dev`, existing Programmed Cilium Gateway `workload-gateway/private-workloads`, IPv4 VIP `172.16.80.17`, class `io.cilium/l2-announcer` |
| Pilot source | `172.16.8.29/32` only. LAB-10 replaces the current shared frontend source `172.16.228.2/32` and validates the allowed and denied clients. The router's Tailscale jail reports `NeedsLogin` and has no active subnet route. |
| Private address DNS | Router-managed dnsmasq `host-record` in `ansible/host_vars/router.yml` and forwarded through the workstation resolver `172.16.0.1`. LAB-10 publishes one exact A record to the VIP after trusted HTTPS works from the workstation with `--resolve`. The VIP is IPv4-only. |
| Public challenge DNS | Cloudflare `jseba-auth.dev` holds DNS-only `_acme-challenge.sso.jseba-auth.dev.` CNAME `_acme-challenge.authentik-sso.apps.jseba.dev.`, TTL 300. Both Cloudflare authoritative servers and the public resolvers `1.1.1.1` and `9.9.9.9` returned it. The router forwards this exact DNS-01 name to `1.1.1.1`. The workstation's private resolver at `172.16.0.1` also returned the CNAME after the forwarding rule was installed. |
| Issuance and renewal | cert-manager uses the existing `kosmos-pilot-acme` workload identity scoped to the Google Cloud DNS zone `kosmos-workload-apps`. LAB-10 prepares namespaced `authentik-lets-encrypt-staging` and `authentik-lets-encrypt` Issuers in `workload-gateway`, selecting `sso.jseba-auth.dev` with `cnameStrategy: Follow`. Existing account Secret references are `pilot-lets-encrypt-staging-account` and `pilot-lets-encrypt-account` in that namespace. Pair the Authentik issuer names and exact host in both admission policies. |
| Route and TLS | LAB-10 prepares a dedicated listener and certificate Secret in `workload-gateway` and an HTTPS route constrained to the approved backend namespace. Validate DNS-01 with staging before issuing the trusted production certificate. |

[cert-manager delegated DNS-01 domains](https://cert-manager.io/docs/configuration/acme/dns01/#delegated-domains-for-dns01)

### Rollback

- Authentik edge: withdraw the pilot route and listener, restore the reviewed frontend source range, remove the private Authentik A override, then remove the Authentik Certificate and Issuers and revert their exact admission entries. If abandoning Authentik issuance, remove the single delegated CNAME in Cloudflare and the challenge forwarding rule in the router inventory. Keep the Kanidm hostname and the existing Gateway's other listeners.
- Kanidm rename: the router's recorded backup contains `config.original`, `database/`, `backup.json.gz`, `dns.original`, the old TLS link targets, and the original ACME client, wrapper, marker and cron entry. If the approved rollback target is the former origin, first withdraw any Authentik publication and remove the public challenge delegation so Kanidm can renew there. Stop Kanidm, restore the original config, TLS links and database together, restore DNS and ACME configuration, then start and verify trusted HTTPS. Restoring the database returns accounts to the pre-cutover credential state.
