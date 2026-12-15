# Bootstrap TLS with cert-manager and External Secrets

This is an explicit operator rollout, not a GitOps deployment. Human review and
approval are required before installation and before each apply or adoption.
Run from the repository root in `devenv shell`, with access to the existing
cluster and the separately provisioned Google foundation. On a cold rebuild,
restore cluster/Cilium first, then ESO and TLS, Piraeus, and finally OpenBao.
Only trusted Kubernetes operators may create stores or ExternalSecrets in the
participating namespaces; ESO itself retains cluster-wide Secret access.

Use a private encrypted workspace, `umask 077`, no shell tracing, and no
secret-bearing shell arguments, logs or Git files. Use secret environment
variables only transiently in isolated operator processes as described below.
Keep backups and CA private keys outside Kubernetes and Secret Manager. The legacy
serving CA key is SOPS/age-encrypted in the operator's iCloud Drive backup,
which is not an offline copy; retain an independently available age recovery
identity. This is a single-operator setup, not a PGP or multi-person quorum.
Review the intended project, ownership, existing writers and recovery copies
before proceeding.

```bash
set -euo pipefail
set +x
umask 077
k() { kubectl --context sebalabs-kosmos-a "$@"; }
work=$(mktemp -d) # on encrypted local storage; remove securely when finished
export GCP_PROJECT=project-1ddac4e9-eb29-4bf1-b5b
export WIF_AUDIENCE=//iam.googleapis.com/projects/194267936710/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes
[[ -n "$GCP_PROJECT" && "$WIF_AUDIENCE" =~ ^//iam\.googleapis\.com/projects/[0-9]+/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes$ ]]
```

Confirm these values against `omni/bootstrap-secrets.json` and the GCP root's
`wif_audience` output, and confirm the three workload identity bindings and
Secret Manager access are in place. Refresh the foundation if the cluster
issuer or signing keys changed. Check `k get nodes` and
`k -n kube-system get pods` before proceeding. Review any existing Helm release,
CRDs and their ownership and rendered scopes; do not replace an unrelated
release or CRDs. Reuse an existing release only after verifying ownership and
scope. Download the pinned chart, check its digest, render and review it:

```bash
curl --fail --silent --show-error --location \
  https://github.com/external-secrets/external-secrets/releases/download/helm-chart-2.15.0/external-secrets-2.15.0.tgz \
  --output "$work/external-secrets-2.15.0.tgz"
echo "ed94d41cc67e392ea45e370345eb491b0fdc21387f1aaaefcf8e2e6c85089e1d  $work/external-secrets-2.15.0.tgz" | shasum -a 256 -c
helm template external-secrets "$work/external-secrets-2.15.0.tgz" \
  --namespace external-secrets -f omni/secrets/eso-values.yaml > "$work/eso-rendered.yaml"
```

After human approval, install and wait for the namespaced CRDs and all three
deployments before creating stores:

```bash
helm --kube-context sebalabs-kosmos-a upgrade --install external-secrets \
  "$work/external-secrets-2.15.0.tgz" -n external-secrets --create-namespace \
  -f omni/secrets/eso-values.yaml --wait --timeout 120s
for crd in secretstores.external-secrets.io externalsecrets.external-secrets.io; do
  k wait --for=condition=Established "crd/$crd" --timeout=120s
done
for deployment in external-secrets external-secrets-webhook external-secrets-cert-controller; do
  k -n external-secrets rollout status "deployment/$deployment" --timeout=120s
done
```

Ensure namespaces `openbao`, `piraeus-datastore`, and `cluster-secrets` exist;
create only missing namespaces after review. Do not replace existing namespace
resources. Render the two stores with Mike Farah `yq`; only the two nonsecret
Google inputs are substituted. Review the output and server-side dry run before
applying it.

```bash
for ns in openbao piraeus-datastore cluster-secrets; do
  if ! k get namespace "$ns" >/dev/null 2>&1; then
    k create namespace "$ns"
  fi
done
yq '(. | select(.kind == "SecretStore") | .spec.provider.gcpsm.projectID) = strenv(GCP_PROJECT) |
  (. | select(.kind == "SecretStore") | .spec.provider.gcpsm.auth.workloadIdentityFederation.audience) = strenv(WIF_AUDIENCE) |
  (. | select(.kind == "SecretStore") | .spec.provider.gcpsm.auth.workloadIdentityFederation.serviceAccountRef.audiences[0]) = strenv(WIF_AUDIENCE)' \
  omni/secrets/google-stores.yaml > "$work/google-stores.yaml"
k apply --server-side --dry-run=server -f "$work/google-stores.yaml"
# After reviewing the dry run:
k apply --server-side -f "$work/google-stores.yaml"
for ns in openbao piraeus-datastore; do
  k -n "$ns" wait --for=condition=Ready secretstore/eso-gcpsm --timeout=120s
done
```

## Prepare and publish Piraeus TLS

