# VictoriaLogs on kosmos-a

LAB-49 deploys one VictoriaLogs StatefulSet replica with a retained
`local-path-ssd` volume. The cluster endpoint is
`http://victoria-logs.logging.svc.cluster.local:9428`. Operators can use
`kubectl port-forward` for the API and web UI.

See [Vector pod logs on kosmos-a](vector.md) for the collector rollout.

VictoriaLogs expires logs after 14 days and drops older daily partitions when
usage reaches the configured 100 GiB retention threshold. Usage can exceed the
threshold between cleanup cycles or within the current day. The 100 GiB PVC
request is a scheduling request on this storage class and XFS usage still
needs to be monitored.

## Prepare and preview

Run from the repository root in the devenv shell with access to kosmos-a.

```sh
context=sebalabs-kosmos-a
k() { kubectl --context "$context" "$@"; }
logging_dir=omni/logging
work_dir=$(mktemp -d)
. "$logging_dir/chart.lock"

archive="victoria-logs-single-$version.tgz"
chart="$work_dir/$archive"
curl -fL "https://github.com/VictoriaMetrics/helm-charts/releases/download/victoria-logs-single-$version/$archive" -o "$chart"
printf '%s  %s\n' "$sha256" "$chart" | shasum -a 256 -c
```

Stop if the checksum fails. When updating the pin, compare it with the
`victoria-logs-single` entry in the
[upstream Helm index](https://victoriametrics.github.io/helm-charts/index.yaml)
before reviewing the new render.

```sh
k get nodes -L kubernetes.io/hostname
k get storageclass local-path-ssd -o yaml
k -n local-path-storage rollout status deployment/local-path-provisioner
k -n monitoring get pods -l app.kubernetes.io/name=prometheus,app.kubernetes.io/instance=prometheus-stack-prometheus -o wide
k -n kube-system get configmap cilium-config -o jsonpath='{.data.enable-l7-proxy}{"\n"}'

helm template victoria-logs "$chart" --namespace logging \
  -f "$logging_dir/values.yaml" > "$work_dir/rendered.yaml"
cat "$work_dir/rendered.yaml"
k apply --server-side --dry-run=server -f "$logging_dir/namespace.yaml"
```

Confirm that at least one eligible R640 has a prepared SSD mount and sits
outside the Prometheus placement. Required pod anti-affinity determines
placement at scheduling time. After binding, moving either workload's local
PV requires a storage migration.

Review the StatefulSet, claim template, server flags and private ClusterIP
Service. The API server needs the namespace to exist before it can dry-run
namespace-scoped resources. Create it if absent after reviewing its preview.

```sh
k apply --server-side -f "$logging_dir/namespace.yaml"
k apply --server-side --dry-run=server -f "$logging_dir/network-policy.yaml"
k apply --server-side --dry-run=server --field-manager=helm -f "$work_dir/rendered.yaml"
```

## Roll out

Apply both policies before installing the release. Kubernetes NetworkPolicy
isolates ingress and Cilium enforces the per-client HTTP paths on port 9428.
Vector in `logging-agents` uses `POST /insert/jsonline` with the `vector`
ServiceAccount and both Vector labels in the policy. Grafana in `monitoring`
uses the listed LogsQL endpoints and `GET /select/buildinfo` for datasource
compatibility checks. Prometheus in `monitoring` uses `GET /metrics`.
Additional ingress allow rules for the same pods and port can weaken these
restrictions.

```sh
k apply --server-side -f "$logging_dir/network-policy.yaml"
helm upgrade --install victoria-logs "$chart" --kube-context "$context" \
  --namespace logging -f "$logging_dir/values.yaml" --wait --timeout 5m
k -n logging rollout status statefulset/victoria-logs --timeout=2m
k -n logging get pod victoria-logs-0 -o wide
k -n logging get pvc server-volume-victoria-logs-0
pv=$(k -n logging get pvc server-volume-victoria-logs-0 -o jsonpath='{.spec.volumeName}')
k get pv "$pv" -o yaml
k -n logging get service victoria-logs
```

Confirm the pod is Ready, the PVC is Bound, and the PV has a local path under
`/var/mnt/local-path`, `Retain` reclaim policy, and node affinity for the pod's
R640 worker. Compare the worker with the current Prometheus node.

## Smoke test

Keep the forward running in one terminal.

```sh
k -n logging port-forward --address 127.0.0.1 service/victoria-logs 9428:9428
```

In another terminal, send one synthetic log and confirm it can be queried.

```sh
url=http://127.0.0.1:9428
marker="lab49-smoke-$(date -u +%Y%m%dT%H%M%SZ)"
curl -fsS "$url/health"
printf '{"_msg":"%s","job":"lab49-smoke"}\n' "$marker" |
  curl -fsS -H 'Content-Type: application/stream+json' --data-binary @- \
    "$url/insert/jsonline?_stream_fields=job"
curl -fsS -G "$url/select/logsql/query" \
  --data-urlencode 'query={job="lab49-smoke"} _time:5m' |
  jq -se --arg marker "$marker" 'any(.[]; ._msg == $marker)'
```

If the result is empty, retry the query after a few seconds to allow
ingestion to become searchable. The web UI is available at
`http://127.0.0.1:9428/select/vmui/`. Stop the forward when finished.

The forward exercises VictoriaLogs locally. Test in-cluster access separately
as each client comes online. Vector should be able to ingest and receive
HTTP 403 for a query. Grafana should be able to query and receive HTTP 403
for an ingest call. Prometheus should reach `/metrics` and receive HTTP 403
for the other paths. An unrelated pod should be unable to connect to port
9428 at all.

## Exercise a planned restart

Use an approved maintenance window. VictoriaLogs runs one replica. Scaling
it to zero interrupts queries and ingestion while Vector buffers locally.
Keep a terminal ready to restore one replica if a check fails.

1. Verify VictoriaLogs, the Vector agents, and their
   [Prometheus targets](../monitoring/logging/README.md#scrapes-and-alerts)
   are healthy. Capture UTC timestamps and the storage identities below.
   The StatefulSet's `whenDeleted` and `whenScaled` policies and the PV
   reclaim policy must all be `Retain`.

   ```sh
   claim=server-volume-victoria-logs-0
   pv=$(k -n logging get pvc "$claim" -o jsonpath='{.spec.volumeName}')
   k -n logging get statefulset victoria-logs -o jsonpath='{.spec.persistentVolumeClaimRetentionPolicy}{"\n"}'
   k -n logging get pod victoria-logs-0 -o jsonpath='{.metadata.uid}{" "}{.spec.nodeName}{"\n"}'
   k -n logging get pvc "$claim" -o jsonpath='{.metadata.uid}{" "}{.spec.volumeName}{" "}{.status.phase}{"\n"}'
   k get pv "$pv" -o jsonpath='{.metadata.uid}{" "}{.spec.local.path}{" "}{.spec.persistentVolumeReclaimPolicy}{"\n"}'
   ```

2. Run a temporary fixture pod on a Ready worker with a healthy Vector agent.
   Use a worker other than VictoriaLogs' worker when possible. Write a unique
   marker to the fixture container's normal stdout and keep it running long
   enough for Vector to discover the log file. Query the marker through the
   [localhost forward](#smoke-test) before restarting. Record the fixture
   worker's `vector_buffer_size_events` for the `victoria_logs` disk buffer.

3. Scale VictoriaLogs to zero and wait for its pod to terminate gracefully.
   On the same fixture worker, write a new batch of uniquely numbered logs
   to a temporary pod's stdout while VictoriaLogs is down. Observe a rise
   in the worker's Vector buffer gauge. Use the [agent's direct metrics
   endpoint](vector.md#verify-delivery) if the Prometheus scrape interval
   exceeds the test window. Restore one replica promptly after observing
   the backlog, or when the outage budget expires. Leave Vector running
   throughout the test.

   ```sh
   k -n logging scale statefulset/victoria-logs --current-replicas=1 --replicas=0
   k -n logging wait --for=delete pod/victoria-logs-0 --timeout=90s
   # Emit the outage markers and check the buffer before restoring the replica.
   k -n logging scale statefulset/victoria-logs --current-replicas=0 --replicas=1
   k -n logging rollout status statefulset/victoria-logs --timeout=2m
   ```

4. Reopen the localhost forward and query the pre-restart marker and all
   outage markers. Verify the pod UID changed, the worker stayed the same,
   and the PVC UID, PV UID, and local path match the baseline. Check the
   Vector queue drains, discard counters do not rise, and the VictoriaLogs
   Prometheus target returns Up. Record the evidence and remove the fixture pods.

The exercise assumes the Vector worker and its buffer disk stay available.
If a worker fails simultaneously, it can lose its unread kubelet logs and
queued Vector data. If a live worker's buffer fills, Vector blocks and
kubelet rotation can remove unread files. A retry after an ambiguous HTTP
response may replay entries. A successful marker test demonstrates delivery
for the tested logs.

### LAB-53 exercise evidence

On 2026-12-10 UTC, the `lab53-e56766cb` fixture ran on `talos-x9q-80x`.
The baseline marker was searchable at 03:35:49. The VictoriaLogs pod was
absent at 03:36:07, and the fixture emitted 100 outage markers by 03:36:10.
Vector's disk queue rose from 0 to 9 events during the outage and returned
to 0 by 03:36:30. Its discard counter stayed at 0.

The replacement was Ready at 03:36:17 on `talos-h5q-d7w`. The pod UID
changed from `c4a8b021-cd3a-416c-a38e-f24107c17a89` to
`49c89a1c-b0fc-4d81-9042-ae0d26c34ead`. The PVC UID
`9e7dbc7d-61aa-40e0-8665-f85955f70aa0`, PV UID
`c293d73c-949c-4b8c-891f-cc9be9652646`, and PV path were unchanged.
At 03:36:22, all 101 fixture markers were searchable with no duplicate
fixture rows. Both temporary pods were removed. Prometheus returned all
eight logging targets Up and no active logging alerts.

## Recover after loss of the backing worker or volume

If the worker and SSD can be recovered, keep the bound PVC. Restore the
original node and confirm the dedicated XFS mount and marker using the
[Local Path procedure](../README.md#local-path-provisioner). Start or wait
for the StatefulSet on that volume and query a known older log. A local PV
remains tied to its original worker.

With confirmed permanent loss, a fresh volume starts with empty history.
Previously delivered logs on the lost SSD require an independent VictoriaLogs
data backup. The OpenBao archive contains configuration for rebuilding the
deployment. Surviving Vector agents can flush whatever remains in their
queues, subject to retention and the available buffer space.

1. Record the old claim, PV, storage path, and node. Keep the old worker
   cordoned. Scale the StatefulSet to zero and verify its pod is gone.
   If the pod is stuck on an unreachable worker, confirm the worker is
   fenced or the old process is stopped before removing the stale pod.
2. Check that another eligible R640 is Ready, schedulable, has the prepared
   `/var/mnt/local-path` XFS mount, and is separate from the Prometheus worker.
   Verify the `local-path-ssd` provisioner is healthy and the old PV reclaim
   policy is `Retain`.
3. After authorizing the history-loss decision, remove **only** the old PVC.
   Confirm the StatefulSet remains at zero and the old PV is `Released`.
   Keep the old PV and disk for any later recovery attempt.

   ```sh
   k -n logging delete pvc server-volume-victoria-logs-0 --wait=true --timeout=90s
   k get pv "$pv" -o jsonpath='{.status.phase}{"\n"}'
   ```

4. Scale to one replica. The StatefulSet recreates the PVC.
   `WaitForFirstConsumer` lets scheduling select a worker before provisioning
   the new volume. Confirm new PVC and PV UIDs, the correct PV node affinity,
   a local XFS path, and pod readiness. Run the [smoke test](#smoke-test)
   and verify fresh Vector logs arrive. Check that filesystem monitoring
   selects the new worker, and record the cutover time and history gap.

   ```sh
   k -n logging scale statefulset/victoria-logs --current-replicas=0 --replicas=1
   k -n logging rollout status statefulset/victoria-logs --timeout=5m
   k -n logging get pod,pvc -o wide
   ```

   If the Helm release also needs rebuilding, use the pinned chart and
   committed values in [Roll out](#roll-out) after retiring the lost claim.

## Roll back

For an upgrade, use `helm history` and `helm rollback` with
`--kube-context sebalabs-kosmos-a --namespace logging` and verify readiness.
For a first install, use `helm uninstall victoria-logs` with the same context
and namespace. Keep the namespace, policies and retained PVC so reinstalling
the same release can reuse the data. Recheck the PV and PVC after uninstall.
