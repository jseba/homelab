# Initial Authentik deployment in Kosmos

Omni provides independent cluster administration and recovery. Run Authentik inside `kosmos-a` as the identity provider for general workloads. Start with a private, noncritical pilot and keep the existing Kanidm endpoint available through the pilot and any subsequent migration.

## Dependencies and decisions

- Authentik needs PostgreSQL, plus the server and worker delivered by the official Helm chart. Use separately managed CloudNativePG PostgreSQL with verified persistent storage and backups outside the cluster. Use `local-path-ssd` with database replication across three workers if capacity and topology are verified. The documented `piraeus-hgst` class has a single diskful backend. Redis ceased to be a dependency in 2025.10. [Kubernetes installation](https://docs.goauthentik.io/install-config/install/kubernetes/) · [CNPG guide](https://docs.goauthentik.io/install-config/cloudnative-pg/) · [Redis removal](https://docs.goauthentik.io/releases/2025.10/)
- Keep the stable Authentik signing key in a dedicated Google Secret Manager secret delivered through a scoped External Secrets Store. Use existing federated identity patterns and off-cluster escrow so recovery can start without extending OpenBao's current namespace-scoped policy or relying on in-cluster storage for the restore inputs. Keep database backups in a separate off-cluster destination. [Backup and restore](https://docs.goauthentik.io/sys-mgmt/ops/backup-restore/)
- Use `sso.jseba-auth.dev` for Authentik and keep Kanidm available at `kanidm.jseba-auth.dev` through retirement. Start with the operator’s LAN workstation at `172.16.8.29/32`, the existing private Cilium Gateway VIP `172.16.80.17`, and cert-manager DNS-01 under the scoped Cloud DNS identity. [LAB-9](issues/05-operator-confirm-private-endpoint.md) · [Gateway requirements](https://docs.goauthentik.io/install-config/install/kubernetes/) · [Proxy requirements](https://docs.goauthentik.io/install-config/reverse-proxy/)
- Use a supported stable Authentik release and pin chart and images during rollout. Set the canonical HTTPS base URL, keep the deployment internal for human bootstrap, then activate its client route. Defer SMTP, uploads and separate outposts until a use case requires them. [Release notes](https://docs.goauthentik.io/releases/) · [Base URL configuration](https://docs.goauthentik.io/install-config/configuration/#authentik_web__base_url)
- Authentik is ready for broader adoption after the private HTTPS path, recovery drill and one noncritical OIDC pilot succeed. Verify independent Omni access during acceptance. Inventory actual Kanidm use before any migration or retirement.

## Work order

1. Verify platform capabilities and Kanidm consumers.
2. Prepare secrets and backups, then have the cloud custodian activate access.
3. In parallel with cloud work, have the DNS/certificate custodian approve the origin and prepare the private edge.
4. Deploy PostgreSQL, then install the Authentik server and worker for private bootstrap.
5. Have the identity operator initialize Authentik and verify admin recovery.
6. Activate HTTPS and exercise an off-cluster restore. Have the app and identity operators validate restored login and complete one OIDC pilot.
7. Assess Kanidm migration and retirement after the pilot.

## Linear issues

1. [SEB-5 · Verify Kosmos prerequisites for in-cluster Authentik](https://linear.app/sebalabs/issue/SEB-5/verify-kosmos-prerequisites-for-in-cluster-authentik)
2. [SEB-6 · Prepare Authentik secret delivery and off-cluster backup infrastructure](https://linear.app/sebalabs/issue/SEB-6/prepare-authentik-secret-delivery-and-off-cluster-backup)
3. [SEB-7 · Activate Authentik secret and backup access](https://linear.app/sebalabs/issue/SEB-7/human-activate-authentik-secret-and-backup-access)
4. [SEB-8 · Deploy dedicated PostgreSQL and verify off-cluster backups](https://linear.app/sebalabs/issue/SEB-8/deploy-dedicated-postgresql-and-verify-off-cluster-backups)
5. [SEB-9 · Approve the private Authentik hostname, DNS and certificate access](https://linear.app/sebalabs/issue/SEB-9/human-approve-the-private-authentik-hostname-dns-and-certificate)
6. [SEB-10 · Prepare private HTTPS routing for Authentik](https://linear.app/sebalabs/issue/SEB-10/prepare-private-https-routing-for-authentik)
7. [SEB-11 · Install Authentik server and worker in Kosmos for private bootstrap](https://linear.app/sebalabs/issue/SEB-11/install-authentik-server-and-worker-in-kosmos-for-private-bootstrap)
8. [SEB-12 · Bootstrap Authentik admin access and recovery](https://linear.app/sebalabs/issue/SEB-12/human-bootstrap-authentik-admin-access-and-recovery)
9. [SEB-13 · Activate Authentik HTTPS and verify service recovery](https://linear.app/sebalabs/issue/SEB-13/activate-authentik-https-and-verify-service-recovery)
10. [SEB-14 · Onboard one noncritical application to Authentik OIDC](https://linear.app/sebalabs/issue/SEB-14/human-onboard-one-noncritical-application-to-authentik-oidc)
11. [SEB-15 · Approve Kanidm transition and service retirement after the Authentik pilot](https://linear.app/sebalabs/issue/SEB-15/human-approve-kanidm-transition-and-service-retirement-after-the)
