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

## Notes
- Heartbeat must be updated regularly (default warn >10min, critical >30min)
- Logs are checked for Traceback/ERROR in the last 24 hours
- Retro age >8 days = WARN, >10 days = CRITICAL
- Mean reward drop >35% vs baseline = CRITICAL (hard kill threshold)
- Disk free <15% = WARN, <10% = CRITICAL
- Memory >90% = WARN, swap >200 MB = WARN
- NRestarts > 0 = WARN