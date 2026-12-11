#!/usr/bin/env python3
"""Daily results report for BlueSky-bot -> Telegram (W6, standalone).

Aggregates the reports the bot already writes (follower snapshots, follow
quality, content experiment, publication events, action ledger, health,
spend, learning guard) into one compact daily message and delivers it to
Telegram. Runs from cron; never imports, restarts or configures the bot.

Usage:
  python scripts/daily_results_report.py --dry-run
  python scripts/daily_results_report.py --date 2026-12-08
  python scripts/daily_results_report.py --date 2026-12-08 --force

Credentials: ``TELEGRAM_BOT_TOKEN`` / ``TELEGRAM_CHAT_ID``, with
``HEALTH_TELEGRAM_TOKEN`` / ``HEALTH_TELEGRAM_CHAT_ID`` as fallback (the
existing ``/etc/bluesky-bot/health_alert.env``). Never logged or printed.

Exit codes: 0 = sent / already sent / dry-run, 1 = send failed.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

DEFAULT_BOT_DIR = Path("/opt/bluesky-bot")
STATE_FILE = "daily_results_sent.json"
TELEGRAM_TEXT_LIMIT = 4000

TARGET_DISCUSSION_SHARE = 0.25
TARGET_FOLLOW_BACK_48H = 0.10
TARGET_FOLLOW_BACK_7D = 0.06

# Lower priority sections are dropped first when the message is too long.
_SECTION_PRIORITY = {
    "learning": 10,
    "actions": 20,
    "spend": 30,
    "insights": 40,
    "trends": 45,
    "health": 50,
    "content": 60,
    "audience": 70,
}


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------


def _load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _iter_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    try:
        handle = open(path, "r", encoding="utf-8")
    except OSError:
        return
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _parse_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # Bot-written timestamps (ledger, post records) are naive local time.
        parsed = parsed.astimezone(timezone.utc)
    return parsed.astimezone(timezone.utc)


def _num(value: Any) -> Optional[float]:
    try:
        if value is None or isinstance(value, bool):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> Optional[int]:
    number = _num(value)
    return None if number is None else int(number)


# ---------------------------------------------------------------------------
# Collectors (one per data source; missing source -> None fields)
# ---------------------------------------------------------------------------


def collect_audience(bot_dir: Path, day: date) -> dict[str, Any]:
    """Profile followers, 7-day growth and today's visible cohort delta."""
    out: dict[str, Any] = {
        "followers": None,
        "net": None,
        "new": None,
        "churned": None,
        "returned": None,
        "cohort_size": None,
        "growth_7d": None,
        "per_day_7d": None,
    }

    snapshots = ((_load_json(bot_dir / "learning_followers.json", {}) or {}).get("snapshots")) or []
    dated = []
    for entry in snapshots:
        ts = _parse_ts(entry.get("ts"))
        count = _int(entry.get("count"))
        if ts is not None and count is not None:
            dated.append((ts, count))
    dated.sort()
    ref = datetime.combine(day, time.max, tzinfo=timezone.utc)
    if dated:
        up_to = [entry for entry in dated if entry[0] <= ref]
        if up_to:
            out["followers"] = up_to[-1][1]
        week_ref = ref - timedelta(days=7)
        before_week = [entry for entry in dated if entry[0] <= week_ref]
        if up_to and before_week:
            growth = up_to[-1][1] - before_week[-1][1]
            out["growth_7d"] = growth
            out["per_day_7d"] = growth / 7

    daily = _load_json(bot_dir / "reports" / f"followers_daily_{day.isoformat()}.json", {}) or {}
    if isinstance(daily, Mapping):
        out["net"] = _int(daily.get("net"))
        out["cohort_size"] = _int(daily.get("curr_size"))
        out["new"] = _int(daily.get("new"))
        out["churned"] = _int(daily.get("churned"))
        out["returned"] = _int(daily.get("returned"))
    return out


