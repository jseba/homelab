# Flux Layer-0 Bootstrap (`k8s/bootstrap/flux-system/`)

Minimal, digest-pinned Flux deployment running only `source-controller` and `kustomize-controller` (~128 MiB combined RAM requests) to permanently reconcile Layer-0 cluster foundations (`k8s/bootstrap/`) from GCP Artifact Registry via keyless Workload Identity Federation before External Secrets Operator exists.

## Bootstrap Order (Single Post-`kubeadm` Apply)

After `kubeadm`, Cilium, and `tofu/gcp` WIF JWKS activation:

1. Apply Flux CRDs (`source.toolkit.fluxcd.io/v1`, `kustomize.toolkit.fluxcd.io/v1` from Flux v2.10.x).
2. Apply this directory:
   ```sh
   kubectl apply --server-side -k k8s/bootstrap/flux-system
   ```
3. Flux authenticates keylessly to `oci://us-central1-docker.pkg.dev/project-1ddac4e9-eb29-4bf1-b5b/kosmos-gitops/homelab-manifests` (`provider: gcp`, pod-level `GOOGLE_APPLICATION_CREDENTIALS`) and converges Waves 1–4 in strict `dependsOn` order:
   - **Wave 1 (`bootstrap-secrets-tls`)**: ESO, `cert-manager`, `trust-manager`, `google-cas-issuer`, bootstrap `SecretStore`s
   - **Wave 2 (`bootstrap-piraeus`)**: Piraeus operator, internal TLS `ExternalSecret`s, `LinstorCluster`, VLAN 240 `storage-interfaces` + `storage-path`, `piraeus-replicated` & `piraeus-local-flash`
   - **Wave 3 (`bootstrap-core-runtime`)**: OpenBao, shared private LAN Gateway (`172.16.80.17`), `kured`
   - **Wave 4 (`bootstrap-operators-argocd`)**: CloudNativePG + Barman Cloud operators and Argo CD (reconciling `k8s/apps/` only)
