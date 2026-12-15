#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

CONFIG="$HOME/.config/wds/s3_bucket"

# Prepared uploads are disabled by default.
unset WDS_S3_PREPARED_UPLOAD_IDS
unset WDS_S3_BUCKET

if [[ "${1:-}" == "--offline" ]]; then
    echo "Starting WDS without S3 connectivity."
else
    if [[ ! -s "$CONFIG" ]]; then
        echo "Missing WDS bucket configuration: $CONFIG"
        exit 1
    fi

    export WDS_S3_BUCKET="$(cat "$CONFIG")"

    echo "Checking AWS authentication..."

    if ! aws sts get-caller-identity \
        --profile wds-s3 \
        --region us-east-2 \
        --no-cli-pager > /dev/null; then

        echo "AWS authentication unavailable."
        echo "If expired, renew with:"
        echo "  aws login --profile default --remote"
        echo "Or start without S3:"
        echo "  bash START_WDS.sh --offline"
        exit 1
    fi

    echo "Checking S3 bucket access..."

    aws s3api head-bucket \
        --bucket "$WDS_S3_BUCKET" \
        --profile wds-s3 \
        --region us-east-2 \
        --no-cli-pager > /dev/null

    echo "PASS: AWS and S3 access verified."
fi

echo "Prepared scenario uploads disabled."
echo "Starting WDS Facilitator Dashboard..."

exec bash RUN_PREP_CODESPACES.sh
