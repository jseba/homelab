# Vector pod logs on kosmos-a

LAB-50 uses Vector's Agent chart in the `logging-agents` namespace. Each reachable
Linux node runs one collector, including the tainted control plane. The
collector tails CRI files under the read-only `/var/log/pods` mount and uses
its ServiceAccount to list and watch pod, namespace, and node metadata.
Vector's own logs are excluded to avoid a collection loop.

Only `cluster`, `namespace`, `pod`, `container`, and `node` are stream fields.
The collector uses the CRI timestamp and preserves the message, plus string
`level` and `trace_id` when present in JSON. It drops other structured
fields and Kubernetes labels and annotations. It masks recognized credential
patterns in log text. Applications must keep credentials out of their logs
because unrecognized secrets in messages can still be searchable.

Each agent has a 512 MiB disk buffer under `/var/lib/vector-kubernetes-logs`
on its node. Vector blocks upstream when the buffer fills. During an extended
outage, kubelet rotation can remove files before Vector reads them. The data
directory also holds checkpoints and survives pod replacement on the same node.

## Preview and roll out

Run from the repository root in the devenv shell. Confirm VictoriaLogs is Ready
in `logging`.

```sh
context=sebalabs-kosmos-a
k() { kubectl --context "$context" "$@"; }
work_dir=$(mktemp -d)
. omni/logging/vector-chart.lock
archive="vector-$version.tgz"
chart="$work_dir/$archive"
curl -fL "https://github.com/vectordotdev/helm-charts/releases/download/vector-$version/$archive" -o "$chart"
printf '%s  %s\n' "$sha256" "$chart" | shasum -a 256 -c
```

Stop if the checksum fails. When updating the pin, use the published digest
in the [Vector Helm index](https://helm.vector.dev/index.yaml).

```sh
helm lint "$chart" -f omni/logging/vector-values.yaml
helm template vector "$chart" --namespace logging-agents \
  -f omni/logging/vector-values.yaml > "$work_dir/rendered.yaml"
cat "$work_dir/rendered.yaml"
```

Apply the fail-closed admission policy and binding before creating
`logging-agents`. This namespace uses Privileged enforcement for Vector's
two required hostPath mounts, with Restricted audit and warnings. The
admission policy limits pod creation to the Vector DaemonSet controller,
allows administrators to dry-run previews, and checks the host mounts and
container security settings. Only trusted operators should have write access
to the collector workload and configuration.

```sh
k apply --server-side --dry-run=server -f omni/logging/vector-admission.yaml
k apply --server-side -f omni/logging/vector-admission.yaml
yq 'select(.kind == "Namespace")' omni/logging/vector-namespace.yaml | k apply --server-side -f -
k apply --server-side --dry-run=server -f omni/logging/vector-namespace.yaml
k apply --server-side -f omni/logging/vector-namespace.yaml
sh omni/logging/test-vector-admission.sh "$context" "$work_dir/rendered.yaml"
k apply --server-side --dry-run=server --field-manager=helm -f "$work_dir/rendered.yaml"
k apply --server-side --dry-run=server -f omni/logging/network-policy.yaml
k apply --server-side -f omni/logging/network-policy.yaml
yq 'select(.kind == "NetworkPolicy")' omni/monitoring/logging/scrapes.yaml |
  k apply --server-side --dry-run=server -f -
yq 'select(.kind == "NetworkPolicy")' omni/monitoring/logging/scrapes.yaml |
  k apply --server-side -f -
```

The admission test must accept the rendered Pod and reject the unsafe
variants before rollout. The Cilium policy allows `POST /insert/jsonline`
from the `vector` ServiceAccount and Vector pods in `logging-agents`.
Apply the metrics NetworkPolicy before starting Vector so only Prometheus
can reach the pod's metrics port.

```sh
helm upgrade --install vector "$chart" --kube-context "$context" \
  --namespace logging-agents -f omni/logging/vector-values.yaml --wait --timeout 5m
k -n logging-agents rollout status daemonset/vector --timeout=2m
k -n logging-agents get daemonset vector
k -n logging-agents get pods -l app.kubernetes.io/name=vector,app.kubernetes.io/instance=vector -o wide
k get nodes
```

Compare pod placement with the Ready nodes. Investigate missing agents on
Ready nodes before considering the rollout healthy. Unreachable nodes or
nodes where Cilium has not started cannot ship logs.

## Verify delivery

Use [the VictoriaLogs localhost forward](README.md#smoke-test) and query
counts grouped by namespace and node. The response only includes metadata
and counts.

```sh
curl -fsS -G http://127.0.0.1:9428/select/logsql/query \
  --data-urlencode 'query={cluster="kosmos-a"} _time:30m | stats by (namespace,node) count() rows'
```

Check that counts include the control plane, reachable workers, and
`kube-system`, `monitoring`, `openbao`, `piraeus-datastore`, `cert-manager`,
and `external-secrets`. For a quiet namespace, expand the time range or wait
for a known log entry. Check a synthetic plain-text and a JSON log with a
known message, level, and trace ID. For a redaction check, use a fabricated
credential and confirm the credential is absent from the resulting record.

To inspect metrics directly, forward port 9598 from an agent pod. Check
`vector_component_discarded_events_total` and
`vector_component_errors_total` for errors during the check.

```sh
k -n logging-agents port-forward --address 127.0.0.1 pod/<vector-pod> 9598:9598
```

## Roll back

For an upgrade, use `helm history` and `helm rollback` for release `vector`
with `--kube-context sebalabs-kosmos-a --namespace logging-agents`. To remove a first
install, use `helm uninstall vector` with the same context and namespace.
Keep the node-local state directory so a reinstall can resume from its
checkpoints and drain any queued events.
