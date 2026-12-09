# Private workload Gateway pilot

The first stage serves a disposable echo backend at
`http://pilot.apps.jseba.dev` on `172.16.80.17`. The Gateway Service accepts
traffic to the VIP from the Authentik pilot workstation at `172.16.8.29`. Confirm
that source address on `vmbr0` before starting. Add a Wi-Fi client's verified
IPv4 `/32` to the source ranges when testing Wi-Fi. Router PF does not see
same-subnet traffic. Test denial from an unlisted LAN host. Keep DNS
publication and workload onboarding for the HTTPS stage.

## Enable the controllers

1. Confirm both pilot workers are Ready and their Cilium agents select
   `eno1np0`. While `talos-ng8-g89` is powered off pending configuration,
   expect 7 of 8 Cilium and Envoy pods Ready before rollout. Both DaemonSets
   currently allow two unavailable pods, so either can roll one active
   node at a time with the powered-off node consuming the other slot.
2. Use the `sebalabs-kosmos-a` context. Download the pinned Gateway API bundle,
   review the server dry run, then apply it.

   ```sh
   kubectl_kosmos() { kubectl --context sebalabs-kosmos-a "$@"; }
   gateway_crds=https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.6.3/standard-install.yaml
   kubectl_kosmos apply --server-side --dry-run=server -f "$gateway_crds"
   kubectl_kosmos apply --server-side -f "$gateway_crds"
   kubectl_kosmos wait --for=condition=Established --timeout=60s \
     crd/gatewayclasses.gateway.networking.k8s.io \
     crd/gateways.gateway.networking.k8s.io \
     crd/httproutes.gateway.networking.k8s.io
   ```

