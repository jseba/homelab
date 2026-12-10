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
compatibility checks. Prometheus
in `monitoring` uses `GET /metrics`. Additional ingress allow
rules for the same pods and port can weaken these restrictions.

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

## Roll back

For an upgrade, use `helm history` and `helm rollback` with
`--kube-context sebalabs-kosmos-a --namespace logging` and verify readiness.
For a first install, use `helm uninstall victoria-logs` with the same context
and namespace. Keep the namespace, policies and retained PVC so reinstalling
the same release can reuse the data. Recheck the PV and PVC after uninstall.
