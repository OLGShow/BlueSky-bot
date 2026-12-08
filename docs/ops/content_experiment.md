# Content Format Experiment Protocol (W3.2)

## Overview
14-day A/B experiment comparing two content formats to increase discussion metrics (replies, reposts) without changing posting frequency, follow limits, or quality gates.

## Format Definitions

| Format | Key | Description | Prompt Suffix |
|--------|-----|-------------|---------------|
| **Practical Checklist** | `format_a` | 3 distinct observations + actionable takeaway | "Format: exactly 3 concise bullet points with distinct observations, then one line 'Takeaway:' with a useful conclusion. Do not add a question or call to action unless it is necessary." |
| **Argued Opinion + Question** | `format_b` | Short argument with concrete labeled example + implicit invitation | "Format: one short paragraph (2-3 sentences) making a clear argument with a concrete, clearly labeled example. Do not force a question, generic hashtag list, or call to action." |

## Metrics

### Per-Post Metrics (collected at 24h and 7d checkpoints)
- `replies` — count of replies
- `reposts` — count of reposts
- `likes` — count of likes
- `discussion_flag` — boolean: `replies > 0 or reposts > 0`

### Aggregated Metrics (per format)
| Metric | Formula | Baseline (24h) | Target (24h) |
|--------|---------|----------------|--------------|
| Replies per post | `sum(replies) / n_posts` | 0.145 | ≥ 0.25 |
| Reposts per post | `sum(reposts) / n_posts` | 0.039 | ≥ 0.08 |
| Discussion share | `count(discussion_flag) / n_posts` | ~13% | ≥ 25% |

*Baseline derived from production data (format_a avg_er_24h=0.8608, format_b=0.5378; format_a 1121 impressions, format_b 357).*

## Experiment Parameters

| Parameter | Value | Notes |
|-----------|-------|-------|
| Duration | 14 calendar days | Fixed; no early peeking for leader decision |
| Minimum posts per format | 30 | Required for statistical decision |
| Posting frequency | 5 posts/day | **Immutable** (bot_config.json: `bluesky_limits.max_posts_per_day`) |
| Follow limits | As configured | **Immutable** (`follow_strategy` block) |
| Quality gates | As configured | **Immutable** (`quality_gate_settings` block) |
| Format selection | PolicyLearner (Thompson sampling) | `format_learning.enabled=true` in bot_config.json |
| Engagement learning | Disabled | `engagement_learning.enabled=false` |

## Stopping Rule
The experiment runs for **exactly 14 days**. No early stopping for efficacy or futility.

If at day 14 either format has < 30 posts, the result is **insufficient_data** regardless of observed metrics.

## Leader Selection Rule (after 14 days, with ≥ 30 posts per format)

1. Compute 24h metrics for each format (matured posts only).
2. A format **leads** if it beats the other on **at least 2 of 3** primary metrics:
   - Replies per post
   - Reposts per post
   - Discussion share
3. If neither leads on ≥ 2 metrics → **no_difference**.
4. If one format has < 30 posts → **insufficient_data**.

## Forbidden Changes During Experiment
The following must remain constant for the full 14 days:
- `bluesky_limits.max_posts_per_day` (5/day)
- `bluesky_limits.post_interval_minutes`
- `follow_strategy.*` (all follow limits and criteria)
- `quality_gate_settings.*` (all quality thresholds)
- `llm_retro.dry_run` (must remain `true`)
- `learning_parameters.*` (except `format_learning` arm selection which is the independent variable)
- `format_learning.epsilon` (exploration rate)
- Any bot restart that resets format bandit state

## Reporting
Run `scripts/content_experiment_report.py` (or `python3 app/content_experiment_report.py` on flat deploy) to generate:
- `reports/content_experiment_YYYY-MM-DD.json` — full machine-readable data
- `reports/content_experiment_YYYY-MM-DD.md` — human-readable summary

### Report Contents
- Experiment metadata (start, end, duration, formats)
- Per-format aggregated metrics at 24h and 7d
- Baseline comparison table
- Leader decision: `insufficient_data` | `format_a_leading` | `format_b_leading` | `no_difference`
- Per-strategy breakdown (optional)

## Manual Run on Production
```bash
cd /opt/bluesky-bot
python3 app/content_experiment_report.py \
  --events /opt/bluesky-bot/reports/publication_events.jsonl \
  --out-dir /opt/bluesky-bot/reports
```

## CI / Automated Use
```bash
python -m pytest tests/test_content_experiment_report.py -v
```

## Appendix: Format Implementation Details
The formats are defined in `app/growth_engine.py::AB_FORMATS` and selected by `PolicyLearner` (Thompson sampling) via `learning_orchestrator`. The chosen `ab_format` is attached to each published post and recorded in `publication_events.jsonl`.