"""Validate Git Forge & CI (LAB-126 / LAB-127) AWS, OpenBao, Authentik, SeaweedFS, and Layer-0 foundations."""
import json
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOFU_AWS_ADMIN = ROOT / "tofu/aws-admin"
TOFU_AWS = ROOT / "tofu/aws"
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


class GitForgeFoundationsTests(unittest.TestCase):
    def test_aws_oidc_registers_all_forgejo_woodpecker_and_publisher_subjects(self):
        subjects_tf = (
            (TOFU_AWS_ADMIN / "oidc.tf").read_text(encoding="utf-8")
            + "\n"
            + (TOFU_AWS / "data.tf").read_text(encoding="utf-8")
        )
        expected_subjects = {
            "forgejo_backup": "system:serviceaccount:forgejo:forgejo-db",
            "forgejo_restore": "system:serviceaccount:forgejo-restore:forgejo-db-restore",
            "forgejo_git_backup": "system:serviceaccount:forgejo:forgejo-git-backup",
            "woodpecker_backup": "system:serviceaccount:woodpecker:woodpecker-db",
            "woodpecker_restore": "system:serviceaccount:woodpecker-restore:woodpecker-db-restore",
            "gitops_publisher": "system:serviceaccount:woodpecker-gitops-publish:ecr-publisher",
        }
        for key, subject in expected_subjects.items():
            self.assertRegex(
                subjects_tf,
                rf'{re.escape(key)}\s*=\s*"{re.escape(subject)}"',
                f"missing IRSA subject {key} -> {subject}",
            )

    def test_aws_backups_provision_forgejo_and_woodpecker_buckets_and_scoped_git_backup_role(self):
        backups_tf = (TOFU_AWS / "backups.tf").read_text(encoding="utf-8")
        for expected in (
            'bucket         = "sebalabs-k8s-forgejo-backups-${var.aws_account_id}"',
            'bucket         = "sebalabs-k8s-woodpecker-backups-${var.aws_account_id}"',
            'git_repos_age  = 30',
            'prefix = "git-repos/"',
            'role_name = "sebalabs-k8s-forgejo-backup"',
            'role_name = "sebalabs-k8s-forgejo-restore"',
            'role_name = "sebalabs-k8s-woodpecker-backup"',
            'role_name = "sebalabs-k8s-woodpecker-restore"',
        ):
            self.assertIn(expected, backups_tf)
        self.assertRegex(backups_tf, r'name\s*=\s*"sebalabs-k8s-forgejo-git-backup"')

        # forgejo-git-backup must be write-only under git-repos/* with zero read or delete rights.
        git_policy_match = re.search(
            r'data "aws_iam_policy_document" "forgejo_git_backup" \{(.*?)\n\}',
            backups_tf,
            re.S,
        )
        self.assertIsNotNone(git_policy_match)
        git_policy = git_policy_match.group(1)
        self.assertIn('${aws_s3_bucket.backups["forgejo"].arn}/git-repos/*', git_policy)
        self.assertIn('"s3:PutObject"', git_policy)
        self.assertNotIn('"s3:DeleteObject"', git_policy)
        self.assertNotIn('"s3:GetObject"', git_policy)

    def test_aws_ecr_and_kms_scope_gitops_publisher_exclusively_to_gitops_repo_and_cosign_key(self):
        kms_tf = (TOFU_AWS_ADMIN / "kms.tf").read_text(encoding="utf-8")
        self.assertIn('resource "aws_kms_key" "gitops_cosign"', kms_tf)
        self.assertIn('key_usage                = "SIGN_VERIFY"', kms_tf)
        self.assertIn('customer_master_key_spec = "ECC_NIST_P256"', kms_tf)
        self.assertIn('name          = "alias/sebalabs-k8s-gitops-cosign"', kms_tf)

        ecr_tf = (TOFU_AWS_ADMIN / "ecr.tf").read_text(encoding="utf-8")
        self.assertIn('name               = "sebalabs-k8s-gitops-publisher"', ecr_tf)
        self.assertIn("local.k8s_subjects.gitops_publisher", ecr_tf)
        self.assertIn('resource "aws_iam_role_policy" "k8s_gitops_cosign"', ecr_tf)
        self.assertIn('resource "aws_iam_role_policy" "github_gitops_cosign"', ecr_tf)

        # Negative-auth: k8s_gitops_publisher must not receive S3, Secrets Manager, or non-gitops ECR rights.
        k8s_pub_section = ecr_tf.split('resource "aws_iam_role" "k8s_gitops_publisher"', 1)[1].split(
            "# Flux source-controller", 1
        )[0]
        for forbidden in ("secretsmanager", "s3:", "nautobot", "cluster_autoscaler"):
            self.assertNotIn(forbidden, k8s_pub_section)

        outputs_tf = (
            (TOFU_AWS_ADMIN / "outputs.tf").read_text(encoding="utf-8")
            + "\n"
            + (TOFU_AWS / "outputs.tf").read_text(encoding="utf-8")
        )
        for expected_output in (
            'output "gitops_cosign_kms_key_id"',
            'output "gitops_cosign_kms_key_arn"',
            'output "gitops_cosign_kms_alias"',
            "k8s_gitops_publisher",
            "forgejo_git_backup",
        ):
            self.assertIn(expected_output, outputs_tf)

    def test_openbao_policies_isolate_forgejo_and_woodpecker_readers(self):
        policies_tf = (TOFU_OPENBAO / "policies.tf").read_text(encoding="utf-8")
        self.assertRegex(
            policies_tf,
            r'eso-openbao-forgejo\s*=\s*\{[^}]*namespace\s*=\s*"forgejo"[^}]*kv_path\s*=\s*"services/forgejo/\*"',
        )
        self.assertRegex(
            policies_tf,
            r'eso-openbao-woodpecker\s*=\s*\{[^}]*namespace\s*=\s*"woodpecker"[^}]*kv_path\s*=\s*"services/woodpecker/\*"',
        )
        # Woodpecker reader must never be granted oidc/ or forgejo/ paths.
        woodpecker_override = re.search(r"eso-openbao-woodpecker\s*=\s*<<-", policies_tf)
        self.assertIsNone(woodpecker_override, "eso-openbao-woodpecker should remain scoped strictly to kv/services/woodpecker/*")

    def test_authentik_forgejo_provider_publishes_secret_to_openbao_and_keeps_rbac_boundary(self):
        forgejo_tf = (TOFU_AUTHENTIK / "forgejo.tf").read_text(encoding="utf-8")
        for expected in (
            'client_id                  = "kosmos-forgejo"',
            'client_type                = "confidential"',
            'url               = "https://git.apps.jseba.dev/user/oauth2/authentik/callback"',
            'toset(["openid", "profile", "email"])',
            'slug               = "forgejo"',
            'meta_launch_url    = "https://git.apps.jseba.dev/"',
            'mount               = "oidc"',
            'name                = "forgejo"',
            "fetch_certificate = false",
            "fetch_key         = false",
        ):
            self.assertIn(expected, forgejo_tf)

    def test_layer0_route53_acme_policies_and_tls_certs_admit_forgejo_and_woodpecker(self):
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
                "'workload-gateway/forgejo-lets-encrypt-staging': 'git.apps.jseba.dev'",
                "'workload-gateway/forgejo-lets-encrypt': 'git.apps.jseba.dev'",
                "'workload-gateway/woodpecker-lets-encrypt-staging': 'ci.apps.jseba.dev'",
                "'workload-gateway/woodpecker-lets-encrypt': 'ci.apps.jseba.dev'",
            ):
                self.assertIn(entry, approved)

        tls_docs = yq_docs(WORKLOAD_ENDPOINTS / "tls-certs.yaml")
        issuers = {d["metadata"]["name"]: d for d in tls_docs if d.get("kind") == "Issuer"}
        certs = {d["metadata"]["name"]: d for d in tls_docs if d.get("kind") == "Certificate"}
        for issuer_name, dns_name in (
            ("forgejo-lets-encrypt-staging", "git.apps.jseba.dev"),
            ("forgejo-lets-encrypt", "git.apps.jseba.dev"),
            ("woodpecker-lets-encrypt-staging", "ci.apps.jseba.dev"),
            ("woodpecker-lets-encrypt", "ci.apps.jseba.dev"),
        ):
            self.assertIn(issuer_name, issuers)
            self.assertEqual(issuers[issuer_name]["spec"]["acme"]["disableAccountKeyGeneration"], True)
            solver = issuers[issuer_name]["spec"]["acme"]["solvers"][0]
            self.assertEqual(solver["selector"]["dnsNames"], [dns_name])
            self.assertEqual(solver["dns01"]["route53"]["hostedZoneID"], "Z007954423FUHXI9D1JD9")

        for cert_name, secret_name, dns_name, issuer_name in (
            ("forgejo", "forgejo-tls", "git.apps.jseba.dev", "forgejo-lets-encrypt"),
            ("woodpecker", "woodpecker-tls", "ci.apps.jseba.dev", "woodpecker-lets-encrypt"),
        ):
            cert = certs[cert_name]
            self.assertEqual(cert["spec"]["secretName"], secret_name)
            self.assertEqual(cert["spec"]["dnsNames"], [dns_name])
            self.assertEqual(cert["spec"]["issuerRef"]["name"], issuer_name)
            self.assertEqual(cert["spec"]["privateKey"]["algorithm"], "RSA")
            self.assertEqual(cert["spec"]["privateKey"]["size"], 3072)

    def test_layer0_ssh_vip_and_announcement_policy_use_non_colliding_172_16_80_19(self):
        pools = {d["metadata"]["name"]: d for d in yq_docs(WORKLOAD_ENDPOINTS / "vip.yaml")}
        self.assertEqual(pools["private-workloads"]["spec"]["blocks"], [{"cidr": "172.16.80.17/32"}])
        ssh_pool = pools["forgejo-ssh"]
        self.assertEqual(ssh_pool["spec"]["blocks"], [{"cidr": "172.16.80.19/32"}])
        self.assertEqual(
            ssh_pool["spec"]["serviceSelector"]["matchLabels"],
            {
                "io.kubernetes.service.namespace": "forgejo",
                "io.kubernetes.service.name": "forgejo-ssh",
            },
        )
        # Verify no collision with openbao-private (172.16.80.18/32).
        openbao_pools = [
            d
            for d in yq_docs(ROOT / "k8s/bootstrap/secrets/openbao-private-endpoint.yaml")
            if d.get("kind") == "CiliumLoadBalancerIPPool"
        ]
        self.assertEqual(openbao_pools[0]["spec"]["blocks"], [{"cidr": "172.16.80.18/32"}])

        announces = {d["metadata"]["name"]: d for d in yq_docs(WORKLOAD_ENDPOINTS / "announce.yaml")}
        ssh_ann = announces["forgejo-ssh"]
        self.assertEqual(
            ssh_ann["spec"]["serviceSelector"]["matchLabels"],
            {
                "io.kubernetes.service.namespace": "forgejo",
                "io.kubernetes.service.name": "forgejo-ssh",
            },
        )
        self.assertIs(ssh_ann["spec"]["loadBalancerIPs"], True)
        self.assertIs(ssh_ann["spec"]["externalIPs"], False)

    def test_argocd_core_services_appproject_admits_forgejo_and_woodpecker_namespaces(self):
        proj = yq_docs(ROOT / "k8s/bootstrap/argocd/projects/core-services.yaml")[0]
        dests = proj["spec"]["destinations"]
        allowed = {d["namespace"] for d in dests if not d["namespace"].startswith("!")}
        denied = {d["namespace"][1:] for d in dests if d["namespace"].startswith("!")}
        for ns in (
            "forgejo",
            "forgejo-restore",
            "woodpecker",
            "woodpecker-restore",
            "woodpecker-runs",
            "woodpecker-gitops-publish",
        ):
            self.assertIn(ns, allowed)
        for layer0 in ("flux-system", "argocd", "kube-system", "openbao", "workload-gateway", "cnpg-system"):
            self.assertIn(layer0, denied)

    def test_router_lan_dns_publishes_forgejo_woodpecker_and_acme_forwards(self):
        router_doc = yq_docs(ROOT / "ansible/host_vars/router.yml")[0]
        hosts = {
            f"{h['hostname']}.{h['domain']}": h
            for h in router_doc["router_services_dns_static_hosts"]
        }
        self.assertEqual(hosts["git.apps.jseba.dev"]["server"], "172.16.80.17")
        self.assertEqual(hosts["ssh.git.apps.jseba.dev"]["server"], "172.16.80.19")
        self.assertEqual(hosts["ci.apps.jseba.dev"]["server"], "172.16.80.17")
        for fqdn in ("git.apps.jseba.dev", "ssh.git.apps.jseba.dev", "ci.apps.jseba.dev"):
            self.assertIs(hosts[fqdn]["production_only"], True)

        forwards = set(router_doc["router_services_dns_public_forward_names"])
        self.assertIn("_acme-challenge.git.apps.jseba.dev", forwards)
        self.assertIn("_acme-challenge.ci.apps.jseba.dev", forwards)

        local_zones = set(router_doc["router_services_local_zones"])
        self.assertIn("git.apps.jseba.dev", local_zones)
        self.assertIn("ci.apps.jseba.dev", local_zones)


if __name__ == "__main__":
    unittest.main()
