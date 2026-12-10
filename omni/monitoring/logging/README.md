# Grafana logging on kosmos-a

LAB-51 adds the signed VictoriaLogs plugin from the Grafana catalog and the
provisioned `victorialogs` datasource to the existing `prometheus-stack`
release. Grafana sends queries to the private VictoriaLogs service in
`logging`. Prometheus remains the default datasource.

## Roll out

Confirm VictoriaLogs and Vector are Ready. Use the approved workstation for
Grafana's private route. The Grafana pod uses an `emptyDir` for SQLite and
local files. Before replacing it, check for user-managed data and preserve it.
The Grafana rollout may require users to sign in again.

Obtain and verify the existing pinned kube-prometheus-stack archive as in
[Preview and deploy](../README.md#preview-and-deploy). Use all three values
files to preserve the existing Prometheus stack and Authentik configuration.

```sh
context=sebalabs-kosmos-a
k() { kubectl --context "$context" "$@"; }
helm upgrade prometheus-stack "$chart" --kube-context "$context" -n monitoring \
  --skip-crds --dry-run=server --hide-secret \
  -f omni/monitoring/values.yaml \
  -f omni/monitoring/grafana-authentik-pilot-values.yaml \
  -f omni/monitoring/grafana-victorialogs-values.yaml
k apply --server-side --dry-run=server -k omni/monitoring/logging
```

Review the preview. Use the same chart and values for the rollout.

```sh
helm upgrade prometheus-stack "$chart" --kube-context "$context" -n monitoring \
  --skip-crds --wait=hookOnly \
  -f omni/monitoring/values.yaml \
  -f omni/monitoring/grafana-authentik-pilot-values.yaml \
  -f omni/monitoring/grafana-victorialogs-values.yaml
k -n monitoring rollout status deployment/prometheus-stack-grafana --timeout=5m
k apply --server-side -k omni/monitoring/logging
```

The Grafana dashboard sidecar watches the labeled ConfigMap in this directory.
**Kosmos Kubernetes logs** shows volume and log entries with namespace and
ad-hoc filters. **Kosmos logging pipeline** shows Vector coverage, VictoriaLogs
readiness, log volume by node, and container restarts. It uses existing
kube-state-metrics and VictoriaLogs queries.

## Verify privately

1. Open the existing [private Grafana endpoint](https://grafana.apps.jseba.dev/)
   using a permitted workstation. Confirm both dashboards list data.
2. In Explore, select **VictoriaLogs** and run `{cluster="kosmos-a"}` over the
   past 15 minutes. Add the ad-hoc filter `namespace = kube-system` and check
   that the returned log entries all match.
3. Select **Live** with the same filter and confirm a newly generated
   Kubernetes log entry appears. Use a synthetic pod log in a test namespace
   if the chosen namespace is quiet. Stop the stream after verifying it.
4. Verify a Prometheus query still succeeds and confirm that the Authentik
   account has its Viewer role. The Grafana overlay allows Viewers to use
   Explore and temporarily edit panels in their session.

To withdraw the integration, upgrade with the original two values files
and remove the `monitoring/kosmos-logging-dashboards` ConfigMap. Verify
Grafana and Prometheus through the same private endpoint.

## Scrapes and alerts

LAB-52 applies a ServiceMonitor for VictoriaLogs and a PodMonitor for Vector.
Apply the [logging manifests](kustomization.yaml) before upgrading Vector to
the values that bind its metrics on port 9598. The ingress NetworkPolicy
allows that port from the stack's Prometheus pods in `monitoring`. The
VictoriaLogs Cilium policy already permits Prometheus to read `/metrics`.

In Prometheus **Status → Targets**, check for one healthy `victoria-logs`
target and a healthy `vector` target per Ready Linux node. Query
`logging:vector_disk_buffer_utilization_ratio` and confirm that the
two `logging:local_path_ssd_free_*_ratio` series carry the hostname of
the worker running VictoriaLogs. These rules join the pod placement to the
existing [storage monitoring](../README.md#storage-monitoring) series.

### Alerts

| Alert | First checks |
| --- | --- |
| VictoriaLogs unavailable | Inspect StatefulSet readiness and the bound PVC, then check ServiceMonitor discovery and Cilium access. |
| Ingestion errors or read-only storage | Check VictoriaLogs server logs for the reported ingestion path or rejection reason. Check the backing XFS mount if storage is read-only. |
| Vector scrape missing or events dropped | Check the agent on the reported node and its metrics access. Inspect the emitting component's errors and Vector pod logs. |
| Vector buffer above 80% for five minutes | Check VictoriaLogs availability and the agent's connection to its ingestion endpoint. Confirm the buffer drains after recovery. |
| Backing filesystem capacity or metrics | Check bytes and inodes on `/var/mnt/local-path` on the reported worker, including usage from other local-path-ssd volumes. Check node exporter if the metrics are missing. Both capacity alerts warn below 10% for 15 minutes. |

Prometheus sends alerts to the existing Alertmanager. Its configured receiver
currently discards notifications, as described in
[notification routing](../README.md#notification-routing).

The OpenBao encrypted configuration backup includes the logging chart pins,
collector and monitoring manifests, Grafana values and dashboards, and the
local-path-ssd provisioning files. This supports a cold configuration rebuild.
