# Install Authentik server and worker in Kosmos for private bootstrap

Status: resolved
Type: task
Linear: [LAB-11](https://linear.app/sebalabs/issue/LAB-11/install-authentik-server-and-worker-in-kosmos-for-private-bootstrap)
Blocked by: 04, 05

Pin a supported stable Authentik chart and its matching server/worker image versions and add reproducible Helm values under `omni/authentik/`. Use dedicated PostgreSQL with chart-bundled PostgreSQL disabled. Authentik 2025.10 and later do not use Redis. Refer to the ESO-synced signing key and CNPG credentials/CA by Secret references on the server and worker. Set the approved canonical HTTPS base URL and verify how the chosen release persists it.

- Deploy internal ClusterIP services with the initial setup flow available only through the authorized operator access path. Keep end-user Ingress/HTTPRoute disabled. Use an operator-only port-forward procedure that works with the chosen base URL and selected release, including expected redirects. Use local accounts for the initial deployment.
- Defer SMTP, uploaded assets/shared storage and additional outposts until needed by a specific use case. Keep the initial pilot functional without SMTP-based recovery. Render the pinned chart, review workload permissions, network paths and health probes, and use documented preview/apply commands.
- Acceptance: migrations complete, both Deployments are Ready, server `/-/health/ready/` succeeds and worker `ak healthcheck` succeeds. Hand off the exact operator port-forward/setup URL, and how to close access or recover after a failed setup.

[Kubernetes installation](https://docs.goauthentik.io/install-config/install/kubernetes/) · [Redis removal](https://docs.goauthentik.io/releases/2025.10/) · [Base URL configuration](https://docs.goauthentik.io/install-config/configuration/#authentik_web__base_url)

## Answer

Deployed Helm revision 1 on `sebalabs-kosmos-a` on December 8, 2026 Pacific. The official chart and the digest-pinned server/worker image are version `2026.11.0`. Helm rendered two Deployments and a ClusterIP Service. The server uses `/-/health/ready/` and the worker uses `ak healthcheck`. Helm lint, the server preview and both rollouts passed.

- Both Deployments reported `1/1` Ready. The loopback health endpoint returned HTTP 200 and the worker health command succeeded. The Authentik migration plan had zero pending and 809 applied migrations.
- The Authentik database already stored `https://sso.jseba-auth.dev` and reported TLS 1.3 for the workload connection. Both workloads use `verify-full`, the dedicated CNPG Service, the ESO signing Secret, and CNPG database credential references. The CA volume projects only `ca.crt`.
- The approved loopback forward reached `/setup`. The root redirected to `/setup`, then `/setup` redirected to `/if/flow/initial-setup/` after the worker imported the setup blueprint. The UI and flow executor returned HTTP 200. The Base URL field was prefilled with `http://127.0.0.1:9000` and must be replaced with the canonical origin during operator setup. The bootstrap administrator has no usable password yet.
- The disposable isolation Job resolved the ClusterIP and timed out on port 80. It was deleted. The shared Gateway returned HTTP 404 over trusted TLS for the setup path with zero Authentik routes attached. The verification port-forward was closed.

[Install, operator setup and recovery](../../../omni/authentik/README.md#private-bootstrap) · [LAB-12 handoff](08-operator-bootstrap-admin.md)
