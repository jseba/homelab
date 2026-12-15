#!/bin/sh
set -eu

context=${1:-sebalabs-kosmos-a}
mode=${2:-plan}
case "$mode" in
  plan|apply) ;;
  *)
    echo "usage: $0 [kube-context] [plan|apply]" >&2
    exit 2
    ;;
esac

script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
namespace=hdd-storage-ops
run="$(date +%s)-$$"
job_name="hdd-pool-${mode}-${run}"
workdir=$(mktemp -d)
created=0

cleanup() {
  status=$?
  trap - EXIT HUP INT TERM
  if [ "$created" -eq 1 ]; then
    kubectl --context "$context" --namespace "$namespace" --request-timeout=60s \
      delete job "$job_name" --ignore-not-found --wait=true --timeout=60s >/dev/null 2>&1 || status=1
  fi
  rm -rf "$workdir"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# Reconcile declarative namespace, pool spec, and reconciler script.
kubectl --context "$context" apply --server-side -f "$script_dir/pool.yaml"

if [ "$mode" = "apply" ]; then
  mnt_readonly=false
  mnt_propagation=Bidirectional
else
  mnt_readonly=true
  mnt_propagation=HostToContainer
fi

cat > "$workdir/job.yaml" <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: ${job_name}
  namespace: ${namespace}
  labels:
    app.kubernetes.io/name: hdd-pool-reconciler
    kosmos.local/reconcile-mode: "${mode}"
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 300
  template:
    metadata:
      labels:
        app.kubernetes.io/name: hdd-pool-reconciler
        kosmos.local/reconcile-mode: "${mode}"
    spec:
      nodeSelector:
        k8s.jseba.dev/zfs-pool-kosmos-hdd: "true"
      restartPolicy: Never
      automountServiceAccountToken: false
      hostPID: false
      securityContext:
        runAsUser: 0
        runAsGroup: 0
      containers:
        - name: reconcile
          image: docker.io/library/busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec
          securityContext:
            privileged: true
          env:
            - name: MODE
              value: "${mode}"
            - name: NODE_NAME
              valueFrom:
                fieldRef:
                  fieldPath: spec.nodeName
          command: ["/bin/sh", "/reconciler/reconcile.sh"]
          volumeMounts:
            - name: spec
              mountPath: /spec
              readOnly: true
            - name: reconciler
              mountPath: /reconciler
              readOnly: true
            - name: dev
              mountPath: /dev
            - name: sys
              mountPath: /sys
              readOnly: true
            - name: host-usr-local-sbin
              mountPath: /host/usr/local/sbin
              readOnly: true
            - name: host-usr-local-lib
              mountPath: /host/usr/local/lib
              readOnly: true
            - name: host-lib
              mountPath: /host/lib
              readOnly: true
            - name: host-var-mnt
              mountPath: /var/mnt
              readOnly: ${mnt_readonly}
              mountPropagation: ${mnt_propagation}
      volumes:
        - name: spec
          configMap:
            name: hdd-pool-spec
        - name: reconciler
          configMap:
            name: hdd-pool-reconciler
            defaultMode: 0555
        - name: dev
          hostPath:
            path: /dev
            type: Directory
        - name: sys
          hostPath:
            path: /sys
            type: Directory
        - name: host-usr-local-sbin
          hostPath:
            path: /usr/local/sbin
            type: Directory
        - name: host-usr-local-lib
          hostPath:
            path: /usr/local/lib
            type: Directory
        - name: host-lib
          hostPath:
            path: /lib
            type: Directory
        - name: host-var-mnt
          hostPath:
            path: /var/mnt
            type: Directory
EOF

created=1
kubectl --context "$context" create -f "$workdir/job.yaml"

# Wait until the job either completes or fails.
deadline=$(( $(date +%s) + 180 ))
while :; do
  succeeded=$(kubectl --context "$context" --namespace "$namespace" \
    get "job/${job_name}" -o jsonpath='{.status.succeeded}' 2>/dev/null || true)
  failed=$(kubectl --context "$context" --namespace "$namespace" \
    get "job/${job_name}" -o jsonpath='{.status.failed}' 2>/dev/null || true)
  if [ "${succeeded:-0}" -ge 1 ]; then
    break
  fi
  if [ "${failed:-0}" -ge 1 ]; then
    kubectl --context "$context" --namespace "$namespace" logs "job/${job_name}" >&2 || true
    exit 1
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "ERROR: timed out waiting for job/${job_name}" >&2
    kubectl --context "$context" --namespace "$namespace" logs "job/${job_name}" >&2 || true
    exit 1
  fi
  sleep 2
done

kubectl --context "$context" --namespace "$namespace" logs "job/${job_name}"
