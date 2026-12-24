#!/usr/bin/env bash
# Idempotently create and harden the out-of-band AWS S3 bucket and shared KMS
# key used for OpenTofu client-side encrypted state across all roots.
# Run from the repository root with an AWS profile authorized to manage S3/KMS.
set -euo pipefail
set +x
umask 077

export AWS_PROFILE="${AWS_PROFILE:-sebalabs-admin}"
region="${TOFU_STATE_REGION:-us-west-2}"
account_id="${AWS_ACCOUNT_ID:-530259686333}"
bucket_name="${TOFU_STATE_BUCKET:-sebalabs-tofu-state-${account_id}}"
kms_alias="${TOFU_STATE_KMS_ALIAS:-alias/sebalabs-tofu-state}"

for cmd in aws jq mktemp; do
  command -v "$cmd" >/dev/null || { echo "Missing command: $cmd" >&2; exit 1; }
done

caller_account=$(aws sts get-caller-identity --query 'Account' --output text)
if [[ "$caller_account" != "$account_id" ]]; then
  echo "ERROR: active AWS profile '$AWS_PROFILE' is in account '$caller_account', expected '$account_id'." >&2
  exit 1
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/aws-state-bootstrap.XXXXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

# 1. Idempotently create the out-of-band KMS key and alias for state encryption.
kms_key_arn=""
if aws kms describe-key --region "$region" --key-id "$kms_alias" >/dev/null 2>&1; then
  kms_key_arn=$(aws kms describe-key --region "$region" --key-id "$kms_alias" --query 'KeyMetadata.Arn' --output text)
else
  kms_key_arn=$(aws kms create-key \
    --region "$region" \
    --description "Out-of-band OpenTofu client-side state encryption key for sebalabs" \
    --key-usage ENCRYPT_DECRYPT \
    --key-spec SYMMETRIC_DEFAULT \
    --tags TagKey=Project,TagValue=sebalabs TagKey=ManagedBy,TagValue=out-of-band-bootstrap \
    --query 'KeyMetadata.Arn' \
    --output text)
  aws kms create-alias \
    --region "$region" \
    --alias-name "$kms_alias" \
    --target-key-id "$kms_key_arn"
fi

aws kms enable-key-rotation --region "$region" --key-id "$kms_key_arn"

# 2. Idempotently create and harden the out-of-band S3 bucket.
# Do NOT enable Object Lock retention: OpenTofu creates and deletes .tflock on every run.
if ! aws s3api head-bucket --bucket "$bucket_name" >/dev/null 2>&1; then
  if [[ "$region" == "us-east-1" ]]; then
    aws s3api create-bucket \
      --bucket "$bucket_name" \
      --region "$region" \
      --object-ownership BucketOwnerEnforced
  else
    aws s3api create-bucket \
      --bucket "$bucket_name" \
      --region "$region" \
      --create-bucket-configuration "LocationConstraint=${region}" \
      --object-ownership BucketOwnerEnforced
  fi
fi

aws s3api put-bucket-ownership-controls \
  --bucket "$bucket_name" \
  --ownership-controls '{"Rules":[{"ObjectOwnership":"BucketOwnerEnforced"}]}'

aws s3api put-public-access-block \
  --bucket "$bucket_name" \
  --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true

aws s3api put-bucket-versioning \
  --bucket "$bucket_name" \
  --versioning-configuration Status=Enabled

cat >"$work/encryption.json" <<EOF
{
  "Rules": [
    {
      "ApplyServerSideEncryptionByDefault": {
        "SSEAlgorithm": "aws:kms",
        "KMSMasterKeyID": "${kms_key_arn}"
      },
      "BucketKeyEnabled": true
    }
  ]
}
EOF
aws s3api put-bucket-encryption \
  --bucket "$bucket_name" \
  --server-side-encryption-configuration "file://${work}/encryption.json"

cat >"$work/policy.json" <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "DenyInsecureTransport",
      "Effect": "Deny",
      "Principal": "*",
      "Action": "s3:*",
      "Resource": [
        "arn:aws:s3:::${bucket_name}",
        "arn:aws:s3:::${bucket_name}/*"
      ],
      "Condition": {
        "Bool": {
          "aws:SecureTransport": "false"
        }
      }
    }
  ]
}
EOF
aws s3api put-bucket-policy \
  --bucket "$bucket_name" \
  --policy "file://${work}/policy.json"

cat >"$work/lifecycle.json" <<'EOF'
{
  "Rules": [
    {
      "ID": "expire-old-noncurrent-state-versions",
      "Status": "Enabled",
      "Filter": {},
      "NoncurrentVersionExpiration": {
        "NoncurrentDays": 30,
        "NewerNoncurrentVersions": 10
      },
      "AbortIncompleteMultipartUpload": {
        "DaysAfterInitiation": 7
      }
    }
  ]
}
EOF
aws s3api put-bucket-lifecycle-configuration \
  --bucket "$bucket_name" \
  --lifecycle-configuration "file://${work}/lifecycle.json"

jq -n \
  --arg account_id "$account_id" \
  --arg region "$region" \
  --arg bucket "$bucket_name" \
  --arg kms_alias "$kms_alias" \
  --arg kms_key_arn "$kms_key_arn" \
  '{
    account_id: $account_id,
    region: $region,
    state_bucket: $bucket,
    state_kms_alias: $kms_alias,
    state_kms_key_arn: $kms_key_arn
  }'
