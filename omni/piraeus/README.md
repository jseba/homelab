# Piraeus storage on VLAN 240

`talos-yl7-iyo` (R740xd) is the only diskful node, using the existing
`r04-hgst/linstor` dataset. It serves the six diskless workers (five R640s and
`talos-ng8-g89`) on VLAN 240; the control plane is not a storage client. The non-default
`piraeus-hgst` StorageClass uses DRBD/TCP and provides no storage failover.
RoCE v2 is tested only on disposable claims on the verified RoCE nodes.

Run from the repository root in `devenv shell`:

```sh
k() { kubectl --context sebalabs-kosmos-a "$@"; }
l() { k -n piraeus-datastore exec deploy/linstor-controller -- linstor "$@"; }
```

`piraeus-hgst` references the LINSTOR resource group `kosmos-hgst-pilot`
in its immutable parameters. CSI can remove the group when the last volume
is reclaimed and recreate it when the next claim is provisioned.

1. Verify the [storage workers](../README.md#storage-vlan-on-workers) are
   Ready, the storage VLAN routes are connected, and `r04-hgst` is imported.
   Verify `drbd` and `drbd_transport_tcp` in `/proc/modules` and `disabled`
   in `/sys/module/drbd/parameters/usermode_helper` on each storage worker.
   Do not reboot a node automatically if it does not converge.
2. Install the [Piraeus v2.12.1 release](https://github.com/piraeusdatastore/piraeus-operator/releases/tag/v2.12.1).
   Keep the namespace and RBAC from the release. Wait for the operator and
   its webhook certificate service to be ready.

   ```sh
   work=$(mktemp -d)
   manifest=https://github.com/piraeusdatastore/piraeus-operator/releases/download/v2.12.1/manifest.yaml
   curl --fail --silent --show-error --location "$manifest" --output "$work/piraeus.yaml"
   echo "b3b9ca9069d32ef8b696e803e3a3988e00c7ae61c65a6f1c02d3a1271051f256  $work/piraeus.yaml" | shasum -a 256 -c
   yq 'select(.kind == "Namespace")' "$work/piraeus.yaml" | k apply --server-side -f -
   k apply --server-side --dry-run=server -f "$work/piraeus.yaml"
   k apply --server-side -f "$work/piraeus.yaml"
   rm -r -- "$work"
   k -n piraeus-datastore rollout status deploy/piraeus-operator-controller-manager --timeout=120s
   k -n piraeus-datastore rollout status deploy/piraeus-operator-gencert --timeout=120s
   ```

3. Sync `linstor-controller-internal-tls` and
   `linstor-satellite-internal-tls` into `piraeus-datastore` via
   `just tofu-gcp apply` (from `tofu/gcp/linstor-*-internal-tls.sops.json`) and
   `omni/secrets/bootstrap-external-secrets.yaml` (tracking GSM `version: active`).
   For initial generation or rotation, follow the
   [upstream OpenSSL procedure](https://piraeus.io/docs/v2.12.1/how-to/internal-tls/#provision-keys-and-certificates-using-openssl)
   in a private workspace, encrypt the verified pair with
   `just gcp-encrypt-secret linstor-controller ...` / `linstor-satellite ...`,
   and apply with `just tofu-gcp apply`. Never commit plaintext keys. Before
   expiry, rotate the pair together using the same CA, or replace the CA and
   both certs in one coordinated maintenance window. This TLS protects
   controller-to-satellite traffic; the DRBD payload uses the isolated VLAN, not
   those TLS sessions.
4. Preview and then apply `cluster.yaml` with `k apply --server-side -f`.
   Confirm the selected satellites are Online over SSL and `hgst-zfs` is
   present only on the owner. Verify the backend from the owner satellite
   with `zfs list -o name,available,mountpoint r04-hgst/linstor`.
5. Reconcile the LINSTOR `storage` VLAN 240 interfaces with
   [`storage-interfaces.yaml`](storage-interfaces.yaml), then apply
   [`storage-path.yaml`](storage-path.yaml). The reconciliation Job waits for
   every configured satellite to be `ONLINE`, registers missing `storage`
   interfaces without touching the operator-managed `default-ipv4` control
   addresses, leaves matching interfaces unchanged, and fails without
   overwriting if `storage` already exists with a different IP or if an
   unconfigured satellite is present.

   ```sh
   k -n piraeus-datastore delete job/linstor-storage-interfaces --ignore-not-found
   k apply --server-side --dry-run=server -f omni/piraeus/storage-interfaces.yaml
   k apply --server-side -f omni/piraeus/storage-interfaces.yaml
   k -n piraeus-datastore wait --for=condition=Complete job/linstor-storage-interfaces --timeout=180s
   k -n piraeus-datastore logs job/linstor-storage-interfaces
   k apply --server-side -f omni/piraeus/storage-path.yaml
   k wait --for=condition=Configured linstornodeconnection/storage-vlan-240 --timeout=60s
   l node-connection list-properties talos-yl7-iyo talos-x9q-80x
   ```

   Verify that each worker has only the expected `Paths/vlan-240` endpoints
   referring to `storage` before allowing a claim. Keep DRBD's TCP 7000–7099
   reachable only across the isolated path; the controller reaches satellites
   separately on TCP 3367 with TLS.
   The 100-port range is shared by the DRBD resources on the storage owner;
   review utilization before expanding the number of PVCs.
6. Apply `storage-class.yaml` and [verify with a disposable PVC](#verify-storage).

Do not uninstall the operator, delete its LINSTOR metadata CRDs, or remove
these Talos patches while any PVC depends on this deployment. Clients cannot
serve I/O when the R740xd or its storage link is unavailable.

## Verify storage

Copy `storage-class.yaml` to a temporary manifest. Give it a unique class
name and LINSTOR resource group, set `reclaimPolicy: Delete`, and leave
`piraeus-hgst` unchanged. Create a disposable 1 GiB RWO claim using the
temporary class and mount it in a pod pinned to a diskless worker with
`nodeSelector`.

1. Verify `l resource list-volumes` shows one diskful copy in `hgst-zfs`
   and one diskless client. On the client satellite, confirm `Connected`
   and `Diskless` with `drbdsetup status --verbose`. Check that
   `drbdsetup show --show-defaults` lists only the expected VLAN endpoints.
   Confirm established TCP sockets to the owner with `ss -nt`; DRBD can
   display the default transport as an empty string.
2. Write a marker, flush it with `sync`, and record its `sha256sum`.
   Delete the pod, wait for detachment, then mount the same claim in a
   replacement pod and compare checksums.
3. Delete the smoke pod and claim. Verify the PV and LINSTOR resource
   are gone before removing the temporary class and its resource group.

## Add diskless clients

After the [network rollout](../README.md#storage-vlan-on-workers), add the new
worker's VLAN 240 IP to [`storage-interfaces.yaml`](storage-interfaces.yaml)
and apply `cluster.yaml`. For each new worker, wait for its `LinstorSatellite`
to be `Configured`, its CSI node Pod to be Ready, and `linstor node list` to
show the satellite Online over SSL. Confirm it has only the diskless pool.
Run the interface reconciliation Job as in step 5, then apply `storage-path.yaml`.
Verify the new paths before using a PVC. No change to `piraeus-hgst` is needed.

Run the [disposable PVC check](#verify-storage) on each new worker.

## RoCE v2 experiment

Use disposable PVCs with separate LINSTOR resource groups. Set
`DrbdOptions/Net/transport: rdma` in only the RDMA StorageClass. Do not
change the shared node connection or the existing `piraeus-hgst` class.
In the RoCE experiment, the Talos v1.14.5 DRBD extension auto-loaded
`drbd_transport_rdma` when a disposable RDMA claim was attached.

Before measuring, verify each VLAN address has a RoCE v2 GID and the
diskless resource reports `Connected` with the expected `transport` and
VLAN peer addresses (`drbdsetup show --show-defaults`). VLAN 240 runs without
PFC or ECN. The two-client test covered near-line-rate owner egress,
not switch-buffer overflow, incast, or links flapping.
