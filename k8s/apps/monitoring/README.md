# Prometheus bootstrap on kosmos-a

The `prometheus-stack` Helm release runs Prometheus, Alertmanager, and Grafana
in `monitoring`. Node exporter runs in `monitoring-node-exporter` with access to
the host namespaces and filesystems it measures. See [scrape coverage](#scrape-coverage)
and [notification routing](#notification-routing) for the bootstrap defaults.

## Preview and deploy

Run from the repository root in `devenv shell`. Confirm the node labeled
`k8s.jseba.dev/prometheus=true` (`talos-87f-5l9`) is Ready and the
[Local Path provisioner](../README.md#local-path-provisioner)
is healthy. Check free bytes and inodes on that worker's `/var/mnt/local-path`.
Bootstrap preflight measured about 1.37 TB free. The 20 GiB PVC request
does not reserve space or set a quota. The 16 GiB retention setting leaves
room for transient WAL and compaction growth. The volume stays on that
worker if the pod is rescheduled.

```sh
set -eu
umask 077
k() { kubectl --context sebalabs-kosmos-a "$@"; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
version=94.5.0
chart="$work/kube-prometheus-stack-$version.tgz"
helm pull oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  --version "$version" --destination "$work"
echo "e55d5d2b3293cc6724c0a7296e523570c6146ef9b0c93166665b9b52b273f16b  $chart" |
  shasum -a 256 -c
helm show crds "$chart" > "$work/crds.yaml"
helm template prometheus-stack "$chart" -n monitoring --kube-version 1.36.6 \
  -f omni/monitoring/values.yaml --no-hooks > "$work/rendered.yaml"
```

The render can contain a generated Grafana credential. Keep it in the private
directory. Review the service types, host access, workload placement, and
retention before applying. On upgrades, compare the CRDs and review upstream
upgrade notes for the pinned version. Helm does not upgrade CRDs from the
`crds/` directory, so apply them from the same verified archive before updating
the release. If another release or controller manages the schemas, coordinate
ownership first.

```sh
k apply --server-side --dry-run=server -f omni/monitoring/namespaces.yaml -f "$work/crds.yaml"
k apply --server-side -f omni/monitoring/namespaces.yaml -f "$work/crds.yaml"
k wait --for=condition=Established --timeout=120s -f "$work/crds.yaml"
```

Before a first install, use the chart render for a server-side admission
check. Helm handles hook ordering, including creating the Grafana test
ServiceAccount before its test pod. On upgrades, use the Helm preview to
account for the existing release and Grafana Secret.

```sh
k apply --server-side --dry-run=server -f "$work/rendered.yaml" -o name # first install
helm --kube-context sebalabs-kosmos-a upgrade --install prometheus-stack "$chart" \
  -n monitoring -f omni/monitoring/values.yaml --skip-crds --dry-run=server --hide-secret \
  > "$work/helm-preview.txt"
helm --kube-context sebalabs-kosmos-a upgrade --install prometheus-stack "$chart" \
  -n monitoring -f omni/monitoring/values.yaml --skip-crds --wait=legacy --timeout 5m
```

## Verify and access

```sh
k -n monitoring rollout status deployment/prometheus-stack-operator
k -n monitoring rollout status deployment/prometheus-stack-grafana
k -n monitoring rollout status statefulset/prometheus-prometheus-stack-prometheus
k -n monitoring rollout status statefulset/alertmanager-prometheus-stack-alertmanager
k -n monitoring get pods,pvc,svc -o wide
k -n monitoring-node-exporter get daemonset,pods -o wide
```

Confirm that the Prometheus claim is Bound with `local-path-ssd`, that the
Prometheus pod runs on `talos-87f-5l9`, and that the node-exporter DaemonSet is
ready on the reachable nodes. The Helm waiter allows the DaemonSet's rollout
budget of one unavailable pod. Preserve the retained PV if the release is
removed. Deleting the CRDs deletes monitoring objects across the cluster.

Use [the Grafana workload endpoint](#grafana-authentik-pilot) from the
approved workstation. Use Kubernetes RBAC and loopback forwarding for
Prometheus and independent access to Grafana's API.

```sh
kubectl --context sebalabs-kosmos-a -n monitoring port-forward svc/prometheus-stack-grafana 3000:80
kubectl --context sebalabs-kosmos-a -n monitoring port-forward svc/prometheus-stack-prometheus 9090:9090
```

Open Prometheus at `http://localhost:9090`. The Grafana loopback forward can
use HTTP Basic authentication for the local API. Authorized operators can
retrieve the generated Grafana login from the `prometheus-stack-grafana` Secret in `monitoring`
(`admin-user` and `admin-password`). Store any manually edited dashboards
outside Grafana before a pod replacement. Bootstrap dashboards and the
Prometheus data source are provisioned by the chart.

## Persistence and recovery

### Verify persistence during a restart

Use a maintenance window. With one replica, queries, scrapes, and rule
evaluation pause until the replacement starts and replays its write-ahead
log. Record the pod UID, PVC and PV UIDs, and PV node affinity before the
restart. Use the Prometheus instant query API to record the sample
`up{job="apiserver"}` and its source timestamp from
`timestamp(up{job="apiserver"})` at a fixed evaluation time before the restart.

```sh
k -n monitoring get pod prometheus-prometheus-stack-prometheus-0 -o wide
k -n monitoring get pvc -o wide
k -n monitoring delete pod prometheus-prometheus-stack-prometheus-0
```

Wait for the StatefulSet to recreate the pod and for its Ready condition
and Prometheus `/-/ready` to succeed. Verify the pod has a new UID and uses
the same PVC, PV, node, and local path. Run the two queries at the original
evaluation time and compare both the sample value and its source timestamp.
Check that a fresh API-server scrape appears after the restart.

### Recover from a worker or volume outage

1. If the worker or dedicated XFS filesystem can be recovered, keep the
   bound claim and volume. Restore the same node and follow the
   [Local Path procedure](../README.md#local-path-provisioner) to verify the
   mount and marker. Wait for the existing Prometheus pod to recover or
   for Kubernetes to stop the old writer before creating a replacement.
2. For confirmed loss of the original filesystem, record the claim and
   volume identities and stop the writer using `replicas: 0` on the
   Prometheus resource. With the Helm workflow above, temporarily set
   `prometheus.prometheusSpec.replicas=0` for the upgrade. Verify the
   StatefulSet is at zero replicas and the old pod is gone. Keep the old
   PV under its `Retain` reclaim policy. After confirming the decision to
   start fresh, remove the old claim so the StatefulSet can provision a
   new one when it scales back up.
3. Pick a Ready SSD worker from the `local-path-ssd` topology and verify
   its dedicated XFS mount, marker, and available capacity. Set its hostname
   in `prometheus.prometheusSpec.nodeSelector` and set replicas back to one.
   Upgrade the same release with the pinned chart and updated values.
   Confirm the new claim is Bound to a new PV on the chosen worker. Update
   the hostname in the [storage monitoring](#storage-monitoring) rule and
   dashboard for the moved Prometheus volume.

A fresh volume starts a new metrics history. This bootstrap release keeps
one copy of its TSDB on the attached SSD, so recovery of old samples depends
on the original data or on an independently retained
[TSDB snapshot](https://prometheus.io/docs/prometheus/latest/storage/).
Expect a scrape gap during a restart or while the worker or cluster is down.
The in-cluster stack depends on that same infrastructure to evaluate and
send alerts during an outage.

The Helm release provisions Alertmanager routing, the Grafana data source
and built-in dashboards, and the default rules. After a cluster rebuild,
reapply the [Cilium](#cilium-monitoring), [storage](#storage-monitoring),
and [certificate](#certificate-monitoring) manifests to restore the added
scrapes, rules, and dashboards. Restore any separately backed-up manual
Grafana edits and rerun the scrape and rule checks.

## Scrape coverage

In Prometheus, compare `sum by (job, metrics_path) (up)` with
`count by (job, metrics_path) (up)`. Use `up == 0` to identify individual
failures. The API server, CoreDNS, kube-state-metrics, node exporter,
and the monitoring components have scrape jobs. Each reachable node
has three kubelet targets for metrics, cAdvisor, and probes. Check the
Grafana **Kubernetes / Compute Resources / Nodes Overview** for allocatable
CPU and memory and **Kubernetes / Compute Resources / Namespace (Workloads)**
for workload data.

Prometheus selects `ServiceMonitor` and `PodMonitor` objects across
namespaces with `metadata.labels.release: prometheus-stack`. A ServiceMonitor
must also select the intended Service and use its named port. To confirm
discovery, check the new job in **Status → Targets** and query its `up` series.

| Talos endpoint | Bootstrap coverage |
| --- | --- |
| API server | Scraped over HTTPS with the Prometheus bearer token and Kubernetes CA and server-name verification. |
| Kubelet | Scraped over HTTPS with the Prometheus bearer token. The chart skips kubelet serving-certificate verification. |
| Controller manager and scheduler | Both listen on loopback on the control-plane host (`10257` and `10259`). Their direct scrape jobs and rules are disabled. |
| etcd | Talos 1.14 serves direct metrics on `2383` and requires a client certificate. The direct scrape job and rules are disabled. The API server scrape still exposes `etcd_request_duration_seconds`, `etcd_request_errors_total`, and `apiserver_storage_objects` for the API server's view of storage. |
| kube-proxy | Cilium handles Service routing on kosmos-a. |

The direct control-plane jobs can be enabled once the scraper has a reachable
and authenticated metrics path. See the [Talos etcd listener change](https://github.com/siderolabs/talos/discussions/14230).

## Cilium monitoring

Agent metrics (`:9962`, `prometheus.enabled: true`) and operator metrics
(`:9963`, `operator.prometheus.enabled: true`) are enabled in the consolidated
[`omni/cilium/values.yaml`](../cilium/values.yaml) and baked into the in-tree
bootstrap render via `bash omni/cilium/render.sh`.

For an already-bootstrapped cluster where Omni's one-time bootstrap manifest
has already run, reconcile any `cilium-config` and `cilium` DaemonSet updates
with server-side apply after a dry run, putting ConfigMap changes in place
before rolling the DaemonSet. Follow the
[Cilium rollout and rollback procedure](../workload-endpoints/README.md#enable-the-controllers)
for the rolling budget and health checks.

Once the agent metrics endpoints are ready, apply the scrape monitors,
rules, and Grafana dashboard.

```sh
k apply --server-side --dry-run=server -k omni/monitoring/cilium
k apply --server-side -k omni/monitoring/cilium
```

The **Kosmos Cilium** dashboard shows agent and operator scrape health,
managed endpoints, BPF map pressure, and packet forwards and drops.
The rate panels display the counters that have samples in the query window.
`CiliumAgentCoverageMissing` warns if a Ready node has no healthy agent
scrape for ten minutes. `CiliumOperatorScrapesUnavailable` warns after
five minutes without a healthy operator scrape.

Hubble continues to serve its existing flow API. This overlay leaves its
Prometheus metrics disabled. Use `count({job=~"cilium-agent|cilium-operator"})`
for the Cilium series count and `count({__name__=~"hubble_.+"}) or vector(0)`
to check for Hubble series before and after enabling Hubble metrics for
troubleshooting.

## Storage monitoring

Apply the storage monitors, rules, and Grafana dashboard after both
Prometheus and [Piraeus](../piraeus/README.md) are available.

```sh
k apply --server-side --dry-run=server -k omni/monitoring/storage
k apply --server-side -k omni/monitoring/storage
```

Check that `up{job="linstor-controller"}` shows one healthy target and
`up{job="drbd-reactor"}` shows one per registered satellite. The **Kosmos
storage** dashboard shows LINSTOR satellite state and free and total
capacity for the diskful `hgst-zfs` pool on `talos-yl7-iyo`. It also
shows the `r04-hgst` pool's Online state from node exporter and Reactor
scrape health. The pool warning starts below 15% free for 15 minutes.
The DRBD connection alert warns when the diskful satellite reports an
active non-Connected state for a peer for five minutes. Its timer follows
the peer across changes between disconnected states. The Reactor scrape
alert covers failed scrapes. Use the [Piraeus verification procedure](../piraeus/README.md#verify-storage)
to identify the active transport and verify I/O. Use `zpool status` on
the sole diskful node for device-level diagnosis. Drive SMART health,
storage-path latency, and failover are outside the dashboard's coverage.

The Local Path panels use available bytes and free inodes from the
dedicated XFS mount at `/var/mnt/local-path` on each SSD worker. Both
alerts warn below 10% free for 15 minutes. Compare the Prometheus PVC's bound PV `spec.local.path` and `spec.nodeAffinity`
with the readings for the Prometheus node (`k8s.jseba.dev/prometheus=true`,
currently `talos-87f-5l9`). `PrometheusLocalPathSSDMetricsMissing` dynamically
follows the running Prometheus StatefulSet pod via `monitoring:prometheus_node`.
Use the [Local Path procedure](../README.md#local-path-provisioner)
to verify the Talos mount and marker after maintenance. These alerts
depend on the in-cluster Prometheus instance staying reachable.

## Certificate monitoring

Apply the controller scrape and alert rules after cert-manager is running.
The ServiceMonitor preserves the Certificate's namespace and issuer labels
and selects the controller Service's named `http-metrics` port (TCP 9402
in the pinned cert-manager chart).

```sh
k apply --server-side --dry-run=server -k omni/monitoring/certificates
k apply --server-side -k omni/monitoring/certificates
```

Check `up{job="cert-manager",namespace="cert-manager"}`, then query
`certmanager_certificate_expiration_timestamp_seconds{job="cert-manager"}`
and `certmanager_certificate_ready_status{job="cert-manager",condition="True"}`.
The bootstrap inventory includes these Certificates.

| Certificate | Issuer and renewal procedure |
| --- | --- |
| `openbao/openbao-cas` | `GoogleCASIssuer/openbao-cas`. Follow the [OpenBao CAS serving certificate procedure](../secrets/README.md#openbao-cas-serving-certificates). |
| `workload-gateway/pilot` | `Issuer/pilot-lets-encrypt`. Check the [pilot HTTPS rollout](../workload-endpoints/README.md#https-rollout) and [ACME troubleshooting guide](https://cert-manager.io/docs/troubleshooting/acme/). |
| `workload-gateway/pilot-staging` | `Issuer/pilot-lets-encrypt-staging`. Use the same pilot HTTPS procedure with the staging Issuer and Secret. |
| `workload-gateway/grafana` and `workload-gateway/grafana-staging` | Use the [Grafana workload endpoint procedure](#grafana-authentik-pilot) and verify the certificate served by the Gateway. |

Expiry is critical at seven days remaining. The rules warn if a scheduled
renewal is overdue by 24 hours or a Certificate stays unready for 15 minutes.
For issuer readiness, inspect the named issuer's Ready condition and the
CertificateRequest events. Check the leaf actually served by OpenBao or
the pilot Gateway after renewal.

To exercise the expiry rule during bootstrap, use a temporary self-signed
Certificate with a two-hour duration and confirm that Alertmanager uses
the discard receiver. Check that the alert fires, then delete the test
Certificate, Issuer, and Secret and confirm the alert clears.

Piraeus controller and satellite TLS are pre-provisioned through External
Secrets. Check the public certificate expiry and rotate the pair through
the [Piraeus TLS procedure](../secrets/README.md#prepare-and-publish-piraeus-tls).

```sh
for secret in linstor-controller-internal-tls linstor-satellite-internal-tls; do
  k -n piraeus-datastore get secret "$secret" -o jsonpath='{.data.tls\.crt}' |
    base64 -d | openssl x509 -noout -enddate
done
```

Use the Google CA inventory for the OpenBao issuing CA, Talos and control
plane diagnostics for their own certificates, and component-specific
checks for Cilium Hubble TLS and webhook-generated certificates. The
cert-manager scrape reports Certificate objects, so an independent TLS
probe is needed to check what a network client receives.

## Grafana Authentik pilot

Grafana is available at `https://grafana.apps.jseba.dev/` through the private
workload Gateway. The router resolves the hostname to `172.16.80.17` and the
Gateway admits `172.16.8.29/32`. Authentik registers the exact callback
`https://grafana.apps.jseba.dev/login/generic_oauth`. The Grafana overlay keeps
the local form available over HTTPS and sets secure cookies. Any user
who signs in through Authentik gets the Viewer role. Grafana uses the
token's subject to supply an address under `authentik.invalid` when the
account has no email. It enables PKCE and verifies ID token signatures.
[Authentik integration](https://integrations.goauthentik.io/monitoring/grafana/) · [Grafana Generic OAuth](https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/generic-oauth/)

1. Verify the built-in account through the local login form. The current Grafana data directory is an `emptyDir`. Check for local users, dashboards and other unprovisioned settings added since preflight, and export or preserve them before the rollout if present.
2. Complete the [staged OpenTofu workflow](../../tofu/authentik/README.md#grafana-oidc-pilot) (`just tofu-authentik apply` publishes `grafana_pilot`'s generated `client_secret` directly to OpenBao `oidc/grafana`), verify the discovery document, and apply the labeled namespace (so `trust-manager` syncs `monitoring/openbao-ca` from `Bundle/openbao-ca`) plus the declarative ESO manifest:

   ```bash
   kubectl --context sebalabs-kosmos-a apply --server-side -f omni/monitoring/namespaces.yaml
   kubectl --context sebalabs-kosmos-a apply --server-side --dry-run=server -f omni/monitoring/grafana-oidc-secret.yaml
   kubectl --context sebalabs-kosmos-a apply --server-side -f omni/monitoring/grafana-oidc-secret.yaml
   kubectl --context sebalabs-kosmos-a -n monitoring wait --for=condition=Ready secretstore/openbao-oidc externalsecret/grafana-authentik-pilot --timeout=120s
   ```

3. All Grafana Authentik OIDC and VictoriaLogs settings are consolidated in
   [omni/monitoring/values.yaml](values.yaml) (`GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET`
   uses `optional: true` so Grafana boots cleanly even if installed before ESO
   syncs `grafana-authentik-pilot`). If `prometheus-stack` was installed before
   `grafana-authentik-pilot` existed, restart `deployment/prometheus-stack-grafana`
   after ESO syncs it; otherwise a single `helm upgrade --install` with
   `-f omni/monitoring/values.yaml` converges the full stack.
4. Apply the shared [Cloud DNS policies](../workload-endpoints/https/cloud-dns-policy.yaml) and the [Grafana issuers and certificates](grafana-edge/). Wait for the staging certificate before applying the production certificate. After `workload-gateway/grafana-tls` is ready, ensure the consolidated [shared Gateway](../workload-endpoints/gateway.yaml) (which includes `grafana-https`) is applied with server-side apply, then apply `grafana-edge/route.yaml`. Verify the Programmed listener and Accepted route with resolved references. Check TLS from the workstation with `--resolve grafana.apps.jseba.dev:443:172.16.80.17`, then publish the router DNS entries and repeat through normal DNS. The exact router zone forwards the ACME challenge to a public resolver for renewals. [Router DNS inventory](../../ansible/host_vars/router.yml)
5. From the approved workstation, verify anonymous requests cannot access the authenticated API, an Authentik user without group membership signs in as Viewer, and the built-in administrator can use the local form. Check Grafana Live WebSocket negotiation and record the results in [LAB-14](../../.scratch/authentik/issues/10-operator-pilot-oidc.md).

Once the [VictoriaLogs rollout](../logging/README.md) is ready, add the
[Grafana logging integration](logging/README.md) to this release.

To withdraw the endpoint, delete the `monitoring/grafana` HTTPRoute, remove
only the `grafana-https` listener from the shared Gateway, and remove the
Grafana DNS entries from the router. For a return to the loopback pilot,
restore the loopback callback in OpenTofu and the matching prior Grafana
overlay. To retire OIDC, reapply the stack values without the overlay,
verify local login, then detach the provider and remove
`monitoring/grafana-authentik-pilot`.

## Notification routing

Prometheus adds `cluster=kosmos-a` when it sends alerts to Alertmanager.
Alertmanager groups alerts by cluster, namespace, and alert name, waits
30 seconds for the first notification in each group, and checks for
changes every five minutes. An unchanged firing group repeats after four
hours. `Watchdog` and `InfoInhibitor` go to the discard receiver. The
bootstrap root route also discards until an operator destination is
available.

Use an alert's `runbook_url` for recovery steps. For `TargetDown` and
`KubeletInstanceUnreachable`, check Prometheus **Status → Targets**, then
compare the failed node with `kubectl --context sebalabs-kosmos-a get nodes`.
For `KubePodNotReady` and `KubeDaemonSetRolloutStuck`, check the affected
namespace and controller before restarting a component. A powered-off worker
can cause both alert types. Keep the warnings visible so a new outage is
still apparent.

Verify the notification path with a temporary `PrometheusRule` in
`monitoring` labeled `release: prometheus-stack`. Use a unique alert name,
a `warning` severity, the `monitoring` namespace label, and annotations
with a test summary and runbook link. Evaluate `vector(1)` to fire, then
change the expression to `vector(1) == 0` to resolve. Check both transitions
in Alertmanager and at the configured operator destination, allowing for
the group wait and group interval. Record the cluster label, status, and
runbook link from both deliveries, then remove the temporary rule.
