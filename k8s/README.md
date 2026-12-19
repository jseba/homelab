# Kubernetes Manifests (`k8s/`)

This directory holds the declarative Kubernetes configuration for the bare-metal openSUSE Leap Micro 6.2 + upstream `kubeadm` cluster (`k8s.int.jseba.dev` / `172.16.80.16:6443`). It is packaged as a single-layer OCI artifact (`oci://us-central1-docker.pkg.dev/project-1ddac4e9-eb29-4bf1-b5b/kosmos-gitops/homelab-manifests`) by [`.github/workflows/publish-gitops-oci.yml`](../.github/workflows/publish-gitops-oci.yml).

## Ownership Boundary

- **`k8s/bootstrap/` (Layer-0 — permanently reconciled by Flux)**:
  - `cilium/`: Cilium CNI (`kubeProxyReplacement: true`, `k8s.int.jseba.dev:6443`, VLAN 240 bypass) and Gateway API CRD renderer.
  - `secrets/`: External Secrets Operator, `cert-manager`, `trust-manager`, `google-cas-issuer`, OpenBao (`piraeus-replicated`), and WIF bootstrap stores.
  - `piraeus/`: Piraeus/LINSTOR operator configuration (`leap-micro-storage`, `lvm-thin-flash`, `k8s-ssd-01`), VLAN 240 interface reconciler (elastic-aware), and unified `piraeus-replicated` / `piraeus-local-flash` StorageClasses.
  - `workload-endpoints/`: Shared private LAN Gateway (`172.16.80.17`), Cilium L2 announcement policy, ACME issuers, and external-dns.
  - `argocd/`: Argo CD bootstrap secrets and GitOps engine configuration.
- **`k8s/apps/` (Layer-1 — reconciled by Argo CD)**:
  - `logging/`: VictoriaLogs (`piraeus-replicated`) and Vector DaemonSet (`spc_t` SELinux label, fail-closed `ValidatingAdmissionPolicy`).
  - `monitoring/`: `kube-prometheus-stack` (`piraeus-replicated`, direct `etcd`/`kube-scheduler`/`kube-controller-manager` scrapes, elastic-aware LINSTOR alerts, `etcd` `wal_fsync` alerts).
  - `authentik/`, `nautobot/`, `seaweedfs/`: Stateful platform services using `piraeus-local-flash` (`-g2` Barman backup generations) and host-native ZFS mounts (`/srv/k8s-hdd-01/seaweedfs`).

See [ADR 0001](../docs/adr/0001-leap-micro-upstream-kubernetes.md) for the full architecture and node topology (`kcp01`–`kcp03`, `kew01`–`kew03`, `kssd01`, `khdd01`).
