#!/usr/bin/env bash
# Read-only prod health check for the BlueSky bot host.
# Run from the repo root on any machine with SSH key auth to the host.
#
# Usage: bash scripts/prod_health_check.sh <user@host> [remote_dir]
#   e.g. bash scripts/prod_health_check.sh root@192.168.2.6
#
# Does NOT change bot runtime behavior and does NOT deploy anything:
#   1. drift: sha256 of deployed code/config vs repo mirror opt/bluesky-bot/
#   2. systemd unit state + main PID
#   3. Traceback / error / 429 counts in recent journal
#   4. fresh growth baseline -> reports/growth_baseline_<date>.json
set -euo pipefail

TARGET="${1:?usage: prod_health_check.sh <user@host> [remote_dir]}"
REMOTE_DIR="${2:-/opt/bluesky-bot}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MIRROR="$REPO_ROOT/opt/bluesky-bot"
OUT="$REPO_ROOT/reports/growth_baseline_$(date +%F).json"

echo "== 1. Deployed drift vs mirror ($MIRROR) =="
TMP_EXPECTED="$(mktemp)"; TMP_ACTUAL="$(mktemp)"; TMP_DRIFT="$(mktemp)"
trap 'rm -f "$TMP_EXPECTED" "$TMP_ACTUAL" "$TMP_DRIFT"' EXIT
( cd "$MIRROR" && find . -maxdepth 2 \( -name '*.py' -o -name 'bot_config.json' -o -name 'env.example' \) | LC_ALL=C sort | xargs sha256sum | sed -E 's/^([0-9a-f]{64}) [ *]/\1  /' ) > "$TMP_EXPECTED"
ssh "$TARGET" "cd '$REMOTE_DIR' && find . -maxdepth 2 \( -name '*.py' -o -name 'bot_config.json' -o -name 'env.example' \) | LC_ALL=C sort | xargs sha256sum" | sed -E 's/^([0-9a-f]{64}) [ *]/\1  /' > "$TMP_ACTUAL"
if diff -u "$TMP_EXPECTED" "$TMP_ACTUAL" > "$TMP_DRIFT"; then
  echo "drift: none (deployed code matches mirror)"
else
  echo "drift detected (expected vs deployed):"
  grep -E '^[+-]' "$TMP_DRIFT" | grep -v '^[+-][+-]' || true
fi

echo "== 2. Service state =="
ssh "$TARGET" "systemctl is-active bluesky-bot && systemctl show bluesky-bot -p MainPID,ActiveEnterTimestamp,NRestarts --value"

echo "== 3. Journal health (7d tracebacks / 24h error|HTTP 429 lines) =="
ssh "$TARGET" "journalctl -u bluesky-bot --since '7 days ago' --no-pager | grep -c 'Traceback' || true"
ssh "$TARGET" "journalctl -u bluesky-bot --since '24 hours ago' --no-pager | grep -ciE '\berror\b|HTTP[^[:space:]]*[[:space:]]+429([[:space:]]|$)' || true"

echo "== 4. Growth baseline =="
ssh "$TARGET" "cd '$REMOTE_DIR' && python3 - --path '$REMOTE_DIR'" < "$REPO_ROOT/scripts/growth_baseline.py" > "$OUT"
echo "baseline -> $OUT"
