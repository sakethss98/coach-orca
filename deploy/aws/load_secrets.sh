#!/usr/bin/env bash
# Run by systemd before the coach starts (ExecStartPre): every SSM parameter under /oura-coach/ becomes one
# KEY=value line in /run/oura-coach/env (tmpfs: never on disk, owner-only). The instance reads them with its own
# IAM role; no key is stored on the machine. Parameter names are the variable names: /oura-coach/OPENAI_API_KEY.
set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
OUT="/run/oura-coach/env"
umask 077
tmp="$(mktemp /run/oura-coach/env.XXXXXX)"
aws ssm get-parameters-by-path --region "$REGION" --path /oura-coach/ --with-decryption --recursive \
    --query 'Parameters[].[Name,Value]' --output text |
while IFS=$'\t' read -r name value; do
    printf '%s=%s\n' "${name##*/}" "$value" >> "$tmp"
done
mv "$tmp" "$OUT"