3. Render the Cilium 1.20.5 chart with the base values and the
   [workload endpoint overlay](../cilium/workload-endpoints-values.yaml).

   ```sh
   # Run from the repo root in a private staging environment.
   umask 077
   helm template cilium cilium --repo https://helm.cilium.io --version 1.20.5 \
     --namespace kube-system --kube-version 1.36.6 \
     --api-versions gateway.networking.k8s.io/v1/GatewayClass \
     -f omni/cilium/values.yaml -f omni/cilium/workload-endpoints-values.yaml \
     > candidate.yaml
   ```

   Use the chart render to identify the intended ConfigMap and RBAC changes.
   Reconcile those changes against the pinned render, preserving its existing
   Secret data, deployment settings and unrelated objects. The chart generates
   fresh CA material during an offline render. The rollout delta consists of
   the Cilium ConfigMap, two ClusterRoles, four namespaced RBAC objects and
   the Envoy DaemonSet. Envoy needs a read-only mount of the existing Talos
   BPF filesystem to open conntrack and ipcache maps.
   Review the full affected objects with `kubectl_kosmos diff --server-side
   --field-manager=talos -f changes.yaml`. Use the existing Talos field
   manager so the review reflects bootstrap ownership. Preserve the live
   Omni ownership annotations on existing objects. Update the protected
   pin through the [Omni procedure](../README.md#validate-preview-apply-verify),
   retaining the previous pin. The existing Cilium manifest is a one-time
   bootstrap input. If the live objects have yet to converge after template
   sync, apply the reviewed objects with `kubectl_kosmos apply --server-side
   --field-manager=talos -f changes.yaml`.
4. Restart the Cilium operator and roll the Cilium agents through the
   DaemonSet strategy in the maintenance window. While `talos-ng8-g89`
   remains off, verify each of the seven active nodes has a Ready Cilium pod
   at the new DaemonSet revision and a Ready Envoy pod. The standard
   DaemonSet rollout status can still wait for the eighth node. Verify DNS
   and storage health. Wait for `ciliumgatewayclassconfigs.cilium.io` to be
   Established before attempting a Gateway dry run. Verify L2 lease RBAC and
   both announcers' Cilium devices before applying the announcement policy.

## Stage the Gateway and verify the Service

From this directory in the same shell, apply the namespaces first. Run a
server dry run for each subsequent stage before applying it.

```sh
kubectl_kosmos apply --server-side -f namespaces.yaml
kubectl_kosmos apply --server-side --dry-run=server -f vip.yaml -f gateway.yaml -f pilot.yaml
kubectl_kosmos apply --server-side -f vip.yaml -f gateway.yaml -f pilot.yaml
kubectl_kosmos -n workload-endpoint-pilot rollout status deployment/pilot --timeout=120s
kubectl_kosmos -n workload-gateway get gateway private-workloads -o yaml
kubectl_kosmos -n workload-gateway get service cilium-gateway-private-workloads -o yaml
kubectl_kosmos -n workload-endpoint-pilot get httproute pilot -o yaml
```

Check that the Gateway is Programmed, the HTTPRoute has Accepted and
ResolvedRefs conditions for the `pilot-http` listener, and the generated
Service has VIP `172.16.80.17`, the L2 class, IPv4 only, Cluster traffic
policy, the expected source allowlist and no NodePort.

Recheck the VIP against the LAN inventory, current leases and a wired
ARP probe. Apply [announce.yaml](announce.yaml) once the address and
Service checks pass. The policy selects only this Service and matches
`eno1np0` exactly on the two pilot workers.

```sh
kubectl_kosmos apply --server-side --dry-run=server -f announce.yaml
kubectl_kosmos apply --server-side -f announce.yaml
kubectl_kosmos -n kube-system get lease cilium-l2announce-workload-gateway.cilium-gateway-private-workloads
```

From the permitted workstation, expect `kosmos workload endpoint pilot`.

```sh
curl --fail --max-time 5 --interface 172.16.8.29 \
  --resolve pilot.apps.jseba.dev:80:172.16.80.17 http://pilot.apps.jseba.dev/
```

Try the same VIP with another Host header from the allowed source and
verify it cannot route to the echo backend. From an unlisted LAN host,
verify that a connection to the VIP fails even with the correct hostname. Repeat
ARP and HTTP from an admitted Wi-Fi client. Record the lease holder, time
to recover fresh requests and behavior of existing connections when losing
the announcer and, separately, its client-facing uplink. A worker that can
still renew its lease after losing the client path can keep the VIP
unreachable. Use a reviewed maintenance window for failure tests.

## HTTPS rollout

The [HTTPS manifests](https/) use separate namespaced Let's Encrypt staging
and production issuers. Both account keys and both leaf key configurations
use RSA 3072. The accounts use pre-provisioned keys so cert-manager does not
generate its default RSA 2048 account keys.

1. Verify that the Cloudflare parent delegates `apps.jseba.dev` to all four
   Google Cloud DNS nameservers in the
   [preflight notes](../../.scratch/workload-endpoints/preflight.md). Confirm
   public and LAN recursive SOA lookups and effective CAA before applying
   the issuers. DNS-01 needs public TXT visibility at
   `_acme-challenge.pilot.apps.jseba.dev`.
2. The cert-manager controller exchanges a projected Kubernetes token
   through the `kosmos-a` federation pool and impersonates
   `kosmos-pilot-acme`. This service account has record and change access
   on `kosmos-workload-apps` only. The
   [federation binding](../../tofu/gcp/federation.tf) authorizes
   the cert-manager service account. Complete the [shared cert-manager and
   Google CAS bootstrap](../secrets/README.md) first. Apply the Cloud DNS
   policies and client ConfigMap before upgrading cert-manager with the shared
   values followed by the workload overlay. Run from the repository root,
   using the verified v1.21.3 chart downloaded during the shared bootstrap.

   ```sh
   kubectl_kosmos apply --server-side -f omni/workload-endpoints/https/cloud-dns-policy.yaml \
     -f omni/workload-endpoints/https/cloud-dns-wif.yaml
   helm --kube-context sebalabs-kosmos-a upgrade cert-manager \
     "$work/cert-manager-v1.21.3.tgz" -n cert-manager \
     -f omni/secrets/cert-manager-values.yaml \
     -f omni/workload-endpoints/https/cert-manager-values.yaml --wait --timeout 120s
   ```

   The policies restrict Cloud DNS solvers to exact issuer and hostname pairs
   for the original pilot, Authentik, and Grafana. Only cert-manager may create or
   change the spec of the corresponding Cloud DNS Challenges. Callers with
   Kubernetes write access can update metadata, including finalizers, on
   Challenges that still meet the policy and whose spec stays unchanged.
3. Restore or provision the [ACME account Secrets](#provision-and-recover-acme-account-keys),
   then apply `https/issuers.yaml` and `https/certificate-staging.yaml`.
   Wait for `certificate/pilot-staging` to be Ready in `workload-gateway`
   and verify the challenge and the staging leaf key size. Then apply
   `https/certificate.yaml` and wait for `certificate/pilot` to be Ready.
   Verify the public key algorithm, size, SAN and chain of the production
   certificate without reading the TLS private key.

   ```sh
   kubectl_kosmos -n workload-gateway get secret pilot-tls -o jsonpath='{.data.tls\.crt}' \
     | openssl base64 -d -A | openssl x509 -noout -text \
     | grep -E 'Issuer:|Public Key Algorithm:|Public-Key:|DNS:'
   ```

4. Apply the HTTPS listener with its dedicated field manager to preserve
   the existing HTTP listener. Apply the route and verify the Gateway
   listener is Programmed and the route is Accepted with ResolvedRefs.

   ```sh
   kubectl_kosmos apply --server-side --field-manager=pilot-https -f https/gateway-listener.yaml
   kubectl_kosmos apply --server-side -f https/route.yaml
   curl --fail --max-time 5 --interface 172.16.8.29 \
     --resolve pilot.apps.jseba.dev:443:172.16.80.17 https://pilot.apps.jseba.dev/
   ```

   Run the curl check from the permitted workstation. Verify the echo body
   with normal certificate trust and repeat the unlisted LAN denial check
   on port 443 before publishing the pilot DNS record.

### Provision and recover ACME account keys

Restore the original staging and production account keys when rebuilding the
pilot. Keep each `tls.key` in a separate SOPS/age-encrypted recovery artifact
outside the repository, with an off-cluster copy and an independently available
age recovery identity. Verify decryption before relying on the copies. The
OpenBao backup captures its Raft data and an explicit list of configuration
files. Record each Issuer's `status.acme.uri` alongside the separate key
recovery inventory so a restore can verify the same account is in use.

On the trusted FileVault-protected operator Mac, run the following in Bash
from the repository root. Set `ACME_KEY_BACKUP_DIR` to an existing protected
directory outside the repo. Choose `backup` to escrow the two live keys,
`restore` to recover the original keys, or `provision` for a new pilot or
confirmed key loss. If only one Secret needs attention, keep only that name
in the loop. Use the `kubectl_kosmos` function from the controller setup.

```bash
(
  set +x
  set -euo pipefail
  umask 077
  action=restore
  work=$(mktemp -d "$HOME/.pilot-acme.XXXXXXXX")
  trap 'rm -rf "$work"' EXIT
  for name in pilot-lets-encrypt-staging-account pilot-lets-encrypt-account; do
    case "$action" in
      backup)
        kubectl_kosmos -n workload-gateway get secret "$name" -o jsonpath='{.data.tls\.key}' \
          | openssl base64 -d -A > "$work/$name.key"
        ;;
      restore)
        sops decrypt --input-type json --output-type binary \
          "$ACME_KEY_BACKUP_DIR/$name.sops.json" > "$work/$name.key"
        ;;
      provision)
        openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$work/$name.key"
        ;;
      *) exit 1 ;;
    esac
    openssl rsa -in "$work/$name.key" -check -noout >/dev/null
    openssl rsa -in "$work/$name.key" -pubout | openssl pkey -pubin -text -noout | awk '
      /^Public-Key: \(3072 bit\)/ { valid = 1 }
      END { exit !valid }
    '
    if [[ $action != restore ]]; then
      sops --config .sops.yaml encrypt --filename-override "$name.sops.json" \
        --input-type binary --output-type json "$work/$name.key" > "$work/$name.sops.json"
      sops decrypt --input-type json --output-type binary "$work/$name.sops.json" > "$work/$name.check"
      cmp "$work/$name.key" "$work/$name.check"
      (set -C; cat "$work/$name.sops.json" > "$ACME_KEY_BACKUP_DIR/$name.sops.json")
    fi
    if [[ $action != backup ]]; then
      kubectl_kosmos -n workload-gateway create secret generic "$name" \
        --type=Opaque --from-file="tls.key=$work/$name.key"
    fi
  done
)
```

The copy step refuses to overwrite a recovery artifact. If replacing a lost
key, use a fresh recovery directory and retain any earlier artifacts.
`kubectl create` refuses to replace an existing Secret. After restoring, wait
for both Issuers to become `Ready` and compare their account URLs to the
recovery inventory. A new key registers a new account and requires fresh
validation. Record the new account URL after issuance. Keep both Issuers
set to `disableAccountKeyGeneration: true`.

## Publish the pilot record

The [ExternalDNS deployment](dns/deployment.yaml) watches the opted-in
`pilot-https` HTTPRoute in `workload-endpoint-pilot` and reads its target
from the `private-workloads` Gateway. It can publish the pilot IPv4 VIP in
`kosmos-workload-apps`. The [Google Cloud Tofu root](../../tofu/gcp)
manages a separate service account, its federation binding, project-level
read-only zone discovery and zone-level record upserts.

Review a dry run before enabling publication on a fresh deployment. From
this directory, apply `dns/rbac.yaml`, `dns/wif.yaml` and
`https/route.yaml`, then render the deployment with `--dry-run` appended.

```sh
yq '.spec.template.spec.containers[0].args += ["--dry-run"]' dns/deployment.yaml \
  | kubectl_kosmos apply --server-side -f -
kubectl_kosmos -n workload-gateway logs deployment/pilot-external-dns
```

Expect a direct A record for `pilot.apps.jseba.dev` at `172.16.80.17` and
its TXT ownership marker with owner `kosmos-a-pilot`. Apply
`dns/deployment.yaml` to enable upsert-only writes, then check the
authoritative and LAN recursive answers and make a trusted HTTPS request
from the wired host using normal DNS.

Grafana uses an exact router DNS override and the same private VIP.
[Grafana endpoint deployment](../monitoring/README.md#grafana-authentik-pilot)

## Monitor the pilot

The [Kubernetes health check](monitoring/) runs every five minutes in
`workload-gateway`. It reads cert-manager and ExternalDNS metrics without
Kubernetes or Google credentials. The Job reports warnings when either pilot
certificate has 21 days or less left, and critical expiry at seven days or
less. It also checks certificate readiness, flags more than five minutes
since the last successful DNS reconciliation, and flags three consecutive
reconciliation errors. A failed scrape or missing metric also fails the Job.

Deploy and inspect the check from this directory:

```sh
kubectl_kosmos apply --server-side -k monitoring/
kubectl_kosmos -n workload-gateway get cronjob pilot-health
kubectl_kosmos -n workload-gateway get jobs --sort-by=.metadata.creationTimestamp
kubectl_kosmos -n workload-gateway logs job/<job-name>
```

Warnings and critical conditions appear in the Job failure and container logs.
The CronJob retains the three most recent successful runs and five failed
runs. Notification delivery requires a destination.

Deploy Prometheus and the planned monitoring systems before onboarding
production services.

## Withdraw the pilot

Remove the pilot routes first if access must stop immediately. Run the
withdrawal from `omni/workload-endpoints`.

1. Remove the health check before stopping its metrics sources. Stop ExternalDNS
   and wait for its pod to exit before withdrawing the A and TXT ownership
   records in Cloud DNS. Allow cached answers to expire.

   ```sh
   kubectl_kosmos delete -k monitoring/ --ignore-not-found
   kubectl_kosmos delete -f dns/deployment.yaml --ignore-not-found --wait
   ```

2. Remove the ExternalDNS WIF ConfigMap and all of its RBAC, including the
   `pilot-external-dns-namespaces` ClusterRole and binding.

   ```sh
   kubectl_kosmos delete -f dns/rbac.yaml -f dns/wif.yaml --ignore-not-found
   ```

3. Remove the pilot routes, HTTPS listener, and certificates. Let outstanding
   Orders and Challenges finish DNS cleanup while cert-manager still has
   Cloud DNS access. Remove the pilot Issuers and their account Secrets after
   verifying the encrypted recovery copies if the accounts need to be retained.
4. Render and upgrade the pinned cert-manager release with `--reset-values`
   and the reviewed shared values, omitting the workload overlay. Wait for
   the rollout and verify the OpenBao CAS certificate remains Ready. Then
   remove the pilot ConfigMap and both cluster-wide admission
   policies and bindings.

   ```sh
   kubectl_kosmos delete -f https/cloud-dns-wif.yaml -f https/cloud-dns-policy.yaml --ignore-not-found
   ```

5. Remove the two pilot identities, their IAM bindings and custom roles, and
   their federation subjects through a reviewed `tofu/gcp` plan. Retain the
   shared federation pool, other subjects, and delegated Cloud DNS zone.
6. Remove the L2 policy and the Gateway. Confirm the generated Service is gone
   before removing the IP pool, class, and remaining pilot resources and
   namespaces. To roll back Cilium, use the previous protected render for both
   the Omni pin and the reviewed live objects and verify the Cilium rollouts again.

[Gateway API setup](https://docs.cilium.io/en/v1.20/network/servicemesh/gateway-api/gateway-api/) ·
[GatewayClass service settings](https://docs.cilium.io/en/v1.20/network/servicemesh/gateway-api/parameterized-gatewayclass/) ·
[L2 lease and failover behavior](https://docs.cilium.io/en/v1.20/network/l2-announcements/)
