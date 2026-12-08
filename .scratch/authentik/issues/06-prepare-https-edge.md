# Prepare private HTTPS routing for Authentik

Status: resolved
Type: task
Linear: [LAB-10](https://linear.app/sebalabs/issue/LAB-10/prepare-private-https-routing-for-authentik)
Blocked by: 05

Reuse the verified ingress or Gateway where possible. If the cluster has neither, prefer a version-compatible Cilium Gateway API deployment after confirming the actual Cilium ownership, pinned render, required CRDs and private frontend/advertisement mechanism. Keep the controller and Gateway independent of Authentik and document how the route is attached. Review any Cilium change through its owning workflow.

- Reconcile repo-managed DNS and the approved certificate/issuer using the existing cert-manager deployment where compatible. Ensure the frontend trusts forwarded headers from the intended proxies and preserves host and scheme, with WebSocket support for future outposts. Prepare cross-namespace route attachment if applicable.
- Use a temporary health backend to prove hostname resolution, trusted HTTPS on the intended LAN/tailnet paths, certificate renewal configuration and ingress isolation. Remove that backend after validation. Record route parameters, certificate Secret and rollback steps. Attach the real service route after the operator has initialized Authentik.

## Approved pilot inputs

- Serve `sso.jseba-auth.dev` on `workload-gateway/private-workloads` at `172.16.80.17`, using the operator’s workstation at `172.16.8.29/32` as the sole allowed client. Replace the existing Proxmox source `172.16.228.2/32` on the shared frontend and verify both the permitted and denied paths. Tailnet access is outside the pilot scope.
- Issue staging and production certificates with the delegated Cloud DNS solver recorded in [LAB-9](05-operator-confirm-private-endpoint.md). Verify trusted HTTPS from the workstation with `curl --resolve` against the VIP before publishing the exact private A record. Validate the published resolver path afterward. The VIP is IPv4-only.

[Authentik reverse proxy requirements](https://docs.goauthentik.io/install-config/reverse-proxy/) · [Cilium Gateway API](https://docs.cilium.io/en/stable/network/servicemesh/gateway-api/gateway-api/)

## Answer

Verified December 8, 2026 Pacific on `sebalabs-kosmos-a`.

- cert-manager issued both certificates through the delegated DNS-01 CNAME and the scoped `kosmos-pilot-acme` identity. Both orders reached `valid`. Server dry runs rejected an Authentik issuer with the original pilot hostname and one without CNAME following. The production certificate uses `workload-gateway/authentik-tls`, expires March 8, 2027 at `18:19:36Z`, and has a scheduled renewal on February 6, 2027 at `18:19:36Z`.
- The Cilium class generated `cilium-gateway-private-workloads` with `172.16.8.29/32` as its only source range and `172.16.80.17` as its IPv4 VIP. The former pilot client `172.16.228.2` reached the shared pilot before the change and timed out afterward on both HTTPS names. The workstation reached the original pilot over HTTPS after the source switch.
- From `172.16.8.29`, the Authentik health backend returned HTTP 200 with successful certificate verification, first with `curl --resolve`, then using the private A record. The workstation resolver returned `172.16.80.17`, no AAAA record, and the delegated ACME CNAME. Kanidm still returned `true` at its own hostname.
- The temporary route in namespace `authentik` was Accepted and had ResolvedRefs on `workload-gateway/private-workloads`, listener `authentik-https`. The backend saw `Host` and `X-Forwarded-Host` as `sso.jseba-auth.dev`, `X-Forwarded-Proto` as `https`, and `X-Forwarded-For` as `172.16.8.29` even when the client supplied alternate values. A trusted TLS WebSocket handshake returned HTTP 101 and a ping frame received the matching pong. Cilium had zero trusted upstream proxy hops and used the remote address. Its reserved ingress peers on the two VIP announcers were `10.244.0.26` and `10.244.1.6`.
- Removed the temporary route, Service, Deployment and Cilium policy. The HTTPS listener remained Programmed with zero routes. From the workstation, ordinary DNS and trusted TLS still worked and the listener returned HTTP 404 while awaiting the application route. The two existing pilot listeners remained Programmed.

[Edge manifests and rollback](../../../omni/authentik/README.md#private-https-edge)
