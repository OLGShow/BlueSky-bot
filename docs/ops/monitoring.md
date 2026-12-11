# Monitoring

## How to run manually
```bash
cd /opt/bluesky-bot
python3 app/health_report.py
```

## Cron example
Run every 15 minutes:
```cron
*/15 * * * * cd /opt/bluesky-bot && python3 app/health_report.py
```

## Check level meanings

| Level | Meaning | Action |
|-------|---------|--------|
| **OK** | All checks passed | Continue monitoring |
| **WARN** | One or more non-critical issues detected | Investigate, may need action soon |
| **CRITICAL** | Serious issue detected | Immediate action required, may trigger bot restart |

## Reports
Reports are written to `reports/health_YYYY-MM-DD.json` and contain:
- Human-readable summary
- Full JSON with all check results
- Timestamp and bot directory info

## Exit codes
- `0`: OK or WARN (normal monitoring continues)
- `1`: CRITICAL (requires immediate attention/restart)

## Environment variables
- `BOT_DIR`: Path to bot directory (default: `/opt/bluesky-bot`)
- `REPORT_DIR`: Path where reports are stored (default: `<BOT_DIR>/reports`)
- `HEALTH_WEBHOOK_URL`: optional generic webhook; receives the health report JSON on CRITICAL
- `HEALTH_TELEGRAM_TOKEN` / `HEALTH_TELEGRAM_CHAT_ID`: optional Telegram delivery on CRITICAL

Alert credentials live in `/etc/bluesky-bot/health_alert.env` (root, mode 600) and are sourced by the root cron entry. Current Telegram target is DM `406622691` — alerts go directly to the user through the bot; the `bot_Sky` group is not used.

## Notes
- Heartbeat must be updated regularly (default warn >10min, critical >30min)
- Logs are checked for Traceback/ERROR in the last 24 hours
- Retro age >8 days = WARN, >10 days = CRITICAL
- Mean reward drop >35% vs baseline = CRITICAL (hard kill threshold)
- Disk free <15% = WARN, <10% = CRITICAL
- Memory >90% = WARN, swap >200 MB = WARN
- NRestarts > 0 = WARN

## Trends monitor («Актуальное»)
`scripts/trends_monitor.py` runs every 2 hours from cron (root):
- snapshots the official `app.bsky.unspecced.getTrends` list to `reports/trends_history.jsonl`;
- writes the current list + diff to `reports/trends_latest.json`;
- pulls a few posts from each top trend feed;
- is silent by default; `--notify` sends a Telegram digest only when the list changed (new or rising topics).

The bot itself engages with trend feeds (`trends.use_for_engagement: true`, max 3 relevance-gated likes per cycle) and uses live trends for trending commentary posts. Credentials come from `/etc/bluesky-bot/health_alert.env`.