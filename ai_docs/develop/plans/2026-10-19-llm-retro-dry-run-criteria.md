# When to lift `llm_retro.dry_run`

**Status:** Policy (dry_run stays **true** until criteria met)  
**Updated:** 2026-10-28 (closed-loop artifacts)

## Current

`bot_config.json` → `llm_retro.dry_run: true`  
LLM writes `reports/retro_*.json` + hypothesis as **proposed**; does **not** mutate `learning_parameters`.

Related artifacts (host cwd `/opt/bluesky-bot`):

| Artifact | Role |
|----------|------|
| `reports/retro_YYYY-MM-DD.json` | patch, `applied`, `skip_reason`, `hypothesis_id` |
| `reports/what_we_learned_YYYY-MM-DD.md` | human digest |
| `reports/learning_weekly_YYYY-MM-DD.json` | strategy+format+engagement+guard snapshot |
| `reports/learning_hypotheses.jsonl` | patch ledger (review/rollback after lift) |
| `learning_guard_state.json` | KPI baseline / kill-switch |

## Lift dry_run only when ALL are true

1. **≥ 2 weekly retro reports** on the live host (`reports/retro_*.json`) with sensible allowlisted patches after validate (no junk keys; values inside `BOUNDS`; empty `{}` is OK if healthy).
2. **≥ 1 `what_we_learned_*.md`** that matches the same week’s snapshot (arms / guard / retro section readable).
3. **≥ 14 days** of bandit credit (strategy 6h/24h) without SafetyGovernor **freeze storms** (frequent `can_credit=false` / CB open).
4. **Learning guard not stuck hard-red** for the last 7 days: no repeated `mean_reward_drop` / `credit_mass_drop` / `top_arm_share` blocks in journal or `learning_guard.reasons` in weekly JSON. Soft `credit_mass<min` early on is fine.
5. **Manual review of the last retro patch:** operator agrees keys/deltas look safe (prefer tiny moves on `epsilon`, share caps, credit weights).
6. **Deploy-verify after flip:** set `dry_run: false` in SoT → sync **both** `/opt/bluesky-bot/bot_config.json` and `/etc/bluesky-bot/bot_config.json` → SHA256 match → `systemctl restart bluesky-bot` → next retro either **applies** (`applied=true`, hypothesis `status=applied`) or cleanly **skips** with `skip_reason` (guard/safety) — no Traceback.

## Host checklist (copy/paste)

```bash
# On 192.168.2.6, cwd /opt/bluesky-bot
ls -lt reports/retro_*.json reports/what_we_learned_*.md 2>/dev/null | head
tail -n 5 reports/learning_hypotheses.jsonl 2>/dev/null
python3 -c "import json;print(json.load(open('learning_guard_state.json')))" 2>/dev/null
journalctl -u bluesky-bot --since '14 days ago' | grep -E 'LLM retro|learning:|Hypothesis|SafetyGovernor' | tail -n 40
```

## Rollback

1. Set `llm_retro.dry_run: true` in SoT.  
2. Sync both configs, restart (`deploy-verify`).  
3. If a bad patch already applied: restore allowlisted keys from `bot_config.json.bak` or wait for hypothesis `review_at` fail→rollback; or manually revert the keys in `learning_parameters`.

## Do not lift if

- Retro keeps proposing extreme `epsilon` / share caps every week  
- Followers shock / credit blocks are frequent  
- Config drift between `/opt` and SoT reappears after apply  
- Guard hard-blocks sync/retro repeatedly without a clear root cause  
- Hypotheses from dry_run era look unsafe even as “proposed”  
