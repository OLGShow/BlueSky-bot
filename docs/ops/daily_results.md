# Daily results report → Telegram

`scripts/daily_results_report.py` aggregates the reports the bot already writes into one daily message and sends it to Telegram. It is standalone (stdlib only): it never imports, restarts or configures the bot.

## Usage

```bash
cd /opt/bluesky-bot
python3 scripts/daily_results_report.py --dry-run              # print, no send
python3 scripts/daily_results_report.py --date 2026-12-08       # specific day
python3 scripts/daily_results_report.py --date 2026-12-08 --force
```

The report day defaults to **yesterday UTC**. `--dry-run` writes `reports/daily_results_YYYY-MM-DD.md` but does not send or update the sent-state. A second run for the same day is a no-op unless `--force` is given.

## Data sources

| Section | Source |
|---|---|
| Audience | `learning_followers.json`, `reports/followers_daily_*.json` |
| Follow-back | `reports/follow_quality_*.json` |
| Content / A-B | `reports/content_experiment_*.json`, `reports/publication_events.jsonl` |
| Actions | `action_ledger.jsonl` |
| Health | `reports/health_*.json` |
| Spend | `llm_spend.json` |
| Learning | `learning_guard_state.json`, `learning_state.json` |
| Trends | `reports/trends_latest.json` |

A missing or broken source renders as "н/д" / an omitted line; it never fails the report.

## Delivery

- Telegram `sendMessage`, `parse_mode=HTML`, message capped at 4000 characters (lowest-priority sections are dropped first).
- Credentials: `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`, falling back to `HEALTH_TELEGRAM_TOKEN` / `HEALTH_TELEGRAM_CHAT_ID` from `/etc/bluesky-bot/health_alert.env` (root, 600). They are never logged.
- The sent state lives in `reports/daily_results_sent.json` (`message_id`, `sent_at`, `spent_usd` per day); the spend delta in the next report is computed from it.

## Cron

```cron
0 9 * * * cd /opt/bluesky-bot && set -a; . /etc/bluesky-bot/health_alert.env; set +a; python3 scripts/daily_results_report.py >> reports/daily_results.log 2>&1 || { echo CRITICAL daily_results; date -Is; } >> reports/ALERTS.log
```

09:00 local time is 01:00 UTC, so the previous UTC day is complete. Exit code 1 (send failure) also lands in `reports/ALERTS.log`.

## Notes

- Follower totals come from `learning_followers.json` (profile count). The cohort size is the visible set returned by `getFollowers`, which is structurally lower (~76%) than the profile count.
- Action counts use the ledger timestamp as recorded; a naive timestamp is treated as UTC.
