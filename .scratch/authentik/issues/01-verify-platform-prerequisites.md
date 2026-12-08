# Verify Kosmos prerequisites for in-cluster Authentik

Status: resolved
Type: task
Linear: [LAB-5](https://linear.app/sebalabs/issue/LAB-5/verify-kosmos-prerequisites-for-in-cluster-authentik)

Confirm the baseline in `sebalabs-kosmos-a` through Omni using the pinned environment. Record Kubernetes/Cilium versions; schedulable storage workers and provisioners; ESO and cert-manager readiness; Gateway/Ingress controllers and classes; and existing LB addresses/advertisement, DNS and client routes. Use read-only checks, plus an approved disposable PVC test for bind, write and remount on the proposed PostgreSQL class.

- Prefer `local-path-ssd` with CloudNativePG replication across three eligible SSD workers if topology and capacity check out. That class is node-affine and has Retain semantics. Treat `piraeus-hgst` as a single physical storage failure domain even across multiple pods.
- Identify a reachable private frontend target (existing endpoint or candidate VIP) and DNS/TLS ownership. The checked-in Cilium values enable kube-proxy replacement and disable BGP and L2 announcements. Establish the live settings and address-advertisement path before choosing a Gateway.
- Verify Omni access to Kubernetes without an application IdP session. Check if Kanidm is live and inventory consumers through read-only operator-visible configuration. The checked-in Kanidm OIDC catalog is empty.
- Acceptance: record the verified platform matrix, required platform deltas, storage choice and failure domain, edge target, owning teams and any operator access gaps. Use `omni/README.md`, `omni/piraeus/README.md`, `omni/secrets/README.md` and `omni/cilium/values.yaml`. Planning-time Kubernetes access could not be verified from this workstation.

## Answer

Live verification on December 7, 2026 Pacific confirmed that Kosmos can support the proposed storage and Gateway design. PostgreSQL installation, secrets and off-cluster backups, hostname and certificate approval, and an active tailnet path are deployment work.

| Area | Verified in `sebalabs-kosmos-a` | Deployment implications |
| --- | --- | --- |
| Omni and Kubernetes | The pinned `devenv` client reached Kubernetes v1.36.6 through the Omni proxy and authenticated as the Omni operator in `system:masters` using existing Omni credentials. The kubeconfig uses Omni's OIDC endpoint, and live Omni authentication configuration enables Sidero's hosted Auth0 provider. Ready nodes run Talos v1.14.5. Omni backend is v1.14.1 and the repo's v1.13.3 client reported a version mismatch while serving the read. | Omni provides an administration path independent of the application IdP. The platform operator should reconcile the Omni CLI pin with the backend version. |
| Cilium and Gateway API | Cilium v1.20.5 has kube-proxy replacement, Gateway API, and L2 Announcements enabled. Cilium and Envoy are 7/8 Ready with `talos-ng8-g89` unreachable and cordoned. The operator is 2/2 Ready. The ConfigMap is Omni-owned and managed by Talos. Gateway API standard CRDs are v1.6.3. The BGP control-plane key and BGP cluster config resource were absent. No Ingress classes or Ingresses were present. | Reuse the existing Cilium Gateway controller. The workload-endpoint overlay describes the live L2 setting. |
| SSD storage | The `local-path-ssd` class and provisioner agree on six Ready, uncordoned, untainted workers. All six reported available XFS bytes and inodes. The provisioner is 1/1 Ready at v0.0.37. Prometheus has a Bound 20 GiB node-affine local PV and its pod is Ready on `talos-87f-5l9`. The operator-approved bind, write, and remount test passed on three distinct SSD workers. | Prefer three CloudNativePG instances on distinct SSD workers with required hostname anti-affinity. The class binds at first consumer, uses `Retain`, and does not support resize. Local-path requests do not cap use of the underlying disk. |
| Piraeus | The CSI controllers are Ready, the CSI node DaemonSet is 6/6 Ready, and LINSTOR reports one diskful `hgst-zfs` pool on `talos-yl7-iyo`. The other five workers have only diskless pools. | Treat `piraeus-hgst` as a single physical storage failure domain for database placement. |
| ESO and PostgreSQL | All three ESO v2.15.0 deployments are Ready, existing Google Secret Manager stores report `Valid`, and both Piraeus ExternalSecrets report `SecretSynced`. There is no `authentik` namespace or detectable CloudNativePG or Barman plugin installation. | The platform and Google Cloud custodians need the Authentik namespace, scoped ESO store and signing-key secret, dedicated off-cluster backup destination, and pinned CloudNativePG installation under the dependent tickets. |
| Private HTTPS | `workload-gateway/private-workloads` is Programmed at `172.16.80.17`. Both pilot routes are Accepted with ResolvedRefs. The LoadBalancer uses `io.cilium/l2-announcer`. The L2 policy selects `eno1np0` on `talos-h5q-d7w` and `talos-nr3-a2u`, with a renewing lease held by `talos-h5q-d7w` during the check. Trusted HTTPS returned the pilot body from the allowlisted wired source `172.16.228.2` and failed from this workstation's unlisted source. The router's Tailscale jail reports `NeedsLogin`, offline, with no active subnet route. | The existing VIP is a viable edge target. Add a hostname-specific listener, certificate, and namespace-scoped route attachment after hostname approval. The network operator needs an active tailnet subnet path and must approve and validate the intended LAN and tailnet source ranges. |
| DNS and TLS ownership | `pilot.apps.jseba.dev` resolves to the VIP. Cloudflare delegates `apps.jseba.dev` to Google Cloud DNS. ExternalDNS is scoped to the pilot route namespace and the `kosmos-workload-apps` zone. The cert-manager v1.21.3 controller, cainjector, webhook, and CAS issuer are Ready. Both pilot ACME issuers and certificates are Ready. The production certificate lists renewal on February 4, 2027 UTC, and expiration on March 6, 2027 UTC. The live admission policies and checked-in solver configuration limit the pilot ACME identity to the pilot hostname and zone. The proposed `authentik.jseba-auth.dev` and a control name both resolve to `10.0.0.12`, matching the router's configured wildcard. | The DNS and certificate custodians need to approve the hostname, exact DNS record, and issuer authorization. `authentik.apps.jseba.dev` fits the existing Cloud DNS zone if approved, with separate solver and publication authorization. Using `authentik.jseba-auth.dev` requires coordination with the router DNS and Cloudflare zone owners. |
| Kanidm | `kanidmd` is running in the router jail. Trusted HTTPS `/status` returned `true` from inside the router and over the LAN from the wired test host. LAN DNS has the exact override for `sso.jseba-auth.dev`. An authenticated, read-only request to Kanidm's OAuth2 API returned zero clients visible to the existing operator credential. The checked-in OpenTofu catalog also declares zero clients. | Keep the Kanidm endpoint available through the pilot. The live inventory is scoped to OAuth2 clients visible to the operator credential. |

### SSD topology and capacity

| Worker | Device | Free space | Free inodes |
| --- | --- | ---: | ---: |
| `talos-87f-5l9` | `/dev/sda5` | 1.37 TB | 136.4 million |
| `talos-ckb-axc` | `/dev/sda5` | 1.37 TB | 136.4 million |
| `talos-h5q-d7w` | `/dev/sda5` | 1.37 TB | 136.4 million |
| `talos-nr3-a2u` | `/dev/sda5` | 1.37 TB | 136.4 million |
| `talos-x9q-80x` | `/dev/sda5` | 1.37 TB | 136.4 million |
| `talos-yl7-iyo` | `/dev/md127p5` | 586 GB | 291.9 million |

Capacity is a point-in-time reading from Prometheus node-exporter metrics for `/var/mnt/local-path`. One failed SSD worker takes that worker's local PV offline. CloudNativePG replicas on other workers and off-cluster backups provide the recovery paths.

### Disposable SSD test

| Worker | Claim | Result |
| --- | --- | --- |
| `talos-ckb-axc` | `ssd-1` | Bound, wrote, and read back after remount |
| `talos-nr3-a2u` | `ssd-2` | Bound, wrote, and read back after remount |
| `talos-x9q-80x` | `ssd-3` | Bound, wrote, and read back after remount |

Each 1 GiB RWO claim produced a Bound local PV with the expected node affinity and `Retain` policy. A non-root writer created a unique marker, and a new pod read that marker after the writer was deleted. Reclaim policy was changed to `Delete` on the three test PVs for cleanup. The provisioner confirmed deletion of all three backing directories, and the API confirmed that the test namespace `lab5-ssd-261208052827-e3a214` and all three PVs were gone.
