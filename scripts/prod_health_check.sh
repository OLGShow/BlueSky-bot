#!/usr/bin/env bash
# Read-only prod health check for the BlueSky bot host.
# Bash is only a thin wrapper: resolves health_report.py across three layouts:
#   1. dev repo: $REPO_ROOT/app/health_report.py
#   2. flat prod:     $REPO_ROOT/health_report.py
#   3. alternative:  $BOT_DIR/health_report.py
# Then runs that file (python3). No third-party deps.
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

# Resolve health_report.py across possible layouts.
HEALTH_REPORT_PATHS=(
    "$REPO_ROOT/app/health_report.py"
    "$REPO_ROOT/health_report.py"
    "$BOT_DIR/health_report.py"
)
HEALTH_REPORT_PATH=""
for p in "${HEALTH_REPORT_PATHS[@]}"; do
    if [[ -f "$p" ]]; then
        HEALTH_REPORT_PATH="$p"
        break
    fi
done

if [[ -z "$HEALTH_REPORT_PATH" ]]; then
    echo "ERROR: health_report.py not found in any of:" >&2
    echo "  $REPO_ROOT/app/health_report.py" >&2
    echo "  $REPO_ROOT/health_report.py" >&2
    echo "  $BOT_DIR/health_report.py" >&2
    exit 1
fi

export HEALTH_REPORT_PATH
# Run the health check module (prints human-readable summary).
set +e
python3 "$HEALTH_REPORT_PATH"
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
