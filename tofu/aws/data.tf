# Read-only references to Tier-0 cloud foundations owned by out-of-cluster
# tofu/aws-admin/. Zero remote-state coupling and zero SOPS keys are required
# in Tier-1 tofu/aws/.
locals {
  oidc_issuer_url = "https://${var.oidc_hostname}"

  k8s_subjects = {
    authentik_eso          = "system:serviceaccount:authentik:eso-aws"
    authentik_backup       = "system:serviceaccount:authentik:authentik-db"
    authentik_restore      = "system:serviceaccount:authentik-restore:authentik-db-restore"
    nautobot_eso           = "system:serviceaccount:nautobot:eso-aws"
    nautobot_backup        = "system:serviceaccount:nautobot:nautobot-db"
    nautobot_restore       = "system:serviceaccount:nautobot-restore:nautobot-db-restore"
    cluster_autoscaler_eso = "system:serviceaccount:cluster-autoscaler:eso-aws"
    seaweedfs_backup       = "system:serviceaccount:seaweedfs:seaweedfs-db"
    seaweedfs_restore      = "system:serviceaccount:seaweedfs-restore:seaweedfs-db-restore"
    forgejo_backup         = "system:serviceaccount:forgejo:forgejo-db"
    forgejo_restore        = "system:serviceaccount:forgejo-restore:forgejo-db-restore"
    forgejo_git_backup     = "system:serviceaccount:forgejo:forgejo-git-backup"
    woodpecker_backup      = "system:serviceaccount:woodpecker:woodpecker-db"
    woodpecker_restore     = "system:serviceaccount:woodpecker-restore:woodpecker-db-restore"
  }

  # Workload Secrets Manager secret names owned by tofu/aws-admin/secrets.tf.
  # Looked up via DescribeSecret metadata only (zero secret values are read).
  workload_secret_names = {
    authentik_signing_key = "sebalabs/k8s/authentik-signing-key"
    nautobot_secret_key   = "sebalabs/k8s/nautobot-secret-key"
    nautobot_oidc         = "sebalabs/k8s/nautobot-oidc"
  }
}

data "aws_iam_openid_connect_provider" "kubernetes" {
  url = local.oidc_issuer_url
}

data "aws_secretsmanager_secret" "workload" {
  for_each = local.workload_secret_names

  name = each.value
}

data "aws_iam_policy" "workload_role_boundary" {
  name = "sebalabs-atlantis-workload-role-boundary"
}
