# Prometheus bootstrap on kosmos-a

The `prometheus-stack` Helm release runs Prometheus, Alertmanager, and Grafana
in `monitoring`. Node exporter runs in `monitoring-node-exporter` with access to
the host namespaces and filesystems it measures. Alertmanager uses the chart's
discard receiver until LAB-35 configures delivery. LAB-34 covers the remaining
Talos scrape targets.

## Preview and deploy

Run from the repository root in `devenv shell`. Confirm
`talos-87f-5l9` is Ready and the [Local Path provisioner](../README.md#local-path-provisioner)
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

Use Kubernetes RBAC and loopback port forwarding for operator access. Run
each forward in a separate shell.

```sh
kubectl --context sebalabs-kosmos-a -n monitoring port-forward svc/prometheus-stack-grafana 3000:80
kubectl --context sebalabs-kosmos-a -n monitoring port-forward svc/prometheus-stack-prometheus 9090:9090
```

Open Grafana at `http://localhost:3000` and Prometheus at
`http://localhost:9090`. Authorized operators can retrieve the generated
Grafana login from the `prometheus-stack-grafana` Secret in `monitoring`
(`admin-user` and `admin-password`). Store any manually edited dashboards
outside Grafana before a pod replacement. Bootstrap dashboards and the
Prometheus data source are provisioned by the chart.