Before adoption, inspect both existing Piraeus Secrets and all ownership and
writers, including Helm, operators and managed fields. Stop any competing
writer without deleting the Secrets. Record each existing UID, type and data in
private files for comparison; do not restart workloads. Both must be
`kubernetes.io/tls` with exactly `ca.crt`, `tls.crt`, `tls.key`; the keys must
match their certificates and the CA must verify the leaves. If only one exists,
recover the original pair from its CA or protected backup; never regenerate live
keys. If neither exists on a new cluster, follow the [pinned Piraeus OpenSSL
procedure](https://piraeus.io/docs/v2.12.1/how-to/internal-tls/#provision-keys-and-certificates-using-openssl),
but publish its files to Secret Manager instead of creating Kubernetes Secrets.

For an existing pair, capture JSON payloads and private before snapshots:

```bash
for name in linstor-controller-internal-tls linstor-satellite-internal-tls; do
  k -n piraeus-datastore get secret "$name" -o json > "$work/$name.before.json"
  jq -e '.type == "kubernetes.io/tls" and (.data | keys == ["ca.crt", "tls.crt", "tls.key"])' "$work/$name.before.json" >/dev/null
  jq -e '.data | map_values(@base64d)' "$work/$name.before.json" > "$work/$name.payload.json"
done
```
For a freshly generated Piraeus pair, place the CA, leaf and private key for
each name in private files, then construct the payload without passing their
contents as command arguments:

```bash
for name in linstor-controller-internal-tls linstor-satellite-internal-tls; do
  jq -n --rawfile ca "$work/$name.source.ca.crt" \
    --rawfile cert "$work/$name.source.tls.crt" \
    --rawfile key "$work/$name.source.tls.key" \
    '{"ca.crt": $ca, "tls.crt": $cert, "tls.key": $key}' > "$work/$name.payload.json"
done
```


For each Piraeus payload, privately extract and validate the certificate chain,
validity, intended usage and public-key match before upload. For example:

```bash
for name in linstor-controller-internal-tls linstor-satellite-internal-tls; do
  jq -e 'keys == ["ca.crt", "tls.crt", "tls.key"] and all(.[]; type == "string" and length > 0)' "$work/$name.payload.json" >/dev/null
  for field in ca.crt tls.crt tls.key; do
    jq -ej --arg field "$field" '.[$field]' "$work/$name.payload.json" > "$work/$name.$field"
  done
  openssl verify -CAfile "$work/$name.ca.crt" "$work/$name.tls.crt"
  openssl x509 -in "$work/$name.tls.crt" -pubkey -noout > "$work/$name.cert.pub"
  openssl pkey -in "$work/$name.tls.key" -pubout > "$work/$name.key.pub"
  cmp -s "$work/$name.cert.pub" "$work/$name.key.pub"
done
```

Retain the original JSON payload bytes for comparison. The operator needs
version-adder privileges on each matching
container. Upload only after review, read back each **numeric** version to a
private file and compare bytes. Capture the version printed by each upload;
never use `latest`.

```bash
for name in linstor-controller-internal-tls linstor-satellite-internal-tls; do
  gcloud secrets versions add "kosmos-a-$name" --project="$GCP_PROJECT" --data-file="$work/$name.payload.json"
done
# Set each value to the corresponding version printed above, then read back.
# OpenBao uses cert-manager, not a new Secret Manager TLS payload.
read -r -p 'Piraeus controller numeric version: ' CONTROLLER_TLS_VERSION
read -r -p 'Piraeus satellite numeric version: ' SATELLITE_TLS_VERSION
for version in "$CONTROLLER_TLS_VERSION" "$SATELLITE_TLS_VERSION"; do
  [[ "$version" =~ ^[1-9][0-9]*$ ]]
done
for pair in "linstor-controller-internal-tls:$CONTROLLER_TLS_VERSION" "linstor-satellite-internal-tls:$SATELLITE_TLS_VERSION"; do
  name=${pair%:*}; version=${pair##*:}
  gcloud secrets versions access "$version" --project="$GCP_PROJECT" --secret="kosmos-a-$name" --out-file="$work/$name.readback.json"
  cmp -s "$work/$name.payload.json" "$work/$name.readback.json"
done
```

After successful verification, commit the two Piraeus numeric pins as strings
in `omni/secrets/tls-versions.json`. Never commit payloads. Review every pin
change; numeric pins do not automatically pick up uploaded rotations.

## Render and adopt

Validate the two Piraeus pins strictly and render them as strings; missing,
extra, non-string, zero or non-decimal versions abort before apply.

```bash
jq -e 'keys == ["linstor-controller-internal-tls", "linstor-satellite-internal-tls"] and all(.[]; type == "string" and test("^[1-9][0-9]*$"))' omni/secrets/tls-versions.json >/dev/null
export CONTROLLER_TLS_VERSION=$(jq -er '.["linstor-controller-internal-tls"]' omni/secrets/tls-versions.json)
export SATELLITE_TLS_VERSION=$(jq -er '.["linstor-satellite-internal-tls"]' omni/secrets/tls-versions.json)
yq '(. | select(.metadata.name == "linstor-controller-internal-tls") | .spec.dataFrom[0].extract.version) = strenv(CONTROLLER_TLS_VERSION) |
  (. | select(.metadata.name == "linstor-satellite-internal-tls") | .spec.dataFrom[0].extract.version) = strenv(SATELLITE_TLS_VERSION)' \
  omni/secrets/bootstrap-external-secrets.yaml > "$work/bootstrap-external-secrets.yaml"
k apply --server-side --dry-run=server -f "$work/bootstrap-external-secrets.yaml"
# Review the rendered objects, dry run, ownership and pins before applying.
k apply --server-side -f "$work/bootstrap-external-secrets.yaml"
for pair in piraeus-datastore:linstor-controller-internal-tls piraeus-datastore:linstor-satellite-internal-tls; do
  ns=${pair%:*}; name=${pair##*:}
  k -n "$ns" wait --for=condition=Ready "externalsecret/$name" --timeout=120s
done
```

For each existing Piraeus Secret, compare UID, type and data privately against
the before snapshot; all must be unchanged:

```bash
for name in linstor-controller-internal-tls linstor-satellite-internal-tls; do
  if [[ -f "$work/$name.before.json" ]]; then
    k -n piraeus-datastore get secret "$name" -o json > "$work/$name.after.json"
    jq -S '{uid: .metadata.uid, type, data}' "$work/$name.before.json" > "$work/$name.before.compare"
    jq -S '{uid: .metadata.uid, type, data}' "$work/$name.after.json" > "$work/$name.after.compare"
    cmp -s "$work/$name.before.compare" "$work/$name.after.compare"
  fi
done
```

On mismatch, stop: re-pin the prior known version or stop the new
ExternalSecret and restore the byte-identical saved payload without deleting the
target; never allow two writers. For an existing Piraeus deployment, verify
storage health and `k -n piraeus-datastore exec deploy/linstor-controller --
linstor node list` shows existing satellites Online `(SSL)` before proceeding.
For a new cluster, deploy Piraeus after the TLS Secrets exist and then run its
storage checks. Verify the negative Google authorization with a disposable
ExternalSecret in `openbao` targeting `kosmos-a-linstor-controller-internal-tls`
at its approved numeric pin: expect `PermissionDenied` and no target Secret,
then remove that disposable ExternalSecret. Do not broaden IAM.

## OpenBao CAS serving certificates

The Google foundation owns the `us-central1` pool and CA `kosmos-a-openbao`
in `project-1ddac4e9-eb29-4bf1-b5b`. Its WIF provider permits only the
designated Kubernetes subjects, including
`system:serviceaccount:cert-manager:google-cas-issuer`; that principal has
certificate requester access only on this pool. Verify the foundation, CAS
API, CA state, IAM and current cluster issuer/JWKS before proceeding. A
disposable issuance probe has already succeeded; it is not a serving
certificate. Protect the CAS CA and its keys and never delete or recreate it
to work around issuance failures.

Review existing releases and CRDs before installation. These commands use Helm
4, OCI chart archives pinned by SHA-256, and the checked-in subprocess
post-renderer plugin in an isolated Helm data directory.
Never install or upgrade the issuer without the post-renderer, including on
later upgrades: it supplies the projected WIF token and credential config.
The script deliberately fails closed if the chart pod shape changes.

```bash
helm pull oci://quay.io/jetstack/charts/cert-manager --version v1.21.3 --destination "$work"
helm pull oci://quay.io/jetstack/charts/cert-manager-google-cas-issuer --version v0.15.0 --destination "$work"
echo "9ec67938b2981d8b333af61b3fcf53e26b4f6f5deb7ccda3de4ea116bb373a17  $work/cert-manager-v1.21.3.tgz" | shasum -a 256 -c
echo "3d574d48643b493eb4240f9cbd04b9c2b285b1600c83e9dbc84ddc1474d32ce2  $work/cert-manager-google-cas-issuer-v0.15.0.tgz" | shasum -a 256 -c
export HELM_DATA_HOME="$work/helm-data" HELM_PLUGINS="$work/helm-data/plugins"
helm plugin install "$(pwd)/omni/secrets/google-cas-issuer-post-render"
helm template cert-manager "$work/cert-manager-v1.21.3.tgz" -n cert-manager \
  -f omni/secrets/cert-manager-values.yaml > "$work/cert-manager-rendered.yaml"
helm template google-cas-issuer "$work/cert-manager-google-cas-issuer-v0.15.0.tgz" -n cert-manager \
  -f omni/secrets/google-cas-issuer-values.yaml \
  --post-renderer google-cas-issuer-post-render > "$work/google-cas-issuer-rendered.yaml"
```

Review both renders, CRD retention, service account, token audience, projected
token mount and credential path. After approval install cert-manager first,
then its issuer. Generate the nonsecret external-account configuration with
no service-account impersonation; create the namespace only if absent.
The example uses the shared values for a cold rebuild. When upgrading an
existing release with workload DNS-01 enabled, include the
[workload overlay](../workload-endpoints/https/cert-manager-values.yaml) after
the shared values and check that its WIF ConfigMap and policies are installed.

```bash
k get namespace cert-manager >/dev/null 2>&1 || k create namespace cert-manager
gcloud iam workload-identity-pools create-cred-config "${WIF_AUDIENCE#//iam.googleapis.com/}" \
  --credential-source-file=/var/run/secrets/google/token \
  --output-file="$work/cas-credential-configuration.json" --project="$GCP_PROJECT"
k -n cert-manager create configmap google-cas-issuer-wif \
  --from-file=credential-configuration.json="$work/cas-credential-configuration.json" \
  --dry-run=client -o yaml > "$work/google-cas-issuer-wif.yaml"
k apply --server-side --dry-run=server -f "$work/google-cas-issuer-wif.yaml"
# Review ownership and dry run before applying.
k apply --server-side -f "$work/google-cas-issuer-wif.yaml"
helm --kube-context sebalabs-kosmos-a upgrade --install cert-manager \
  "$work/cert-manager-v1.21.3.tgz" -n cert-manager \
  -f omni/secrets/cert-manager-values.yaml --wait --timeout 120s
helm --kube-context sebalabs-kosmos-a upgrade --install google-cas-issuer \
  "$work/cert-manager-google-cas-issuer-v0.15.0.tgz" -n cert-manager \
  -f omni/secrets/google-cas-issuer-values.yaml \
  --post-renderer google-cas-issuer-post-render --wait --timeout 120s
```

Apply the reviewed `omni/secrets/openbao-cas.yaml` namespaced
`GoogleCASIssuer/openbao-cas` and `Certificate/openbao-cas` after the CRDs are established:

```bash
for crd in certificates.cert-manager.io googlecasissuers.cas-issuer.jetstack.io; do
  k wait --for=condition=Established "crd/$crd" --timeout=120s
done
k get namespace openbao >/dev/null 2>&1 || k create namespace openbao
k apply --server-side --dry-run=server -f omni/secrets/openbao-cas.yaml
# Review before applying.
k apply --server-side -f omni/secrets/openbao-cas.yaml
k -n openbao wait --for=condition=Ready googlecasissuer/openbao-cas --timeout=120s
k -n openbao wait --for=condition=Ready certificate/openbao-cas --timeout=120s
```

The Certificate writes only `openbao-cas-tls`; the legacy ESO-managed
`openbao-server-tls` Secret and Google version remain solely for rollback.
The CAS certificate has a 30-day duration and 10-day renewal window,
serverAuth, IP `127.0.0.1`, and the active and three internal pod DNS names.
Check issuer and certificate Ready, inspect events on failure, and verify the
leaf chain, expiry, key match and each SAN against the independently obtained
CAS root before deploying it. Do not trust a CA solely because it came from
the leaf Secret.

Monitor `k -n openbao get certificate openbao-cas -o yaml` for its Ready
condition, `status.renewalTime` and `status.notAfter`. The initial CAS leaf and
trust cutover were verified; an actual renewal has not yet been exercised.
Before expiry, verify the renewed leaf is served by each pod without restarting
and still chains to the pinned root. Investigate a failed renewal before the
current certificate expires.

### Overlap and cutover

The checked-in `omni/secrets/openbao-trust.yaml` holds the same CAS public
root in the `openbao` and `cluster-secrets` ConfigMaps. The workstation
`omni/secrets/openbao-ca.pem` is the same root. Verify it against the CAS API
before applying; never put a private CA key in a trust ConfigMap.

```bash
gcloud privateca roots describe kosmos-a-openbao --pool=kosmos-a-openbao \
  --location=us-central1 --project="$GCP_PROJECT" --format=json |
  jq -ej '.pemCaCertificates[0]' > "$work/cas-root.pem"
cmp -s omni/secrets/openbao-ca.pem "$work/cas-root.pem"
k apply --server-side -f omni/secrets/openbao-identities.yaml
for ns in openbao cluster-secrets; do
  yq -o=json -I=0 "select(.metadata.namespace == \"$ns\")" omni/secrets/openbao-trust.yaml |
    jq -j '.data["ca.crt"]' > "$work/$ns-trust.pem"
  cmp -s "$work/cas-root.pem" "$work/$ns-trust.pem"
done
k apply --server-side --dry-run=server -f omni/secrets/openbao-trust.yaml
# Review ownership, root fingerprint and dry run before applying.
k apply --server-side -f omni/secrets/openbao-trust.yaml
k -n openbao wait --for=condition=Ready certificate/openbao-cas --timeout=120s
k -n openbao get secret openbao-cas-tls -o json | jq -er '.data["tls.crt"]' | base64 -d > "$work/cas-leaf.pem"
k -n openbao get secret openbao-cas-tls -o json | jq -er '.data["tls.key"]' | base64 -d > "$work/cas-leaf.key"
openssl x509 -in "$work/cas-leaf.pem" -pubkey -noout > "$work/cas-leaf.pub"
openssl pkey -in "$work/cas-leaf.key" -pubout > "$work/cas-key.pub"
cmp -s "$work/cas-leaf.pub" "$work/cas-key.pub"
for host in openbao-active.openbao.svc openbao-{0,1,2}.openbao-internal.openbao.svc; do
  openssl x509 -in "$work/cas-leaf.pem" -noout -checkhost "$host" | grep -q 'does match'
done
openssl x509 -in "$work/cas-leaf.pem" -noout -checkip 127.0.0.1 | grep -q 'does match'
openssl verify -purpose sslserver -CAfile "$work/cas-root.pem" "$work/cas-leaf.pem"
```

OpenBao mounts the cert-manager Secret at `/openbao/tls`, while
`/openbao/trust/ca.crt` supplies `BAO_CACERT` and every Raft
`leader_ca_cert_file`. The `OnDelete` strategy means a Helm upgrade alone
does not replace pods. For an initialized cluster, replace one healthy
standby at a time and verify TLS, unseal and Raft membership before the next;
handle the leader only after the other voters are healthy. Never delete a PVC
or initialize again. For the currently uninitialized installation, verify
each replacement pod's CAS TLS and uninitialized seal status without requiring
readiness.

The old ESO ExternalSecret has been removed; the orphaned Secret, Google
version and SOPS/age-encrypted legacy CA key are retained for deliberate
rollback. To roll back, first restore an overlap trust bundle to every client
and server, then restore the prior Secret mount and roll one pod at a time.
Do not let cert-manager and ESO write the same Secret.

For a future local private CA, follow the same overlap sequence: securely
create and back up its key with SOPS/age and an independently available age
identity, introduce its public root to both bundles and workstation trust
first, then use a distinct cert-manager issuer and Secret, verify SANs and
chain, roll one server at a time, and remove old trust only after every client
and server has switched. Keep the prior issuer and CA until rollback is no
longer needed. Never store CA private keys in Git, Google Secret Manager, or
the trust ConfigMaps.


## Deploy OpenBao

This section uses the same private `$work`, context, project and audience set
above. Obtain explicit approval before each cluster change and before
initialization. Verify at least three distinct schedulable storage workers and
complete the [disposable PVC check](../piraeus/README.md#verify-storage) before
creating the StatefulSet. The backend has one physical failure domain. Check
worker DNS and HTTPS egress to `quay.io`, `ghcr.io`, `sts.googleapis.com`, and
`cloudkms.googleapis.com`, including image downloads. Confirm Kubernetes
version is at least 1.30 and inspect existing `openbao` Helm release and
resources; do not replace unrelated ownership. Confirm the KMS seal key and
its WIF binding exist, and `certificate/openbao-cas` is Ready with its
`openbao-cas-tls` Secret and trust bundles installed as described above.

The chart values are intentionally unusable until rendered. Validate the
nonsecret inputs and insert them with Mike Farah `yq`. The strictly validated
project ID is the only input interpolated into HCL; the audience is inserted as
a YAML string. Generate Google's external-account configuration without service
account impersonation:

```bash
[[ "$GCP_PROJECT" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]]
[[ "$WIF_AUDIENCE" =~ ^//iam\.googleapis\.com/projects/[0-9]+/locations/global/workloadIdentityPools/kosmos-a/providers/kubernetes$ ]]
export OPENBAO_SEAL_CONFIG
OPENBAO_SEAL_CONFIG=$(printf 'seal "gcpckms" {\n  credentials = "/openbao/wif/credential-configuration.json"\n  project = "%s"\n  region = "global"\n  key_ring = "kosmos-a-secrets"\n  crypto_key = "openbao-seal"\n}' "$GCP_PROJECT")
yq '(.server.volumes[] | select(.name == "google-token") | .projected.sources[0].serviceAccountToken.audience) = strenv(WIF_AUDIENCE) |
  .server.ha.raft.config |= sub("RENDER_REQUIRED"; strenv(OPENBAO_SEAL_CONFIG))' \
  omni/secrets/openbao-values.yaml > "$work/openbao-values.yaml"
gcloud iam workload-identity-pools create-cred-config "${WIF_AUDIENCE#//iam.googleapis.com/}" \
  --credential-source-file=/var/run/secrets/google/token \
  --output-file="$work/credential-configuration.json" --project="$GCP_PROJECT"
k -n openbao create configmap openbao-gcp-wif \
  --from-file=credential-configuration.json="$work/credential-configuration.json" \
  --dry-run=client -o yaml > "$work/openbao-gcp-wif.yaml"
curl --fail --silent --show-error --location \
  https://github.com/openbao/openbao-helm/releases/download/openbao-0.30.8/openbao-0.30.8.tgz \
  --output "$work/openbao-0.30.8.tgz"
echo "a1a202d6300de36b3be9d924d52ba7dd24c6a1c7cd5b660b9bbda975f725f02b  $work/openbao-0.30.8.tgz" | shasum -a 256 -c
helm template openbao "$work/openbao-0.30.8.tgz" -n openbao \
  -f "$work/openbao-values.yaml" > "$work/openbao-rendered.yaml"
k apply --server-side --dry-run=server -f "$work/openbao-gcp-wif.yaml"
k apply --server-side --dry-run=server -f omni/secrets/openbao-network.yaml
```

Review rendered HCL, Google project and audience, ConfigMap ownership, chart
resources and policy. Check the StatefulSet retains claims on deletion and
scale-down, has separate projected Google and standard Kubernetes API
tokens, mounts the TLS secret read-only, and has no unseal Secret. The chart
declares `BAO_K8S_POD_NAME` before `BAO_API_ADDR`; the values use that
equivalent pod-name variable because `HOSTNAME` is declared later and would not
be expanded in the API address. Review the network policy against actual ESO
pod labels and existing policies; Kubernetes policies are additive.

After approval apply the ConfigMap and policy, then install without `--wait`:
uninitialized OpenBao cannot become Ready.

```bash
k apply --server-side -f "$work/openbao-gcp-wif.yaml"
k apply --server-side -f omni/secrets/openbao-network.yaml
k -n openbao wait --for=condition=Ready certificate/openbao-cas --timeout=120s
k -n openbao get secret openbao-cas-tls >/dev/null
helm --kube-context sebalabs-kosmos-a upgrade --install openbao \
  "$work/openbao-0.30.8.tgz" -n openbao -f "$work/openbao-values.yaml"
```

Use the matching [OpenBao CLI v2.7.3](https://github.com/openbao/openbao/releases/tag/v2.7.3),
checking its downloaded archive against upstream release checksums. Forward
only to localhost, using a separate terminal with the same context:

```bash
k -n openbao port-forward --address 127.0.0.1 pod/openbao-0 18200:8200
```

In the operator shell set `BAO_ADDR=https://127.0.0.1:18200` and
`BAO_CACERT` to the absolute path of `omni/secrets/openbao-ca.pem`. Inspect
`bao status`: proceed only if pod 0 is uninitialized and reports `gcpckms`.
Plugin download, STS and KMS errors are fatal: fix connectivity or authorization,
never switch seal type, delete claims, or initialize a replacement cluster.
If already initialized, stop and use existing escrow or restore it; never
initialize again.

For this single-operator homelab, use one recovery share. OpenBao's built-in
output encryption supports PGP, not age, so capture initialization output only
in the private FileVault-protected workspace. Immediately encrypt it with the
existing SOPS/age recipients, copy the encrypted result to the protected
backup, and verify it with the independent age recovery identity before
removing the plaintext. This temporarily exposes the root token and recovery
share on the workstation. One share has no multi-person approval property.
Explicitly approve initialization; with tracing disabled, run exactly once:

```bash
bao operator init -format=json -recovery-shares=1 -recovery-threshold=1 \
  > "$work/openbao-init.json"
sops encrypt --filename-override openbao-init.sops.json \
  --input-type json --output-type json "$work/openbao-init.json" \
  > "$work/openbao-init.sops.json"
```

Copy the encrypted initialization output to the protected backup and verify
it can be decrypted with the independent recovery identity before removing
the plaintext. If initialization or encryption fails, stop and inspect the
cluster and private files; never repeat initialization blindly. Keep both
forms outside OpenBao, Google, Git and logs. Decrypt the root only into the
operator process when needed. Wait for three initialized, unsealed voters,
check each `bao status` and `bao operator raft list-peers`; thereafter forward
`svc/openbao-active` and restart the forward after leadership changes.
The initial root was revoked after scoped access and OTP-based root recovery
were proven.

## OpenBao configuration and routine operation

`tofu/openbao` manages the KV v2 `kv` mount (CAS required, ten versions),
Kubernetes and `recovery-userpass` auth mounts, the core Kubernetes roles
(`eso-openbao`, `openbao-publisher`, `openbao-tofu`, `openbao-tofu-apply`),
per-service credential reader roles under `kv/services/<service>/*` (starting
with `authentik-tofu`), their policies, and the root-recovery policy. The
identities live in `openbao-identities.yaml` and the namespaced ESO store lives
in `openbao-store.yaml`. ESO reads only `kubernetes/cluster-secrets/*`;
`openbao-publisher` can write `kubernetes/cluster-secrets/*` and `services/*`
and read their metadata, but cannot read secret values. `openbao-tofu` is
read-only for routine `plan` and `openbao-backup.sh` runs (plus KV config
updates) and cannot change policies, roles, or read secret values.
`openbao-tofu-apply` is the dedicated short-lived operator role for applying
reviewed `tofu/openbao` plans (policies, Kubernetes auth roles/config, and KV
config), without secret-value read access, `openbao-root-recovery` write access,
or root-token generation. Keep `break-glass` (`recovery-userpass`) strictly for
emergencies (such as an Omni/Kubernetes auth outage or disaster recovery), not
routine OpenBao changes. The manually created `recovery-userpass` user
`break-glass` is **not** managed by Tofu: retain its password in the password
manager and protect the account.

Use the verified v2.7.3 CLI and the CAS root above. In a separate terminal,
forward the active service; restart the forward after a leader change:

```bash
k -n openbao port-forward --address 127.0.0.1 svc/openbao-active 18200:8200
```

In a fresh private subshell, use an authorized Kubernetes operator identity.
The token is only in that subshell's environment; the JWT is piped, not
printed or put in arguments. Never use a token helper, shell tracing, or save
tokens in state, files or logs. Other processes with the same user may be able
to inspect environment variables; use a trusted workstation.

```bash
(
  set -euo pipefail
  set +x
  umask 077
  unset TF_ENCRYPTION TF_LOG VAULT_TOKEN BAO_TOKEN
  export BAO_ADDR=https://127.0.0.1:18200
  export BAO_CACERT="$PWD/omni/secrets/openbao-ca.pem"
  export VAULT_ADDR="$BAO_ADDR" VAULT_CACERT="$BAO_CACERT"
  export TF_VAR_state_kms_key=projects/project-1ddac4e9-eb29-4bf1-b5b/locations/global/keyRings/kosmos-a-tofu-state/cryptoKeys/openbao
  export VAULT_TOKEN
  VAULT_TOKEN=$(kubectl --context sebalabs-kosmos-a -n openbao-admin \
    create token openbao-tofu --audience=openbao --duration=10m |
    bao write -format=json auth/kubernetes/login role=openbao-tofu jwt=- |
    jq -er .auth.client_token)
  tofu -chdir=tofu/openbao plan
  # Review a saved encrypted .tfplan before any approved apply.
  BAO_TOKEN="$VAULT_TOKEN" bao token revoke -self
)
```

The roles issue service tokens with a 15-minute maximum lifetime. To apply a
reviewed `tofu/openbao` plan without using `break-glass`, use the same subshell
and login pipeline with `openbao-tofu-apply` instead of `openbao-tofu`, apply
the saved encrypted `.tfplan`, revoke the token with
`BAO_TOKEN="$VAULT_TOKEN" bao token revoke -self`, and verify a clean
`openbao-tofu` plan afterward. For publishing,
use the same subshell and login pipeline, replacing both `openbao-tofu` names
with `openbao-publisher` and exporting the result as `BAO_TOKEN` rather than
`VAULT_TOKEN`. Place the JSON payload in a private file, not an argument value.
For a new name run `bao kv put -mount=kv -cas=0
kubernetes/cluster-secrets/NAME @/private/path/payload.json` (or
`services/<service>/<consumer>` for managed-service credentials below). For an
update, first read the current version with `bao kv metadata get -mount=kv
<path>`, then use that version for `-cas`. On a CAS conflict stop and inspect
metadata; never blindly overwrite. Revoke the publisher token with
`bao token revoke -self` before leaving the subshell.
Only trusted operators should be able to request these admin KSA tokens; ESO
may request only its own reader token. To check Kubernetes authorization use
an explicit SubjectAccessReview: this access proxy ignores `kubectl --as`.

### Managed-service credentials (`kv/services/<service>/*`)

OpenBao is the default credential store for managed-service automation (such as
OpenTofu providers and administrative scripts) instead of off-repo SOPS token
files. Every managed service follows the same least-privilege pattern:

- **KV v2 path:** `kv/services/<service>/<consumer>` on the CAS-enforced `kv`
  mount (for example, `kv/services/authentik/tofu` with a `token` field).
- **Per-service reader KSA:** A dedicated ServiceAccount in `openbao-admin`
  with `automountServiceAccountToken: false`, declared in
  `omni/secrets/openbao-identities.yaml` (named `<service>-tofu` for OpenTofu
  roots).
- **Per-service Kubernetes auth role and ACL policy:** Registered in
  `local.service_readers` in `tofu/openbao/policies.tf`. Each entry creates a
  Kubernetes auth role (`audience = "openbao"`, `token_no_default_policy = true`,
  `token_ttl = 900`, `token_explicit_max_ttl = 900`), a read-only ACL policy
  scoped strictly to `kv/data/services/<kv_path>` plus `self_service_policy`,
  and read-only refresh paths in `openbao-tofu`. Workload ESO consumers (such as
  `eso-openbao-authentik` syncing `kv/services/authentik/tofu` into namespace
  `authentik` via `omni/secrets/authentik-openbao-store.yaml`) register in the
  same `local.service_readers` map bound to their namespace-scoped ServiceAccount.
- **Write-only publishing and rotation:** `openbao-publisher` can `create` and
  `update` `kv/data/services/*` and `read` `kv/metadata/services/*`, without
  read access to secret values, so routine bootstrap and rotation never require
  an OpenBao root token.

To onboard a new managed service:

1. Add its `<service>-tofu` ServiceAccount (`automountServiceAccountToken: false`)
   in namespace `openbao-admin` to `omni/secrets/openbao-identities.yaml` and
   apply it with `k apply --server-side -f omni/secrets/openbao-identities.yaml`.
2. Add an entry for `<service>-tofu` (and any namespace-scoped ESO reader) to
   `local.service_readers` in `tofu/openbao/policies.tf`.
3. Generate and review an encrypted `tofu/openbao` plan using `openbao-tofu`,
   apply the saved `.tfplan` using `openbao-tofu-apply` (revoking the token
   immediately on exit), and confirm a clean `tofu -chdir=tofu/openbao plan`
   with `openbao-tofu`. Never use `break-glass` for routine service onboarding.
4. Take a fresh [encrypted OpenBao backup](#encrypted-openbao-backups).

To publish or rotate a managed-service credential without a root token (with
the active-service port-forward running on `127.0.0.1:18200`):

```bash
(
  set -euo pipefail
  set +x
  umask 077
  unset BAO_TOKEN VAULT_TOKEN HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
  export BAO_ADDR=https://127.0.0.1:18200
  export BAO_CACERT="$PWD/omni/secrets/openbao-ca.pem"
  work=$(mktemp -d)
  bao_token_acquired=0
  cleanup() {
    local rc=$?
    trap - EXIT
    if [[ $bao_token_acquired == 1 ]]; then
      bao token revoke -self >/dev/null || rc=1
    fi
    rm -rf "$work"
    exit "$rc"
  }
  trap cleanup EXIT

  export BAO_TOKEN
  BAO_TOKEN=$(kubectl --context sebalabs-kosmos-a -n openbao-admin \
    create token openbao-publisher --audience=openbao --duration=10m |
    bao write -format=json auth/kubernetes/login role=openbao-publisher jwt=- |
    jq -er '.auth.client_token | select(type == "string" and length > 0)')
  bao_token_acquired=1

  # Write the JSON payload privately (for example {"token":"..."} in "$work/payload.json").
  # Initial publish (secret does not exist yet):
  bao kv put -mount=kv -cas=0 services/<service>/<consumer> @"$work/payload.json"

  # Routine rotation (read current_version first, never blindly overwrite):
  current_version=$(bao kv metadata get -mount=kv -format=json services/<service>/<consumer> |
    jq -er '.data.current_version')
  bao kv put -mount=kv -cas="$current_version" services/<service>/<consumer> @"$work/payload.json"
)
```

Verify the consumer with the replacement credential before revoking the prior
credential in the target service, then run `bash omni/secrets/openbao-backup.sh`
so the encrypted Raft snapshot includes the rotated version.

The GCS backend (`gs://kosmos-a-tofu-state-194267936710/openbao`) and any
`.tfplan` are encrypted client-side with the specified Google KMS state key,
and still require private handling. Keep saved `.tfplan` files out of Git, use
only `.tfplan` for saved plans, and maintain protected off-workstation state
copies (`omni/secrets/openbao-backup.sh`) with independently recoverable access
to the original KMS key and its versions. Never disable or destroy those
versions while state, plans or copies depend on them. State encryption does not
make secret-bearing Tofu variables or secret-value resources acceptable.

## Break-glass root recovery

The single recovery share has threshold one and is SOPS/age-encrypted in the
protected iCloud backup; ensure
the independent age identity and the password-manager credential are
available. This is single-operator recovery, not a quorum, and iCloud is not
an offline copy. A successful authenticated OTP recovery drill generated and
revoked a root token. The userpass recovery identity does not depend on
Kubernetes TokenReview, but the active server, TLS and original Google seal
key must be available. Never initialize a replacement to bypass a seal outage.

From the repository root, first start the active-service port-forward in a
separate terminal and leave it running:

```bash
kubectl --context sebalabs-kosmos-a -n openbao port-forward \
  --address 127.0.0.1 svc/openbao-active 18200:8200
```

In an interactive terminal, disable shell tracing. Configure the independent
age identity for SOPS (for example, set `SOPS_AGE_KEY_FILE` to its protected
identity file), then run the utility with the nonsecret path to the encrypted
initialization backup:

```bash
set +x
export SOPS_AGE_KEY_FILE=/private/path/to/age-identity.txt
python3 omni/secrets/openbao-recover.py /path/to/encrypted/init.sops.json
```

Enter the `break-glass` userpass password from the password manager at the
hidden prompt. The utility decrypts the backup through SOPS into memory and
uses its first recovery share; it does not use the initial root token. It
requires an interactive terminal, Python 3, SOPS, the age identity, and the
public CA at `omni/secrets/openbao-ca.pem`. It verifies TLS to the local
forward, rejects redirects and proxies, checks the recovery token's exact
policy and 15-minute maximum lifetime, and refuses an existing generation
attempt rather than canceling it. It uses the authenticated OpenBao 2.7
[`sys/generate-root-token` API](https://openbao.org/docs/api/system/generate-root-token/)
and verifies the generated token has the root policy.

After verification, the utility launches a dedicated Bash shell with the
temporary root in `BAO_TOKEN`, `BAO_ADDR` and `BAO_CACERT` configured, and
history disabled. Run only approved privileged commands in this trusted
terminal; do not print the token, enable tracing, save it, or pass it as an
argument. Child processes inherit the root token, so launch only trusted
programs. Type `exit` when finished. The utility revokes the generated root,
requires HTTP 403 on a subsequent lookup, and revokes the recovery login,
including on ordinary errors and interrupts. A successful run reports both
cleanup steps; any other outcome is not proof of revocation.

Network failure or forced termination can leave an active attempt, a
short-lived recovery login, or an orphaned root token, including when a
generation response is lost before the utility can decode it. If generation,
revocation or verification is uncertain, retain all protected recovery
credentials and investigate token and attempt state with an authorized
operator before retrying. Do not blindly cancel an attempt that may belong to
someone else. An orphaned root may require another authorized root to identify
and revoke it. Do not restart or reinitialize the cluster to resolve this.
Never place credentials in Tofu, shell history or logs. The initial root was
self-revoked and its subsequent lookup returned HTTP 403; a fresh scoped Tofu
plan after revocation showed no changes.

## Encrypted OpenBao backups

The initial post-root-revocation snapshot was restored into an isolated
one-node OpenBao release. It auto-unsealed with the original Google seal key;
a fresh Kubernetes reader retrieved the expected test value, and userpass
recovery with the original share generated and revoked a temporary root.
The disposable release, claim and test record were removed afterward. Take a
new backup after every configuration or secret change, and at least daily once
production credentials are present. Repeat the isolated restore proof
periodically and after significant backup or recovery changes.

On the trusted FileVault-protected operator Mac, from the repository root in
`devenv shell`, install the upstream checksum-verified OpenBao **2.7.3** CLI in
`PATH`. Authenticate `gcloud` to project `project-1ddac4e9-eb29-4bf1-b5b`
with permission to create and read objects in the private versioned bucket.
Ensure SOPS can decrypt using a repo age recipient, the iCloud folder below
exists, and both Tofu roots have their current encrypted local state and
lockfiles. The Google Cloud root is now `tofu/gcp`. When recovering a state
backup from before the rename, restore the encrypted state into that root
using the original `google-secrets` KMS key.
The archive includes the workload Gateway, cert-manager, ExternalDNS,
and health-check manifests, the Cilium values with the monitoring overlay,
the [Prometheus bootstrap configuration](../monitoring/README.md), and the
[logging stack configuration](../logging/README.md) from the worktree.
The logging files include the Grafana datasource and dashboards, Prometheus
scrapes and alerts, and Local Path SSD provisioning. `omni/cluster.yaml` is
archived directly; recover the pinned Cilium render using
`omni/bootstrap-secrets.json`. The
archive's Git commit identifies the base revision. Recover `omni/patches/`
from that revision and use the archived files for worktree changes present at
backup time. Recover the pilot ACME account Secrets separately using the
[account key procedure](../workload-endpoints/README.md#provision-and-recover-acme-account-keys).
Do not run Tofu applies or change secrets concurrently with a backup:
the snapshot and configuration/state files are captured sequentially.

In a separate terminal start the production active-service forward, restarting
it after a leader change:

```bash
kubectl --context sebalabs-kosmos-a -n openbao port-forward \
  --address 127.0.0.1 svc/openbao-active 18200:8200
```

Then run manually, with tracing disabled:

```bash
set +x
bash omni/secrets/openbao-backup.sh
```

The script obtains and revokes a scoped short-lived Tofu token, saves the Raft
snapshot privately, encrypts it and the matching configuration/archive with
the repo's SOPS/age recipients, and checks each by decrypting and comparing
bytes. It copies the ciphertext pair to
`$HOME/Library/Mobile Documents/com~apple~CloudDocs/Backups/OpenBao-Snapshots`
and `gs://kosmos-a-openbao-backups-194267936710`, then compares the local
copies and reads each Google object back for comparison. A local iCloud folder
comparison does **not** prove iCloud upload or sync. Confirm sync separately.
No existing backup is overwritten; on failure inspect both locations for
partial pairs before retrying. A failed token revocation requires investigation;
forced termination or a lost login response may also leave a short-lived token.

The iCloud folder uses the same account as the encrypted recovery share: this
is an accepted temporary separation exception, not independent custody.
Replace it with an independent protected location. Keep a separately recoverable
age identity away from the backups and recovery credentials, and retain the
original Google seal and state keys and their versions with independently
recoverable access. Bucket versioning is not an offline backup or a retention
policy; establish and review retention and deletion controls separately. Never
delete existing copies to fix a backup failure. Snapshots do not replace the
original seal key; byte comparisons do not replace an isolated restore proof.

When finished, remove the private workspace securely according to the local
encrypted-storage policy. Keep separately protected recovery copies; do not
leave payloads in the repository or terminal logs.