def collect_follow(bot_dir: Path, day: date) -> dict[str, Any]:
    """Follow-back 48h/7d aggregated across sources from follow quality."""
    quality = _load_json(bot_dir / "reports" / f"follow_quality_{day.isoformat()}.json", {}) or {}
    rates = quality.get("follow_back_by_source_and_topic") or {}

    def overall(key: str) -> Optional[float]:
        matured = follow_back = 0
        for source in rates.values():
            stats = (source or {}).get(key) or {}
            matured += _int(stats.get("matured")) or 0
            follow_back += _int(stats.get("follow_back")) or 0
        return follow_back / matured if matured else None

    by_source: dict[str, Optional[float]] = {}
    for source, data in rates.items():
        stats = (data or {}).get("follow_back_48h") or {}
        matured = _int(stats.get("matured")) or 0
        follow_back = _int(stats.get("follow_back")) or 0
        by_source[str(source)] = (follow_back / matured) if matured else None

    return {
        "follow_back_48h": overall("follow_back_48h"),
        "follow_back_7d": overall("follow_back_7d"),
        "by_source_48h": by_source,
        "events_total": _int(quality.get("follow_events_total")),
        "counts_by_source": quality.get("counts_by_source") or {},
    }


def collect_content(bot_dir: Path, day: date) -> dict[str, Any]:
    """Posts published today plus the A/B format metrics from the experiment."""
    experiment = _load_json(bot_dir / "reports" / f"content_experiment_{day.isoformat()}.json", {}) or {}

    posts_today = 0
    formats_today: Counter[str] = Counter()
    for event in _iter_jsonl(bot_dir / "reports" / "publication_events.jsonl"):
        if event.get("type") != "published":
            continue
        ts = _parse_ts(event.get("ts") or event.get("recorded_at"))
        if ts is None or ts.date() != day:
            continue
        posts_today += 1
        fmt = (event.get("post") or {}).get("ab_format")
        if fmt:
            formats_today[str(fmt)] += 1

    by_format = experiment.get("by_format_24h") or {}
    formats: dict[str, Any] = {}
    for name, data in by_format.items():
        data = data or {}
        formats[str(name)] = {
            "posts": _int(data.get("posts")),
            "replies_per_post": _num(data.get("replies_per_post")),
            "reposts_per_post": _num(data.get("reposts_per_post")),
            "likes_per_post": _num(data.get("likes_per_post")),
            "discussion_share": _num(data.get("discussion_share")),
        }

    total_posts = sum((f.get("posts") or 0) for f in formats.values())
    overall: dict[str, Any] = {}
    if total_posts:
        overall = {
            "replies_per_post": sum(
                (f.get("replies_per_post") or 0) * (f.get("posts") or 0) for f in formats.values()
            )
            / total_posts,
            "reposts_per_post": sum(
                (f.get("reposts_per_post") or 0) * (f.get("posts") or 0) for f in formats.values()
            )
            / total_posts,
            "likes_per_post": sum(
                (f.get("likes_per_post") or 0) * (f.get("posts") or 0) for f in formats.values()
            )
            / total_posts,
            "discussion_share": sum(
                (f.get("discussion_share") or 0) * (f.get("posts") or 0)
                for f in formats.values()
            )
            / total_posts,
        }

    return {
        "posts_today": posts_today,
        "formats_today": dict(formats_today),
        "formats": formats,
        "overall_24h": overall,
        "decision": experiment.get("decision"),
        "covered_posts": _int((experiment.get("24h") or {}).get("covered_posts")),
        "matured_posts": _int((experiment.get("24h") or {}).get("matured_posts")),
    }


def collect_actions(bot_dir: Path, day: date) -> dict[str, int]:
    """Count like/follow/repost actions recorded for the day."""
    counts: Counter[str] = Counter()
    for row in _iter_jsonl(bot_dir / "action_ledger.jsonl"):
        ts = _parse_ts(row.get("ts"))
        if ts is None or ts.date() != day:
            continue
        key = str(row.get("key") or "")
        if key:
            counts[key.split(":", 1)[0]] += 1
    return dict(counts)


