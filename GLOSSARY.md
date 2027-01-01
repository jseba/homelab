# Glossary

This repository manages homelab infrastructure, including FreeBSD router configuration, Arista switches, Dell iDRAC settings, and the bare-metal Kubernetes platform.

## Language

### iDRAC settings

**Owned settings job**:
An iDRAC configuration job attributable to the current BIOS or persistent boot-order stage by verified submission or explicitly authorized, verified recovery. Matching job type or pending values alone do not establish ownership.

**Settings convergence**:
The reviewed BIOS or persistent boot-order settings are active on the device, and no pending settings work remains, as shown by fresh observations. A successful job report alone does not prove convergence.

### Cluster topology and GitOps

**Converged control plane**:
An always-on Dell PowerEdge R640 (`kcp01..03` at `U12`, `U14`, `U16`) running upstream `kubeadm` control-plane static pods (`kube-apiserver`, `etcd`, `kube-controller-manager`, `kube-scheduler`, `kube-vip` advertising `k8s.int.jseba.dev`) alongside general workloads and a physically separate `2×800 GB` RAID0 LINSTOR `lvmThin` pool, hardened by SELinux Enforcing, Pod Security Admission, and `hostPath` admission policies.

**Elastic standby worker**:
A pre-installed, pre-joined Dell PowerEdge R640 (`kew01..03` at `U11`, `U13`, `U15`) with a single `800 GB` OS/cache SSD and stateless `diskless` DRBD VLAN 240 connectivity, powered on and off via iDRAC9 Redfish by upstream `cluster-autoscaler` (`externalgrpc`) and pruned from Kubernetes `Node` inventory while powered `Off`.

**Thermal buffer slot**:
A powered-off 1U elastic standby worker interleaved vertically between always-on servers (`U11`, `U13`, `U15`) to prevent chassis-to-chassis heat conduction; `U11` (`kew01`) carries the lowest autoscaler wake priority to keep a cold 1U air gap directly above `U9–10`'s spinning HDDs (`khdd01`, pool `k8s-hdd-01`).

**Layer-0 bootstrap**:
The `k8s/bootstrap/` manifest tree permanently reconciled by Flux (`source-controller` + `kustomize-controller`) from the `kosmos-gitops` GCP Artifact Registry OCI artifact via keyless GCP Workload Identity Federation, sequencing cluster foundations (External Secrets, TLS issuers, Piraeus, OpenBao, LAN Gateway, `kured`, CloudNativePG operators, and Argo CD itself) so Argo CD never circularly self-manages its own dependencies.

**Layer-1 workloads**:
The `k8s/apps/` manifest tree reconciled by Argo CD from the `kosmos-gitops` OCI artifact once Layer-0 bootstrap is healthy, covering platform observability, CNPG database clusters, Authentik, Nautobot, SeaweedFS, `cluster-autoscaler`, and user applications, with `AppProject` boundaries denying write access to Layer-0 namespaces.

### Git forge and CI

**GitOps publisher boundary**:
The isolated `woodpecker-gitops-publish` namespace and dedicated `role=gitops-publisher` Woodpecker agent that assumes `sebalabs-k8s-gitops-publisher` via AWS IAM OIDC (`oidc.apps.jseba.dev`) with scoped ECR push (`sebalabs/gitops-manifests` only) and AWS KMS Cosign signing access for protected `main`-branch OCI manifest publishing, separated by RBAC, admission policy, and Cilium `NetworkPolicy` from general CI step pods in `woodpecker-runs`.

**Break-glass push mirror**:
The private GitHub repository (`github.com/jseba/homelab`) kept continuously synchronized by automated Forgejo push-mirroring whose `.github/workflows/publish-gitops-oci.yml` workflow is restricted to manual `workflow_dispatch` triggers, allowing cold-cluster or in-cluster forge outage recovery to push and KMS Cosign-sign AWS ECR `sebalabs/gitops-manifests` without racing steady-state Woodpecker publishing or creating a circular Layer-0/Layer-1 bootstrap dependency.

### Dedicated OCI registry

**Trust-tier OCI namespace**:
The top-level repository prefix structure in Project Zot (`https://registry.apps.jseba.dev`, `ADR 0004`) partitioning signed release artifacts (`production/<org>/<repo>/<image>:<tag>`), reserved ephemeral branch/PR scratch images (`branches/<org>/<repo>/<image>:<branch-or-pr-tag>`, hard-denied outside `woodpecker-runs` by `ValidatingAdmissionPolicy/zot-production-tier-guardrail`), and on-demand upstream pull-through mirrors (`cache/<upstream>/...`) over a single deduplicated SeaweedFS S3 bucket (`zot-storage`).

**OCI registry publisher boundary**:
The isolated `woodpecker-registry-publish` namespace (`role=registry-publisher`, `PSA restricted`) where `ServiceAccount/oci-publisher` receives admission-injected short-lived projected OIDC tokens strictly on non-clone `publish-*` containers—authenticating keylessly to Project Zot (`audience: zot`, zero `"delete"` permission, push-once CEL immutability on every non-`main` tag) and to AWS KMS (`alias/sebalabs-k8s-oci-cosign`, isolated from `alias/sebalabs-k8s-gitops-cosign`) via `sebalabs-k8s-oci-publisher`.

**Offline OCI layer assembly**:
Deterministic on-disk composition (`scripts/append-oci-layer.py`) of Chainguard `apko` base tarballs and SHA-256-verified extra layers into a validated `.out/image.tar` inside unprivileged build steps before `crane push`, eliminating remote temporary staging tags and CI registry `delete` permissions.
