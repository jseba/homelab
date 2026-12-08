# Onboard one noncritical application to Authentik OIDC

Status: ready-for-human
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