def collect_health(bot_dir: Path, day: date) -> dict[str, Any]:
    """Health report for the day, or the newest one available."""
    reports_dir = bot_dir / "reports"
    path = reports_dir / f"health_{day.isoformat()}.json"
    if not path.is_file():
        candidates = sorted(reports_dir.glob("health_*.json"))
        if not candidates:
            return {}
        path = candidates[-1]
    data = _load_json(path, {}) or {}
    checks = data.get("checks") or {}

    def details(name: str) -> Mapping[str, Any]:
        return ((checks.get(name) or {}).get("details")) or {}

    return {
        "overall": data.get("overall"),
        "heartbeat_min": _num(details("check_heartbeat").get("age_minutes")),
        "has_traceback": bool(details("check_logs").get("traceback")),
        "has_error": bool(details("check_logs").get("error")),
        "disk_free_pct": _num(details("check_disk").get("free_pct")),
        "memory_current": _int(details("check_memory").get("memory_current")),
    }


def collect_spend(bot_dir: Path, previous_spent: Optional[float] = None) -> dict[str, Any]:
    data = _load_json(bot_dir / "llm_spend.json", {}) or {}
    spent = _num(data.get("spent_usd"))
    return {
        "month": data.get("month"),
        "spent": spent,
        "cap": _num(data.get("cap_usd")),
        "calls": _int(data.get("calls")),
        "delta": (spent - previous_spent)
        if spent is not None and previous_spent is not None
        else None,
    }


def collect_learning(bot_dir: Path) -> dict[str, Any]:
    guard = _load_json(bot_dir / "learning_guard_state.json", {}) or {}
    metrics = guard.get("last_metrics") or guard.get("baseline") or {}
    state = _load_json(bot_dir / "learning_state.json", {}) or {}
    return {
        "mean_reward": _num(metrics.get("mean_reward")),
        "credit_mass": _num(metrics.get("credit_mass")),
        "top_arm_share": _num(metrics.get("top_arm_share")),
        "cycles": _int(state.get("cycle_count")),
    }


def collect_trends(bot_dir: Path) -> dict[str, Any]:
    """Latest «Актуальное» snapshot written by trends_monitor (optional)."""
    data = _load_json(bot_dir / "reports" / "trends_latest.json", {}) or {}
    items = data.get("items") or []
    changes = data.get("changes") or {}
    return {
        "topics": [
            str(item.get("display_name"))
            for item in items[:5]
            if isinstance(item, Mapping) and item.get("display_name")
        ],
        "new": [str(name) for name in (changes.get("new") or [])][:5],
        "updated": data.get("ts"),
    }


def collect_report(
    bot_dir: Path,
    day: date,
    *,
    previous_spent: Optional[float] = None,
) -> dict[str, Any]:
    report = {
        "date": day.isoformat(),
        "audience": collect_audience(bot_dir, day),
        "follow": collect_follow(bot_dir, day),
        "content": collect_content(bot_dir, day),
        "actions": collect_actions(bot_dir, day),
        "health": collect_health(bot_dir, day),
        "spend": collect_spend(bot_dir, previous_spent),
        "learning": collect_learning(bot_dir),
        "trends": collect_trends(bot_dir),
    }
    report["insights"] = build_insights(report)
    return report


# ---------------------------------------------------------------------------
# Insights
# ---------------------------------------------------------------------------


