# Cluster Autoscaler (`idrac-externalgrpc` Provider)

Kubernetes manifests for the in-cluster Dell iDRAC9 Redfish `externalgrpc` cloud-provider service ([services/idrac-externalgrpc/](../../../services/idrac-externalgrpc/)), enabling upstream Kubernetes `cluster-autoscaler` (wired in `LAB-105`) to power on and gracefully power off the three elastic R640 workers (`kew01`, `kew02`, `kew03`) on demand.

## Security & Blast-Radius Boundaries

1. **Elastic-only BMC scope**: OpenBao (`services/cluster-autoscaler/idrac`, role `eso-openbao-cluster-autoscaler`), `ExternalSecret/idrac-elastic-credentials`, `ConfigMap/idrac-externalgrpc-config`, and `ClusterRole/idrac-externalgrpc` are restricted exclusively to `kew01` (`U11`), `kew02` (`U13`), and `kew03` (`U15`). iDRAC credentials for `kcp01..03`, `kssd01`, and `khdd01` never enter OpenBao or the cluster.
2. **Strict egress isolation**: `NetworkPolicy/default-deny-all` plus `CiliumNetworkPolicy/idrac-externalgrpc` permit egress solely to `kube-dns` (`53`), `kube-apiserver` (`6443`), and TCP `443` on the three elastic iDRAC9 `/32` endpoints (`172.16.7.138/32`, `172.16.8.227/32`, `172.16.14.142/32`).
3. **Redfish prechecks & graceful power-off**: Every power write verifies hardware identity (`System.Embedded.1`, `UUID`, `Model`), `BootSourceOverrideEnabled == "Disabled"`, and zero active/scheduled `JID_*` iDRAC jobs. Scale-down verifies the Kubernetes `Node` is cordoned and drained of non-DaemonSet pods, issues only `GracefulShutdown` (never `ForceOff` or `iDRAC.Reset`), polls until `PowerState == "Off"`, and deletes the `Node` object.
