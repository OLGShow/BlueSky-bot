#!/usr/bin/env bash
# Read-only prod health check for the BlueSky bot host.
# Bash is only a thin wrapper: all parsing/checks live in app/health_report.py
# (python3 is allowed; no third-party dependencies).
#
# Usage: bash scripts/prod_health_check.sh
# Env overrides: BOT_DIR (default /opt/bluesky-bot),
# REPORT_DIR (default <BOT_DIR>/reports), HEALTH_WEBHOOK_URL (optional alert).
#
# Exit code: 0 = OK/WARN, 1 = CRITICAL.
set -euo pipefail

BOT_DIR="${BOT_DIR:-/opt/bluesky-bot}"
REPORT_DIR="${REPORT_DIR:-$BOT_DIR/reports}"
HEALTH_WEBHOOK_URL="${HEALTH_WEBHOOK_URL:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

export BOT_DIR REPORT_DIR

# Run the health check module (prints human-readable summary).
set +e
python3 "$REPO_ROOT/app/health_report.py"
RC=$?
set -e

# Optional webhook alert on CRITICAL (exit code 1).
if [ "$RC" -eq 1 ] && [ -n "$HEALTH_WEBHOOK_URL" ]; then
  REPORT_PATH="$REPORT_DIR/health_$(date +%F).json"
  if [ -f "$REPORT_PATH" ]; then
    curl -sS -X POST "$HEALTH_WEBHOOK_URL" \
      -H "Content-Type: application/json" \
      -d @"$REPORT_PATH" || true
  fi
fi

exit "$RC"
