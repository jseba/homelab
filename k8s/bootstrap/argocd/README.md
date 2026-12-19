# Argo CD repository credentials (LAB-57)

Argo CD authenticates to `github.com/jseba/homelab` using a read-only GitHub App delivered through Google Cloud Secret Manager and External Secrets Operator (ESO):

* **Encrypted source of truth:** `tofu/gcp/argocd-repo-github-app.sops.json` (SOPS + age via `.sops.yaml`).
* **Declarative GCP sync (zero plaintext in state):** `just tofu-gcp apply` decrypts the SOPS file in memory into an OpenTofu `ephemeral` variable, publishes a write-only `google_secret_manager_secret_version` (`secret_data_wo`) keyed by the SOPS file's SHA-256, retains prior versions (`deletion_policy = "ABANDON"`), and updates the `active` version alias.
* **Declarative Kubernetes sync:** `omni/argocd/secrets/` is a pure Kustomization tracking `version: active` — no render scripts, no version placeholders, and no Kubernetes edits on secret rotation.

| Resource | Name or permission |
| --- | --- |
| Encrypted payload | `tofu/gcp/argocd-repo-github-app.sops.json` (SOPS/age) |
| Secret Manager container | `kosmos-a-argocd-repo-github-app` (alias `active`) |
| ESO identity | `argocd/eso-gcpsm`, with `roles/secretmanager.secretAccessor` on that single secret |
| Operator publisher | `var.omni_operator_member`, with version add and read on that single secret |
| Kubernetes destination | `argocd/repo-homelab`, labeled `argocd.argoproj.io/secret-type: repository` |
| GitHub scope | Custom GitHub App installed only on `jseba/homelab` (`Contents: Read-only`, `Metadata: Read-only`, webhook disabled) |

## 1. GitHub branch protection and GitHub App

1. In `jseba/homelab` **Settings → Branches** (or **Rules → Rulesets**), verify or enable protection on `main`: require pull requests for changes, restrict bypass and direct pushes, and block force pushes and branch deletion.
2. Under **GitHub → Settings → Developer settings → GitHub Apps → New GitHub App**:
   - Name: e.g. `sebalabs-kosmos-a-argocd`
   - Homepage URL: `https://github.com/jseba/homelab`
   - Webhook: **uncheck Active**
   - Repository permissions: **Contents: Read-only**, **Metadata: Read-only** (all other permissions **No access**)
   - Installation target: **Only on this account**
3. Record the numeric **App ID** and generate/download a **Private key** (`.pem`) to a private local directory (`umask 077`).
4. Click **Install App** → **Only select repositories** → `jseba/homelab`. Copy the numeric **Installation ID** from `https://github.com/settings/installations/<INSTALLATION_ID>`.

## 2. Encrypt the payload into the repo

From the repository root in `devenv shell`:

```bash
just argocd-encrypt-repo-secret <GITHUB_APP_ID> <GITHUB_APP_INSTALLATION_ID> /private/path/to/github-app.pem
```

This validates the key, builds the JSON payload in a private temp directory, encrypts it to `tofu/gcp/argocd-repo-github-app.sops.json` using `.sops.yaml`, and verifies round-trip decryption. Remove the downloaded plaintext `.pem` afterward.

## 3. Apply Google Cloud foundation and secret version

With your usual `tofu/gcp` environment inputs (`TF_VAR_state_kms_key`, etc.) in `devenv shell`:

```bash
just tofu-gcp init -lockfile=readonly
just tofu-gcp plan
# Review the plan: WIF subject allowlist, secret container, IAM bindings,
# write-only secret version, and "active" alias update.
just tofu-gcp apply
```

Verify IAM and the `active` alias:

```bash
gcloud secrets get-iam-policy kosmos-a-argocd-repo-github-app \
  --project=project-1ddac4e9-eb29-4bf1-b5b
gcloud secrets describe kosmos-a-argocd-repo-github-app \
  --project=project-1ddac4e9-eb29-4bf1-b5b --format='value(versionAliases)'
```

