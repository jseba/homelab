resource "aws_route53_zone" "workload_apps" {
  name    = var.dns_zone_name
  comment = "Delegated public DNS for SebaLabs Kubernetes workload endpoints"

  lifecycle {
    prevent_destroy = true
  }
}

# cert-manager ACME DNS-01 role (scoped exclusively to the apps.jseba.dev zone).
data "aws_iam_policy_document" "cert_manager_acme_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.kubernetes.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_hostname}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_hostname}:sub"
      values   = [local.k8s_subjects.cert_manager]
    }
  }
}

resource "aws_iam_role" "cert_manager_acme" {
  name               = "sebalabs-k8s-cert-manager-acme"
  assume_role_policy = data.aws_iam_policy_document.cert_manager_acme_trust.json
}

data "aws_iam_policy_document" "cert_manager_acme" {
  statement {
    sid       = "GetChange"
    effect    = "Allow"
    actions   = ["route53:GetChange"]
    resources = ["arn:aws:route53:::change/*"]
  }

  statement {
    sid       = "ListHostedZones"
    effect    = "Allow"
    actions   = ["route53:ListHostedZonesByName"]
    resources = ["*"]
  }

  statement {
    sid    = "ManageAcmeTxtRecords"
    effect = "Allow"
    actions = [
      "route53:ChangeResourceRecordSets",
      "route53:ListResourceRecordSets",
    ]
    resources = [aws_route53_zone.workload_apps.arn]
  }
}

resource "aws_iam_role_policy" "cert_manager_acme" {
  name   = "route53-acme-dns01"
  role   = aws_iam_role.cert_manager_acme.id
  policy = data.aws_iam_policy_document.cert_manager_acme.json
}

# ExternalDNS role shared by the private (pilot-external-dns) and public
# (public-external-dns) instances, both scoped to workload-gateway and apps.jseba.dev.
data "aws_iam_policy_document" "external_dns_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.kubernetes.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_hostname}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_hostname}:sub"
      values = [
        local.k8s_subjects.pilot_external_dns,
        local.k8s_subjects.public_external_dns,
      ]
    }
  }
}

resource "aws_iam_role" "external_dns" {
  name               = "sebalabs-k8s-external-dns"
  assume_role_policy = data.aws_iam_policy_document.external_dns_trust.json
}

data "aws_iam_policy_document" "external_dns" {
  statement {
    sid    = "DiscoverZones"
    effect = "Allow"
    actions = [
      "route53:ListHostedZones",
      "route53:ListTagsForResource",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "UpsertWorkloadRecords"
    effect = "Allow"
    actions = [
      "route53:ChangeResourceRecordSets",
      "route53:ListResourceRecordSets",
    ]
    resources = [aws_route53_zone.workload_apps.arn]
  }
}

resource "aws_iam_role_policy" "external_dns" {
  name   = "route53-workload-records"
  role   = aws_iam_role.external_dns.id
  policy = data.aws_iam_policy_document.external_dns.json
}