def build_insights(report: Mapping[str, Any]) -> list[str]:
    """Rule-based takeaways; at most three, most important first."""
    out: list[str] = []
    content = report.get("content") or {}
    follow = report.get("follow") or {}
    audience = report.get("audience") or {}
    health = report.get("health") or {}

    by_format = content.get("formats") or {}
    format_a = by_format.get("format_a") or {}
    format_b = by_format.get("format_b") or {}
    a_replies, b_replies = format_a.get("replies_per_post"), format_b.get("replies_per_post")
    if a_replies is not None and b_replies is not None:
        leader = "format_a" if a_replies >= b_replies else "format_b"
        out.append(f"{leader} лидирует по replies/post ({max(a_replies, b_replies):.2f})")

    overall = content.get("overall_24h") or {}
    discussion = overall.get("discussion_share")
    if discussion is not None and discussion < TARGET_DISCUSSION_SHARE:
        out.append(f"Обсуждение {discussion * 100:.0f}% ниже цели 25%")

    rate_48h = follow.get("follow_back_48h")
    if rate_48h is not None and rate_48h < TARGET_FOLLOW_BACK_48H:
        out.append(f"Follow-back 48ч {rate_48h * 100:.1f}% ниже цели 10%")

    net = audience.get("net")
    if isinstance(net, int) and net < 0:
        out.append(f"Отток за день: {net:+d} подписчиков")

    if health.get("overall") and health["overall"] != "OK":
        out.append(f"Здоровье: {health['overall']}")

    if not out:
        out.append("Данных пока мало для выводов")
    return out[:3]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _num_text(value: Optional[float], digits: int = 2) -> str:
    return "н/д" if value is None else f"{value:.{digits}f}"


def _pct_text(value: Optional[float], digits: int = 1) -> str:
    return "н/д" if value is None else f"{value * 100:.{digits}f}%"


def _section(title: str, lines: Iterable[str]) -> str:
    body = [line for line in lines if line]
    if not body:
        return ""
    return f"<b>{title}</b>\n" + "\n".join(body)