## 4. Apply declarative ESO manifests and verify

```bash
k() { kubectl --context sebalabs-kosmos-a "$@"; }

k apply --server-side -f omni/argocd/secrets/namespace.yaml
k apply --server-side --dry-run=server -k omni/argocd/secrets
k apply --server-side -k omni/argocd/secrets

k -n argocd wait --for=condition=Ready secretstore/eso-gcpsm --timeout=120s
k -n argocd wait --for=condition=Ready externalsecret/argocd-repo-homelab --timeout=120s

# Verify ESO TokenRequest scope (expect true for eso-gcpsm, false for default):
for account in eso-gcpsm default; do
  jq -n --arg account "$account" '{
    apiVersion: "authorization.k8s.io/v1",
    kind: "SubjectAccessReview",
    spec: {
      user: "system:serviceaccount:external-secrets:external-secrets",
      groups: ["system:serviceaccounts", "system:serviceaccounts:external-secrets", "system:authenticated"],
      resourceAttributes: {
        namespace: "argocd", verb: "create", resource: "serviceaccounts",
        subresource: "token", name: $account
      }
    }
  }' | k create -f - -o json | jq '{account: .spec.resourceAttributes.name, allowed: .status.allowed}'
done

# Verify Secret label and expected keys without printing values:
k -n argocd get secret repo-homelab \
  -o jsonpath='{.metadata.labels.argocd\.argoproj\.io/secret-type}{"\n"}'
k -n argocd get secret repo-homelab -o json | \
  jq -e '(.data | keys | sort) == ["githubAppID", "githubAppInstallationID", "githubAppPrivateKey", "type", "url"]' >/dev/null
```

## 5. Verify negative authorization

Confirm `argocd/eso-gcpsm` cannot read an unrelated Secret Manager container:

```bash
cat <<'EOF' | k apply -f -
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: neg-auth-probe
  namespace: argocd
spec:
  refreshInterval: 1m
  secretStoreRef:
    kind: SecretStore
    name: eso-gcpsm
  target:
    name: neg-auth-probe
  data:
    - secretKey: probe
      remoteRef:
        key: kosmos-a-linstor-controller-internal-tls
        version: "1"
EOF

# Expect SecretSyncedError / PermissionDenied and no target Secret:
sleep 10
k -n argocd describe externalsecret neg-auth-probe | tail -n 20
! k -n argocd get secret neg-auth-probe >/dev/null 2>&1
k -n argocd delete externalsecret neg-auth-probe
```

## Rotating the GitHub App key

1. Generate a new private key on the GitHub App settings page (keep the old key active until verification passes).
2. Re-encrypt and apply:

   ```bash
   just argocd-encrypt-repo-secret <GITHUB_APP_ID> <GITHUB_APP_INSTALLATION_ID> /private/path/to/new-key.pem
   just tofu-gcp apply
   ```

3. Trigger an immediate ESO refresh (or wait up to `1h`) — no Kubernetes manifest changes required:

   ```bash
   kubectl --context sebalabs-kosmos-a -n argocd annotate externalsecret argocd-repo-homelab \
     force-sync="$(date +%s)" --overwrite
   ```

4. Confirm Argo CD refreshes cleanly, then delete the old private key in GitHub. To roll back immediately to a previous version (e.g. `1`):

   ```bash
   gcloud secrets update kosmos-a-argocd-repo-github-app \
     --project=project-1ddac4e9-eb29-4bf1-b5b \
     --update-version-aliases=active=1
   ```

## Rebuilding from scratch

Because `tofu/gcp/argocd-repo-github-app.sops.json` and `omni/argocd/secrets/` are both declarative and version-controlled, standing up repository access on a fresh cluster is two idempotent commands (once ESO is installed):

```bash
just tofu-gcp apply
kubectl --context sebalabs-kosmos-a apply --server-side -k omni/argocd/secrets
```
