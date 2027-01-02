"""Validate Project Zot OCI registry (ADR 0004 / LAB-156 / LAB-157) cloud, OIDC, OpenBao, SeaweedFS, and Layer-0 edge foundations."""
import json
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOFU_AWS_ADMIN = ROOT / "tofu/aws-admin"
TOFU_OPENBAO = ROOT / "tofu/openbao"
TOFU_AUTHENTIK = ROOT / "tofu/authentik"
WORKLOAD_ENDPOINTS = ROOT / "k8s/bootstrap/workload-endpoints"


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return [d for d in json.loads(res.stdout) if isinstance(d, dict)]


class ZotFoundationsTests(unittest.TestCase):
    def test_tofu_roots_format_cleanly(self):
        for root_dir in (TOFU_AWS_ADMIN, TOFU_OPENBAO, TOFU_AUTHENTIK):
            res = subprocess.run(
                ["tofu", f"-chdir={root_dir}", "fmt", "-check", "-recursive"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, f"unformatted HCL in {root_dir}:\n{res.stdout}\n{res.stderr}")

    def test_aws_oci_cosign_kms_key_and_isolated_irsa_publisher(self):
        oidc_tf = (TOFU_AWS_ADMIN / "oidc.tf").read_text(encoding="utf-8")
        self.assertRegex(
            oidc_tf,
            r'oci_publisher\s*=\s*"system:serviceaccount:woodpecker-registry-publish:oci-publisher"',
        )

        kms_tf = (TOFU_AWS_ADMIN / "kms.tf").read_text(encoding="utf-8")
        self.assertIn('resource "aws_kms_key" "oci_cosign"', kms_tf)
        self.assertIn('name          = "alias/sebalabs-k8s-oci-cosign"', kms_tf)
        self.assertIn('resource "aws_iam_role" "k8s_oci_publisher"', kms_tf)
        self.assertIn('name               = "sebalabs-k8s-oci-publisher"', kms_tf)
        self.assertIn("local.k8s_subjects.oci_publisher", kms_tf)

        oci_section = kms_tf.split('resource "aws_kms_key" "oci_cosign"', 1)[1]
        self.assertIn('key_usage                = "SIGN_VERIFY"', oci_section)
        self.assertIn('customer_master_key_spec = "ECC_NIST_P256"', oci_section)
        self.assertIn("prevent_destroy = true", oci_section)
        self.assertIn("resources = [aws_kms_key.oci_cosign.arn]", oci_section)

        # Negative-auth: oci_publisher must never touch gitops_cosign, ECR, S3, or Secrets Manager.
        for forbidden in (
            "aws_kms_key.gitops_cosign",
            "ecr:",
            "s3:",
            "secretsmanager:",
            "openbao_seal",
        ):
            self.assertNotIn(forbidden, oci_section, f"unexpected privilege in oci_cosign/k8s_oci_publisher: {forbidden}")

        # Tier-0 Atlantis IAM boundary must protect sebelabs-k8s-oci-publisher from mutation.
        atlantis_tf = (TOFU_AWS_ADMIN / "atlantis.tf").read_text(encoding="utf-8")
        protected_roles = re.search(r"tier0_protected_iam_role_arns\s*=\s*\[(.*?)\]", atlantis_tf, re.S)
        self.assertIsNotNone(protected_roles)
        self.assertIn("aws_iam_role.k8s_oci_publisher.arn", protected_roles.group(1))

        outputs_tf = (TOFU_AWS_ADMIN / "outputs.tf").read_text(encoding="utf-8")
        for expected_output in (
            'output "oci_cosign_kms_key_id"',
            'output "oci_cosign_kms_key_arn"',
            'output "oci_cosign_kms_alias"',
            "k8s_oci_publisher",
        ):
            self.assertIn(expected_output, outputs_tf)

    def test_openbao_policy_isolates_zot_reader_to_zot_kv_and_oidc_secret(self):
        policies_tf = (TOFU_OPENBAO / "policies.tf").read_text(encoding="utf-8")
        self.assertRegex(
            policies_tf,
            r'eso-openbao-zot\s*=\s*\{[^}]*namespace\s*=\s*"zot"[^}]*service_account\s*=\s*"eso-openbao"[^}]*mount\s*=\s*"kv"[^}]*kv_path\s*=\s*"services/zot/\*"',
        )
        zot_override = re.search(r"eso-openbao-zot\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(zot_override)
        body = zot_override.group(1)
        self.assertIn('local.service_reader_policies["eso-openbao-zot"]', body)
        self.assertIn('path "oidc/data/zot"', body)
        for forbidden in ("forgejo", "woodpecker", "seaweedfs", "atlantis", "ci/"):
            self.assertNotIn(forbidden, body)

        # SeaweedFS ESO reads the single OpenTofu-managed Zot S3 secret without touching Zot pull/OIDC.
        seaweedfs_override = re.search(r"eso-openbao-seaweedfs\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(seaweedfs_override)
        sf_body = seaweedfs_override.group(1)
        self.assertIn('local.service_reader_policies["eso-openbao-seaweedfs"]', sf_body)
        self.assertIn('path "kv/data/services/zot/s3"', sf_body)
        for forbidden in ("services/zot/pull", "services/zot/*", "oidc/"):
            self.assertNotIn(forbidden, sf_body)

        # OpenTofu plan roles must never gain read access to kv/data/*; apply roles stay write-only on services/zot/*.
        plan_policy = re.search(r"openbao_tofu_plan_base_policy\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(plan_policy)
        self.assertNotIn("kv/data/", plan_policy.group(1))
        self.assertIn('path "kv/metadata/services/zot/*" { capabilities = ["read"] }', plan_policy.group(1))

        apply_policy = re.search(r"openbao_tofu_apply_policy\s*=\s*<<-EOT(.*?)EOT", policies_tf, re.S)
        self.assertIsNotNone(apply_policy)
        self.assertIn('path "kv/data/services/zot/*" { capabilities = ["create", "update"] }', apply_policy.group(1))
        self.assertIn(
            'path "kv/metadata/services/zot/*" { capabilities = ["create", "read", "update"] }',
            apply_policy.group(1),
        )
        self.assertNotRegex(apply_policy.group(1), r'kv/data/services/zot/\*[^}]*"(read|delete)"')

    def test_openbao_zot_secrets_are_ephemeral_and_write_only(self):
        zot_secrets_tf = (TOFU_OPENBAO / "zot_secrets.tf").read_text(encoding="utf-8")
        for expected in (
            'ephemeral "random_bytes" "zot_s3_access_key"',
            'ephemeral "random_bytes" "zot_s3_secret_key"',
            'ephemeral "random_password" "zot_pull_token"',
            'resource "vault_kv_secret_v2" "zot_s3"',
            'resource "vault_kv_secret_v2" "zot_pull"',
            'name                = "services/zot/s3"',
            'name                = "services/zot/pull"',
            "disable_read        = true",
            "delete_all_versions = false",
            "cas = tostring(local.zot_s3_secret_version - 1)",
            "cas = tostring(local.zot_pull_secret_version - 1)",
            "data_json_wo_version =",
            "data_json_wo = jsonencode(",
            "prevent_destroy = true",
            'username = "zot-pull"',
            "bcrypt(ephemeral.random_password.zot_pull_token.result, 12)",
        ):
            self.assertIn(expected, zot_secrets_tf)

        # Must never persist plaintext secret payloads in state via data_json or non-ephemeral random resources,
        # and must pass CAS via `options` (top-level `cas` is ignored by KV v2 per terraform-provider-vault#1727).
        self.assertNotRegex(zot_secrets_tf, r"\bdata_json\s*=")
        self.assertNotRegex(zot_secrets_tf, r'resource\s+"random_')
        self.assertNotRegex(zot_secrets_tf, r"(?m)^  cas\s*=")

    def test_authentik_zot_provider_publishes_secret_to_openbao_without_rbac_mutation(self):
        zot_tf = (TOFU_AUTHENTIK / "zot.tf").read_text(encoding="utf-8")
        for expected in (
            'client_id                  = "kosmos-zot"',
            'client_type                = "confidential"',
            'url               = "https://registry.apps.jseba.dev/zot/auth/callback/openid"',
            'toset(["openid", "profile", "email"])',
            'slug               = "zot"',
            'meta_launch_url    = "https://registry.apps.jseba.dev/"',
            'mount               = "oidc"',
            'name                = "zot"',
            "fetch_certificate = false",
            "fetch_key         = false",
        ):
            self.assertIn(expected, zot_tf)

    def test_layer0_route53_acme_policies_tls_and_private_gateway_admit_zot(self):
        policy_docs = [
            d
            for d in yq_docs(WORKLOAD_ENDPOINTS / "https/route53-policy.yaml")
            if d.get("kind") == "ValidatingAdmissionPolicy"
        ]
        self.assertEqual(len(policy_docs), 2)
        for pol in policy_docs:
            vars_by_name = {v["name"]: v["expression"] for v in pol["spec"]["variables"]}
            approved = vars_by_name["approvedHostname"]
            for entry in (
                "'workload-gateway/zot-lets-encrypt-staging': 'registry.apps.jseba.dev'",
                "'workload-gateway/zot-lets-encrypt': 'registry.apps.jseba.dev'",
            ):
                self.assertIn(entry, approved)

        tls_docs = yq_docs(WORKLOAD_ENDPOINTS / "tls-certs.yaml")
        issuers = {d["metadata"]["name"]: d for d in tls_docs if d.get("kind") == "Issuer"}
        certs = {d["metadata"]["name"]: d for d in tls_docs if d.get("kind") == "Certificate"}
        for issuer_name, expected_server, expected_account in (
            (
                "zot-lets-encrypt-staging",
                "https://acme-staging-v02.api.letsencrypt.org/directory",
                "pilot-lets-encrypt-staging-account",
            ),
            (
                "zot-lets-encrypt",
                "https://acme-v02.api.letsencrypt.org/directory",
                "pilot-lets-encrypt-account",
            ),
        ):
            self.assertIn(issuer_name, issuers)
            acme = issuers[issuer_name]["spec"]["acme"]
            self.assertEqual(acme["server"], expected_server)
            self.assertIs(acme["disableAccountKeyGeneration"], True)
            self.assertEqual(acme["privateKeySecretRef"]["name"], expected_account)
            solver = acme["solvers"][0]
            self.assertEqual(solver["selector"]["dnsNames"], ["registry.apps.jseba.dev"])
            self.assertEqual(solver["dns01"]["route53"]["region"], "us-west-2")
            self.assertEqual(solver["dns01"]["route53"]["hostedZoneID"], "Z007954423FUHXI9D1JD9")

        cert = certs["zot"]
        self.assertEqual(cert["spec"]["secretName"], "zot-tls")
        self.assertEqual(cert["spec"]["dnsNames"], ["registry.apps.jseba.dev"])
        self.assertEqual(cert["spec"]["issuerRef"], {"name": "zot-lets-encrypt", "kind": "Issuer"})
        self.assertEqual(cert["spec"]["privateKey"]["algorithm"], "RSA")
        self.assertEqual(cert["spec"]["privateKey"]["size"], 3072)
        self.assertEqual(cert["spec"]["privateKey"]["rotationPolicy"], "Always")

        gw = next(d for d in yq_docs(WORKLOAD_ENDPOINTS / "gateway.yaml") if d.get("kind") == "Gateway")
        zot_listener = next(item for item in gw["spec"]["listeners"] if item["name"] == "zot-https")
        self.assertEqual(zot_listener["protocol"], "HTTPS")
        self.assertEqual(zot_listener["port"], 443)
        self.assertEqual(zot_listener["hostname"], "registry.apps.jseba.dev")
        self.assertEqual(zot_listener["tls"]["mode"], "Terminate")
        self.assertEqual(zot_listener["tls"]["certificateRefs"], [{"kind": "Secret", "name": "zot-tls"}])
        self.assertEqual(
            zot_listener["allowedRoutes"]["namespaces"]["selector"]["matchLabels"],
            {"kubernetes.io/metadata.name": "zot"},
        )

    def test_argocd_core_services_appproject_admits_zot_and_preserves_layer0_denies(self):
        proj = yq_docs(ROOT / "k8s/bootstrap/argocd/projects/core-services.yaml")[0]
        dests = proj["spec"]["destinations"]
        allowed = {d["namespace"] for d in dests if not d["namespace"].startswith("!")}
        denied = {d["namespace"][1:] for d in dests if d["namespace"].startswith("!")}
        self.assertIn("zot", allowed)
        for layer0 in (
            "flux-system",
            "argocd",
            "kube-system",
            "openbao",
            "openbao-admin",
            "external-secrets",
            "cert-manager",
            "trust-manager",
            "piraeus-datastore",
            "cluster-secrets",
            "workload-gateway",
            "cnpg-system",
            "kured",
        ):
            self.assertIn(layer0, denied)

    def test_router_lan_dns_publishes_zot_registry_and_acme_forward(self):
        router_doc = yq_docs(ROOT / "ansible/host_vars/router.yml")[0]
        hosts = {
            f"{h['hostname']}.{h['domain']}": h
            for h in router_doc["router_services_dns_static_hosts"]
        }
        self.assertIn("registry.apps.jseba.dev", hosts)
        self.assertEqual(hosts["registry.apps.jseba.dev"]["rr"], "A")
        self.assertEqual(hosts["registry.apps.jseba.dev"]["server"], "172.16.80.17")
        self.assertIs(hosts["registry.apps.jseba.dev"]["production_only"], True)

        self.assertIn(
            "_acme-challenge.registry.apps.jseba.dev",
            set(router_doc["router_services_dns_public_forward_names"]),
        )
        self.assertIn(
            "registry.apps.jseba.dev",
            set(router_doc["router_services_local_zones"]),
        )


if __name__ == "__main__":
    unittest.main()
