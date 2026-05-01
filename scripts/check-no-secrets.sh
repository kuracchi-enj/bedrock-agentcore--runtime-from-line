#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

tracked_files="$(git ls-files)"
tracked_files_without_self="$(printf '%s\n' "$tracked_files" | rg -v '^scripts/check-no-secrets\.sh$' || true)"

if [ -z "$tracked_files_without_self" ]; then
  echo "No tracked files found."
  exit 0
fi

patterns=(
  'AKIA[0-9A-Z]{16}'
  'ASIA[0-9A-Z]{16}'
  '-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----'
  'LINE_CHANNEL_ACCESS_TOKEN=(?!your-line-channel-access-token)'
  'LINE_CHANNEL_SECRET=(?!your-line-channel-secret)'
  'LINE_PRIVATE_KEY_JWK=\{(?!.*"\.\.\.")'
  'Authorization["'\'']?\s*:\s*["'\'']Bearer '
  'aws_access_key_id'
  'aws_secret_access_key'
)

failed=0

for pattern in "${patterns[@]}"; do
  if printf '%s\n' "$tracked_files_without_self" | xargs rg -n --pcre2 --color=never "$pattern" >/tmp/check-no-secrets.out 2>/dev/null; then
    echo "Potential secret match for pattern: $pattern"
    cat /tmp/check-no-secrets.out
    echo
    failed=1
  fi
done

rm -f /tmp/check-no-secrets.out

if [ "$failed" -ne 0 ]; then
  echo "Secret scan failed. Review the matches above before pushing."
  exit 1
fi

echo "Secret scan passed."
