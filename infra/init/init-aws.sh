#!/usr/bin/env bash
# Initialisation de Floci, relançable sans supprimer les données.
set -euo pipefail

BUCKET_NAME="${BUCKET_NAME:-uploads}"
QUEUE_NAME="${QUEUE_NAME:-jobs}"
DLQ_NAME="${QUEUE_NAME}-dlq"
TABLE_NAME="${TABLE_NAME:-results}"
SECRETS_DIR="${SECRETS_DIR:-/run/secrets}"
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"
export AWS_PAGER="" AWS_EC2_METADATA_DISABLED=true
: "${AWS_ENDPOINT_URL:?Endpoint Floci manquant}"

if [[ -f "$SECRETS_DIR/aws_access_key_id" ]]; then
  AWS_ACCESS_KEY_ID=$(cat "$SECRETS_DIR/aws_access_key_id")
fi
if [[ -f "$SECRETS_DIR/aws_secret_access_key" ]]; then
  AWS_SECRET_ACCESS_KEY=$(cat "$SECRETS_DIR/aws_secret_access_key")
fi
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
: "${AWS_ACCESS_KEY_ID:?Identifiant Floci manquant}" "${AWS_SECRET_ACCESS_KEY:?Secret Floci manquant}"

echo "==> Attente de Floci"
for ((i=1; i<=30; i++)); do
  if aws s3api list-buckets >/dev/null 2>&1; then
    break
  fi
  if (( i == 30 )); then
    echo "Floci indisponible après 30 tentatives" >&2
    exit 1
  fi
  sleep 2
done

# Le contrat fixe us-east-1, qui ne nécessite pas de LocationConstraint.
if ! aws s3api head-bucket --bucket "$BUCKET_NAME" 2>/dev/null; then
  aws s3api create-bucket --bucket "$BUCKET_NAME" >/dev/null
fi
echo "==> Bucket prêt ($BUCKET_NAME)"

ensure_queue() {
  aws sqs get-queue-url --queue-name "$1" --query QueueUrl --output text 2>/dev/null ||
    aws sqs create-queue --queue-name "$1" --query QueueUrl --output text
}

dlq_url=$(ensure_queue "$DLQ_NAME")
dlq_arn=$(aws sqs get-queue-attributes --queue-url "$dlq_url" \
  --attribute-names QueueArn --query 'Attributes.QueueArn' --output text)
if [[ "$dlq_arn" != arn:*:sqs:* ]]; then
  echo "ARN de la DLQ invalide" >&2
  exit 1
fi
queue_url=$(ensure_queue "$QUEUE_NAME")
# RedrivePolicy est une chaîne JSON dans le dictionnaire des attributs SQS.
printf -v attributes '{"RedrivePolicy":"{\\"deadLetterTargetArn\\":\\"%s\\",\\"maxReceiveCount\\":3}"}' "$dlq_arn"
aws sqs set-queue-attributes --queue-url "$queue_url" --attributes "$attributes"
echo "==> Files prêtes ($QUEUE_NAME vers $DLQ_NAME après 3 réceptions)"

if ! aws dynamodb describe-table --table-name "$TABLE_NAME" >/dev/null 2>&1; then
  aws dynamodb create-table --table-name "$TABLE_NAME" \
    --attribute-definitions AttributeName=job_id,AttributeType=S \
    --key-schema AttributeName=job_id,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST >/dev/null
fi
aws dynamodb wait table-exists --table-name "$TABLE_NAME"
echo "==> Table active ($TABLE_NAME)"
echo "==> Init terminée"
