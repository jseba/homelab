# Onboard one noncritical application to Authentik OIDC

Status: resolved
Type: task
Linear: [LAB-14](https://linear.app/sebalabs/issue/LAB-14/onboard-one-noncritical-application-to-authentik-oidc)
Blocked by: 09, 12

Owners are the Authentik operator and the selected application owner. Choose one noncritical application that has an independently accessible recovery account. Prefer an application with no existing Kanidm dependency where practical.

- Use the isolated restore instructions from the recovery issue to verify an administrator login against recovered state, then confirm the drill cleanup with its owner.
- Create the pilot test identity/group and Authentik application/provider. Configure the relying party using the generated issuer/discovery URL and exact callback URL. Use only needed scopes/groups and keep the client secret in the approved store. Keep the app's original sign-in path available for rollback.
- From an intended client network, verify fresh login and expected access for the test identity, rejection for an unauthorized identity, and the application's fallback login. Record nonsecret issuer, client ownership, claim mapping, verification results and rollback steps.
- The pilot handoff provides the integration template for subsequent Kanidm replacement. Omni stays the independent cluster access path.

[Authentik first steps](https://docs.goauthentik.io/install-config/first-steps/)

## Pilot selection

The operator selected Grafana from the `prometheus-stack` Helm release on `sebalabs-kosmos-a`. The `monitoring/prometheus-stack-grafana` ClusterIP Service returned HTTP 200 with its login form enabled through an Omni-authenticated loopback forward. The running Deployment references `admin-user` and `admin-password` in the Secret of the same name.

Create the Authentik application and OIDC provider through the OpenTofu workflow established in [LAB-48](12-manage-authentik-with-opentofu.md).

Use that built-in administrator as the independent recovery account. Verify a fresh local sign-in before enabling OIDC and repeat it after onboarding. Keep the local login form enabled and the recovery path reachable through the [monitoring runbook](../../../omni/monitoring/README.md). Verify that the Grafana server can reach Authentik's OIDC discovery and token endpoints and that the approved workstation can complete the browser sign-in.

## Recovered Authentik login

The operator confirmed a successful credentialed login on the isolated LAB-13 clone. The clone restored backup `20261208T214504` through `lab13_20261208214613` and ran Authentik `2026.11.0` with the escrowed signing key. Its application, database and disposable volume have been removed. [Restore and cleanup evidence](09-validate-https-and-restore.md#answer)

## Staging review

- The built-in Grafana administrator signed in with the configured Kubernetes Secret through an Omni loopback forward, opened an authenticated session with server administrator rights, and signed out.
- The Grafana pod resolved `sso.jseba-auth.dev` to the VIP and reached Authentik readiness with TLS 1.3 and normal hostname verification. The approved workstation also reached Authentik over trusted HTTPS.
- The [OpenTofu pilot configuration](../../../tofu/authentik/grafana-pilot.tf) uses a confidential authorization-code client, explicit consent, and the existing Authentik signing certificate. Staging used `http://localhost:3000/login/generic_oauth` as its only callback. It requests `openid profile email`. The planned issuer is `https://sso.jseba-auth.dev/application/o/grafana-pilot/`.
- The live encrypted staging plan reports **5 to add, 0 to change, 0 to destroy**. It creates the group, inactive internal test identity, hidden application, application group binding, and unattached provider. The temporary read-only plan identity and token were removed. The generated client secret is a sensitive output in the existing encrypted state workflow.
- The server-side Helm preview preserved the local login form and ClusterIP Service. Its OIDC overlay requires PKCE, verifies ID token signatures, and grants only Viewer to the pilot group. Grafana uses `emptyDir` for its local data, so review unprovisioned data before rolling the Deployment. [Grafana pilot runbook](../../../omni/monitoring/README.md#grafana-authentik-pilot)

## Answer

The reviewed plan added five resources. A second plan attached the provider and activated `grafana_pilot` in two in-place updates. The published discovery document and JWKS matched the Grafana settings and were reachable with trusted TLS from the Grafana pod. The final Authentik plan reported no changes. [OpenTofu configuration](../../../tofu/authentik/grafana-pilot.tf)

The OAuth client ID is `kosmos-grafana-pilot` and its issuer is `https://sso.jseba-auth.dev/application/o/grafana-pilot/`. The Authentik operator owns the client and the `Grafana Pilot` group. Grafana uses `preferred_username` as the login. The initial rollout used the `groups` claim to restrict Viewer access to `Grafana Pilot` members.

The first API credential could create the provider, and Authentik hid the generated client secret from it. The initial empty Kubernetes Secret produced `invalid_client`. A credential scoped to changing that provider let a refresh-only plan recover the generated value into encrypted state. The nonempty Secret matched Authentik before the retry.

Grafana's pre-rollout inventory showed one built-in user, 27 provisioned dashboards, two read-only data sources and no unprovisioned dashboards, local service accounts, or managed alert rules. Helm's full-stack wait timed out on the node-exporter DaemonSet because `talos-ng8-g89` was already unreachable. The Grafana-scoped retry deployed monitoring release revision `5`. Grafana, Prometheus, and Alertmanager were Ready. [Grafana rollout and rollback](../../../omni/monitoring/README.md#grafana-authentik-pilot)

From the approved workstation, independent sessions through the Omni loopback forward verified the exact registered callback, PKCE S256, a fresh pilot login with Viewer access, rejection of a signed-in identity outside the group, and a successful built-in server administrator login through the local form. The disposable password, Authentik test sessions, outside-group account and temporary automation identities were removed. Set a new operator-managed password before reusing `grafana_pilot` interactively.

### Private workload endpoint

The operator requested a workload endpoint before committing the pilot. Monitoring release revision `6` serves Grafana at `https://grafana.apps.jseba.dev/` over the existing private Gateway. The certificate covers that hostname and the listener and route are Programmed, Accepted, and ResolvedRefs. The router publishes an exact A record for `172.16.80.17`. Public DNS has no Grafana A record. The approved source `172.16.8.29` passed trusted HTTPS and source `172.16.228.2` timed out. Authentik and the original pilot also passed trusted HTTPS after the new listener was attached.

OpenTofu replaced the callback with the exact `https://grafana.apps.jseba.dev/login/generic_oauth` URI and reported no drift after apply. Direct HTTPS checks verified the built-in login with a Secure session cookie, the PKCE Viewer flow, out-of-group denial, and Grafana Live WebSocket negotiation. The local administrator also authenticated to the Grafana API through the independent Omni forward. [Deployment and rollback](../../../omni/monitoring/README.md#grafana-authentik-pilot)

The temporary test password, sessions, and out-of-group identity were removed. The router saved its pre-change DNS configurations under `/var/backups/grafana-endpoint.QaCamU`.

### Viewer access for Authentik users

The operator opened the pilot to any user who signs in through Authentik. OpenTofu removed the application group binding and returned a clean plan. Grafana maps each OIDC sign-in to Viewer and derives a reserved-domain address from the signed token's subject when an account has no email. The live Authentik inventory contained three interactive users without an email when this change was prepared.

Grafana release revision `8` passed direct HTTPS sign-ins for two ungrouped Authentik users, one with an email and one without. Each received Viewer and opened a Grafana Live WebSocket. An anonymous request to `/api/user` returned HTTP 401, and the built-in administrator signed in through the local form. The temporary accounts and sessions were removed from Authentik and Grafana.
