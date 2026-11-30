#!/bin/sh
set -eu

context=${1:?usage: mark-ssd.sh kube-context node[=/dev/device] ...}
shift
[ "$#" -gt 0 ] || { echo 'Specify at least one verified SSD worker' >&2; exit 2; }
namespace=local-path-storage
run="$(date +%s)-$$"
selector="app.kubernetes.io/name=local-path-mark,kosmos.local/marker-run=$run"
workdir=$(mktemp -d)
created=0

cleanup() {
  status=$?
  trap - EXIT HUP INT TERM
  if [ "$created" -eq 1 ]; then
    kubectl --context "$context" --namespace "$namespace" --request-timeout=70s delete pods -l "$selector" --ignore-not-found --wait=true --timeout=60s || status=1
  fi
  rm -rf "$workdir"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

i=0
for target do
  node=${target%%=*}
  source=/dev/sda5
  if [ "$node" != "$target" ]; then
    source=${target#*=}
    device=${source#/dev/}
    case "$device" in
      ''|.|..|*[!a-zA-Z0-9._-]*) echo "Invalid SSD mount source: $source" >&2; exit 2 ;;
    esac
    [ "$source" = "/dev/$device" ] || { echo "Invalid SSD mount source: $source" >&2; exit 2; }
  fi
  case "$node" in
    ''|*[!a-z0-9.-]*|[.-]*|*[.-]) echo "Invalid Kubernetes hostname: $node" >&2; exit 2 ;;
  esac
  i=$((i + 1))
  name="local-path-mark-$run-$i"
  manifest="$workdir/$i.yaml"
  cat > "$manifest" <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: $name
  namespace: $namespace
  labels:
    app.kubernetes.io/name: local-path-mark
    kosmos.local/marker-run: "$run"
spec:
  nodeSelector:
    kubernetes.io/hostname: $node
  restartPolicy: Never
  automountServiceAccountToken: false
  activeDeadlineSeconds: 120
  securityContext:
    runAsUser: 0
    runAsGroup: 0
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: mark
      image: docker.io/library/busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: [ALL]
      env:
        - name: NODE_NAME
          valueFrom:
            fieldRef:
              fieldPath: spec.nodeName
        - name: SSD_MOUNT_SOURCE
          value: "$source"
      command: ["/bin/sh", "-ec"]
      args:
        - |
EOF
  cat >> "$manifest" <<'EOF'
          fail() { echo "ERROR node=$NODE_NAME: $*" >&2; exit 1; }
          # mountinfo fields before the separator are stable for these paths.
          awk -v source="$SSD_MOUNT_SOURCE" '
            $5 == "/ssd" {
              count++
              for (i = 7; i <= NF && $i != "-"; i++) {}
              if ($4 != "/" || i > NF || $(i+1) != "xfs" || $(i+2) != source) bad = 1
            }
            END { exit !(count == 1 && !bad) }
          ' /proc/self/mountinfo || fail "unexpected /ssd mount source, filesystem, or root"
          ssd_device=$(stat -c '%d' /ssd) || fail "cannot stat /ssd"
          parent_device=$(stat -c '%d' /parent) || fail "cannot stat /parent"
          [ "$ssd_device" != "$parent_device" ] || fail "/ssd and /parent are on the same device"
          root_meta=$(stat -c '%u:%g:%a' /ssd) || fail "cannot stat /ssd metadata"
          case "$root_meta" in
            0:0:755|0:0:750|0:0:700) ;;
            *) fail "unsafe /ssd ownership or permissions: $root_meta" ;;
          esac
          marker=/ssd/.kosmos-local-path-ssd
          validate_marker() {
            [ ! -L "$marker" ] && [ -f "$marker" ] || return 1
            [ "$(stat -c '%u:%g:%a' "$marker")" = '0:0:444' ] || return 1
            printf 'kosmos-local-path-ssd-v1\n' | cmp -s - "$marker"
          }
          if [ -e "$marker" ] || [ -L "$marker" ]; then
            validate_marker || fail "existing marker is invalid; refusing to overwrite"
          else
            tmp=$(mktemp /ssd/.kosmos-local-path-ssd.tmp.XXXXXX) || fail "cannot create temporary marker"
            trap 'rm -f "$tmp"' EXIT HUP INT TERM
            printf 'kosmos-local-path-ssd-v1\n' > "$tmp"
            chmod 444 "$tmp"
            if ! ln -T "$tmp" "$marker"; then
              validate_marker || fail "marker collision; refusing to overwrite"
            fi
            rm -f "$tmp"
            trap - EXIT HUP INT TERM
            validate_marker || fail "marker verification failed"
          fi
          echo "node=$NODE_NAME marker=$marker"
          df -B1 /ssd
      volumeMounts:
        - name: ssd
          mountPath: /ssd
        - name: parent
          mountPath: /parent
          readOnly: true
  volumes:
    - name: ssd
      hostPath:
        path: /var/mnt/local-path
        type: Directory
    - name: parent
      hostPath:
        path: /var/mnt
        type: Directory
EOF
  # Include a possibly-created pod in cleanup even if the API response is lost.
  created=1
  kubectl --context "$context" --namespace "$namespace" --request-timeout=30s create -f "$manifest"
done

result=0
i=0
for target do
  node=${target%%=*}
  i=$((i + 1))
  name="local-path-mark-$run-$i"
  if kubectl --context "$context" --namespace "$namespace" --request-timeout=10s get "pod/$name" -o jsonpath='{.status.phase}' | grep -qx Failed; then
    kubectl --context "$context" --namespace "$namespace" --request-timeout=15s logs "pod/$name" >&2
    exit 1
  fi
  if ! kubectl --context "$context" --namespace "$namespace" --request-timeout=140s wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$name" --timeout=130s; then
    echo "ERROR: marker pod $name on $node did not succeed" >&2
    result=1
  fi
  if ! kubectl --context "$context" --namespace "$namespace" --request-timeout=30s logs "pod/$name"; then
    echo "ERROR: unable to get logs for $name" >&2
    result=1
  fi
done
exit "$result"