def render_message(report: Mapping[str, Any], *, limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    """Render the Telegram message; drop low-priority sections if too long."""
    day = html.escape(str(report.get("date") or ""))
    audience = report.get("audience") or {}
    follow = report.get("follow") or {}
    content = report.get("content") or {}
    actions = report.get("actions") or {}
    health = report.get("health") or {}
    spend = report.get("spend") or {}
    learning = report.get("learning") or {}
    trends = report.get("trends") or {}
    insights = report.get("insights") or []

    sections: list[tuple[str, int, str]] = []

    audience_lines = []
    if audience.get("followers") is not None:
        net = audience.get("net")
        net_txt = f" ({net:+d} за день)" if isinstance(net, int) else ""
        audience_lines.append(f"• Подписчики: {audience['followers']}{net_txt}")
    if audience.get("new") is not None or audience.get("churned") is not None:
        gross = (
            f"• За день: +{audience.get('new') or 0} новых · "
            f"−{audience.get('churned') or 0} отписавшихся"
        )
        if audience.get("returned"):
            gross += f" · {audience['returned']} вернулись"
        audience_lines.append(gross)
    if audience.get("growth_7d") is not None:
        per_day = audience.get("per_day_7d")
        suffix = f" ({per_day:.1f}/день)" if per_day is not None else ""
        audience_lines.append(f"• 7 дней: {audience['growth_7d']:+.0f}{suffix}")
    if audience.get("cohort_size") is not None:
        audience_lines.append(f"• Когорта (видимые): {audience['cohort_size']}")
    if follow.get("follow_back_48h") is not None or follow.get("follow_back_7d") is not None:
        audience_lines.append(
            f"• Follow-back: 48ч {_pct_text(follow.get('follow_back_48h'))} · "
            f"7д {_pct_text(follow.get('follow_back_7d'))}"
        )
    by_source = follow.get("by_source_48h") or {}
    source_parts = [
        f"{name} {rate * 100:.1f}%"
        for name, rate in sorted(by_source.items())
        if rate is not None
    ]
    if source_parts:
        audience_lines.append("• 48ч по источникам: " + " · ".join(source_parts))
    sections.append(("audience", _SECTION_PRIORITY["audience"], _section("👥 Аудитория", audience_lines)))

    content_lines = []
    if content.get("posts_today") is not None:
        formats_today = content.get("formats_today") or {}
        breakdown = " · ".join(f"{k.replace('format_', '').upper()} {v}" for k, v in sorted(formats_today.items()))
        content_lines.append(
            f"• Постов за день: {content['posts_today']}" + (f" ({breakdown})" if breakdown else "")
        )
    overall = content.get("overall_24h") or {}
    if overall:
        content_lines.append(
            f"• 24ч на пост: likes {_num_text(overall.get('likes_per_post'))} · "
            f"replies {_num_text(overall.get('replies_per_post'))} · "
            f"reposts {_num_text(overall.get('reposts_per_post'))}"
        )
    for name in ("format_a", "format_b"):
        fmt = (content.get("formats") or {}).get(name)
        if fmt and fmt.get("posts"):
            content_lines.append(
                f"• {name.replace('format_', 'Формат ').upper()}: replies {_num_text(fmt.get('replies_per_post'))} · "
                f"reposts {_num_text(fmt.get('reposts_per_post'))} · обсуждение {_pct_text(fmt.get('discussion_share'), 0)}"
            )
    if content.get("decision"):
        content_lines.append(f"• Решение: {html.escape(str(content['decision']))}")
    sections.append(("content", _SECTION_PRIORITY["content"], _section("📝 Контент (24ч)", content_lines)))

    trend_lines = []
    if trends.get("topics"):
        trend_lines.append("• " + " · ".join(trends["topics"]))
    if trends.get("new"):
        trend_lines.append("🆕 " + ", ".join(trends["new"]))
    sections.append(("trends", _SECTION_PRIORITY["trends"], _section("🔥 Актуальное", trend_lines)))

    action_lines = []
    if actions:
        labels = {"like": "лайков", "repost": "репостов", "follow": "follow", "reply": "комментов"}
        parts = [f"{labels.get(k, k)} {v}" for k, v in sorted(actions.items())]
        action_lines.append("• " + " · ".join(parts))
    sections.append(("actions", _SECTION_PRIORITY["actions"], _section("🎯 Действия", action_lines)))

    health_lines = []
    if health.get("overall"):
        health_lines.append(f"• Overall {html.escape(str(health['overall']))} · heartbeat {_num_text(health.get('heartbeat_min'), 1)} мин")
        errors = "Traceback" if health.get("has_traceback") else ("ERROR" if health.get("has_error") else "нет")
        memory = health.get("memory_current")
        memory_txt = f"{memory / 1_048_576:.0f} МБ" if memory else "н/д"
        health_lines.append(
            f"• Ошибки: {errors} · диск {_num_text(health.get('disk_free_pct'), 1)}% · "
            f"память {memory_txt}"
        )
    sections.append(("health", _SECTION_PRIORITY["health"], _section("🩺 Здоровье", health_lines)))

    spend_lines = []
    if spend.get("spent") is not None:
        delta = spend.get("delta")
        delta_txt = f" · +${delta:.2f} за день" if delta is not None and delta >= 0 else ""
        spend_lines.append(
            f"• OpenRouter: ${spend['spent']:.2f} из ${spend.get('cap') or 0:.2f} за {spend.get('month') or '?'} "
            f"({spend.get('calls') or 0} вызовов){delta_txt}"
        )
    sections.append(("spend", _SECTION_PRIORITY["spend"], _section("💰 Траты", spend_lines)))

    learning_lines = []
    if learning.get("mean_reward") is not None:
        learning_lines.append(
            f"• mean_reward {_num_text(learning.get('mean_reward'), 3)} · credit {_num_text(learning.get('credit_mass'), 1)} · "
            f"top arm {_pct_text(learning.get('top_arm_share'))}"
            + (f" · циклов {learning['cycles']}" if learning.get("cycles") is not None else "")
        )
    sections.append(("learning", _SECTION_PRIORITY["learning"], _section("🧠 Обучение", learning_lines)))

    insight_lines = [f"• {html.escape(str(item))}" for item in insights]
    sections.append(("insights", _SECTION_PRIORITY["insights"], _section("💡 Выводы", insight_lines)))

    header = f"📊 <b>Результаты за {day}</b>"
    active = [section for section in sections if section[2]]
    while True:
        text = header + "\n\n" + "\n\n".join(section[2] for section in active)
        if len(text) <= limit or not active:
            break
        lowest = min(active, key=lambda section: section[1])
        active.remove(lowest)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


# ---------------------------------------------------------------------------
# State and delivery
# ---------------------------------------------------------------------------


def load_state(path: Path) -> dict[str, Any]:
    data = _load_json(path, {})
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(state), indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def previous_spend(state: Mapping[str, Any], day: date) -> Optional[float]:
    """Spend recorded by the most recent report before ``day``."""
    best_key: Optional[str] = None
    for key, value in state.items():
        try:
            key_day = date.fromisoformat(str(key))
        except ValueError:
            continue
        if key_day >= day:
            continue
        if best_key is None or key_day > date.fromisoformat(best_key):
            best_key = str(key)
    if best_key is None:
        return None
    return _num((state.get(best_key) or {}).get("spent_usd"))


def send_telegram(
    text: str,
    token: str,
    chat_id: str,
    *,
    timeout: int = 20,
) -> Optional[int]:
    """Send one HTML message; return Telegram message_id."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")
    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(str(body.get("description") or "telegram error"))
    return _int((body.get("result") or {}).get("message_id"))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _default_day() -> date:
    return datetime.now(timezone.utc).date() - timedelta(days=1)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Daily BlueSky-bot results report to Telegram.")
    parser.add_argument("--date", help="report day YYYY-MM-DD (default: yesterday UTC)")
    parser.add_argument("--bot-dir", type=Path, default=None, help="bot directory (default: BOT_DIR or /opt/bluesky-bot)")
    parser.add_argument("--out-dir", type=Path, default=None, help="report directory (default: <bot-dir>/reports)")
    parser.add_argument("--chat-id", default=None, help="Telegram chat id override")
    parser.add_argument("--dry-run", action="store_true", help="print the message, do not send")
    parser.add_argument("--force", action="store_true", help="send again even if the day was already sent")
    args = parser.parse_args(argv)

    day = date.fromisoformat(args.date) if args.date else _default_day()
    bot_dir = Path(args.bot_dir or os.environ.get("BOT_DIR") or DEFAULT_BOT_DIR)
    out_dir = Path(args.out_dir) if args.out_dir else bot_dir / "reports"
    state_path = out_dir / STATE_FILE

    state = load_state(state_path)
    if day.isoformat() in state and not args.force and not args.dry_run:
        print(f"already sent for {day}")
        return 0

    report = collect_report(bot_dir, day, previous_spent=previous_spend(state, day))
    text = render_message(report)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"daily_results_{day.isoformat()}.md").write_text(text + "\n", encoding="utf-8")
    print(text)

    if args.dry_run:
        return 0

    token = os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("HEALTH_TELEGRAM_TOKEN")
    chat_id = (
        args.chat_id
        or os.environ.get("TELEGRAM_CHAT_ID")
        or os.environ.get("HEALTH_TELEGRAM_CHAT_ID")
    )
    if not token or not chat_id:
        print("ERROR: TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set", file=sys.stderr)
        return 1

    try:
        message_id = send_telegram(text, token, str(chat_id))
    except Exception as exc:  # network/API failures must not crash cron silently
        print(f"ERROR: telegram send failed: {exc}", file=sys.stderr)
        return 1

    state[day.isoformat()] = {
        "message_id": message_id,
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "spent_usd": (report.get("spend") or {}).get("spent"),
    }
    save_state(state_path, state)
    print(f"sent message_id={message_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
