#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

echo "===== WDS AUTOMATIC STARTUP ====="

unset WDS_S3_PREPARED_UPLOAD_IDS
unset WDS_S3_BUCKET

if [[ "${CODESPACES:-}" != "true" ]]; then
    echo "Automatic startup is intended for Codespaces."
    exit 1
fi

if [[ ! -x .venv-wds/bin/python ]]; then
    echo "Python environment missing."
    echo "Run: bash SETUP_PREP_CODESPACES.sh"
    exit 1
fi

# Prevent simultaneous automated launches.
exec 9>.venv-wds/wds-startup.lock

if ! flock -n 9; then
    echo "Another WDS automatic startup is active."
    exit 0
fi

check_private_port() {
    local ports

    ports="$(timeout 30s gh codespace ports \
        --codespace "$CODESPACE_NAME" \
        --json sourcePort,visibility)" || return 1

    printf '%s\n' "$ports" | .venv-wds/bin/python -c '
import json, sys
ports = json.load(sys.stdin)
matches = [p for p in ports if p.get("sourcePort") == 8765]
sys.exit(0 if len(matches) == 1 and
         matches[0].get("visibility") == "private" else 1)
'
}

echo "Checking port privacy..."

if ! check_private_port; then
    echo "STOP: Port 8765 could not be verified as private."
    echo "Check the Codespaces Ports panel before restarting."
    exit 1
fi

echo "PASS: Port 8765 is private."

# Do not interfere with an existing backend.
listeners="$(ss -H -ltn 'sport = :8765')"

if [[ -n "$listeners" ]]; then
    echo "Port 8765 is already occupied."
    echo "No additional backend will be started."
    exit 0
fi

CONFIG="$HOME/.config/wds/s3_bucket"

export AWS_PAGER=""
export AWS_CLI_AUTO_PROMPT=off
export AWS_MAX_ATTEMPTS=2

if [[ -s "$CONFIG" ]]; then
    BUCKET="$(cat "$CONFIG")"

    echo "Checking AWS and S3 access..."

    if timeout 25s aws sts get-caller-identity \
        --profile wds-s3 \
        --region us-east-2 \
        --no-cli-pager >/dev/null 2>&1 &&
       timeout 25s aws s3api head-bucket \
        --bucket "$BUCKET" \
        --profile wds-s3 \
        --region us-east-2 \
        --no-cli-pager >/dev/null 2>&1; then

        export WDS_S3_BUCKET="$BUCKET"
        echo "PASS: AWS and S3 access verified."
    else
        echo "AWS unavailable. Starting in offline mode."
        echo "Renew credentials if needed:"
        echo "  aws login --profile default --remote"
    fi
else
    echo "No S3 configuration found. Starting offline."
fi

# Recheck privacy immediately before launching.
if ! check_private_port; then
    echo "STOP: Port privacy could not be verified."
    exit 1
fi

echo "Prepared scenario uploads disabled."
echo "Starting WDS Facilitator Dashboard..."
echo "TRAINING ONLY"
echo "https://${CODESPACE_NAME}-8765.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}/scenario_builder.html"

exec bash RUN_PREP_CODESPACES.sh
