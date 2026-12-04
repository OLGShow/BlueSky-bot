#!/usr/bin/env python3
"""Build a bounded growth report without changing bot runtime behavior.

The CLI interprets naive bot.log timestamps in the host's local timezone by default.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if APP_DIR.is_dir() and str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from follow_outcomes import FollowOutcomeTracker  # noqa: E402
from publication_history import (  # noqa: E402
    DEFAULT_PATH as PUBLICATION_HISTORY_PATH,
    merge_publication_history,
    read_publication_events,
)

LOG_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[,.]\d{1,6})?"
    r"(?:Z|[+-]\d{2}:?\d{2})?)\s"
)
SESSION_STATS_RE = re.compile(r"Статистика сессии: (\{.*\})")
LOG_COUNTERS = (
    "posts_created",
    "likes_given",
    "follows_made",
    "errors",
)


def _parse_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _log_ts(line: str, naive_timezone: tzinfo) -> Optional[datetime]:
    match = LOG_TS_RE.match(line)
    if not match:
        return None
    try:
        parsed = datetime.fromisoformat(
            match.group(1).replace(",", ".").replace("Z", "+00:00")
        )
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=naive_timezone)
    return parsed.astimezone(timezone.utc)


def _resolve_log_timezone(value: str) -> tzinfo:
    if value.lower() == "local":
        return datetime.now().astimezone().tzinfo or timezone.utc
    if value.upper() == "UTC":
        return timezone.utc
    return ZoneInfo(value)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _empty_log_metrics() -> dict[str, int]:
    return {
        "lines": 0,
        "lines_without_own_timestamp": 0,
        "sessions": 0,
        "posts": 0,
        "likes": 0,
        "follows": 0,
        "errors": 0,
        "session_stats_unparsed": 0,
        "podpisor_sdelano_sum": 0,
        "follow_pass_done_lines": 0,
        "traceback_count": 0,
        "error_log_lines": 0,
        "http_429_approx": 0,
    }


def _parse_session_stats(line: str) -> tuple[bool, Optional[dict[str, int]]]:
    match = SESSION_STATS_RE.search(line)
    if not match:
        return False, None
    try:
        payload = ast.literal_eval(match.group(1))
        if not isinstance(payload, dict):
            raise ValueError("session stats are not a dict")
        counters = {source: int(payload.get(source, 0)) for source in LOG_COUNTERS}
    except (SyntaxError, TypeError, ValueError):
        return True, None
    return True, counters


def _count_log_line(
    metrics: dict[str, int],
    line: str,
    *,
    stats_present: bool,
    stats_delta: Optional[Mapping[str, int]],
    session_started: bool,
) -> None:
    metrics["lines"] += 1
    metrics["podpisor_sdelano_sum"] += sum(
        int(value) for value in re.findall(r"Подписок сделано: (\d+)", line)
    )
    metrics["follow_pass_done_lines"] += int("Follow pass done:" in line)
    metrics["traceback_count"] += int("Traceback" in line)
    metrics["error_log_lines"] += int(" - ERROR - " in line)
    metrics["http_429_approx"] += len(re.findall(r"\b429\b", line))
    if not stats_present:
        return
    if stats_delta is None:
        metrics["session_stats_unparsed"] += 1
        return
    metrics["sessions"] += int(session_started)
    for target, source in zip(
        ("posts", "likes", "follows", "errors"), LOG_COUNTERS, strict=True
    ):
        metrics[target] += stats_delta[source]


def _session_summary(metrics: Mapping[str, int]) -> dict[str, Any]:
    return {
        "sessions": metrics["sessions"],
        "posts": metrics["posts"],
        "likes": metrics["likes"],
        "follows": metrics["follows"],
        "errors": metrics["errors"],
        "like_per_follow": round(metrics["likes"] / max(metrics["follows"], 1), 2),
    }


def _collect_logs(
    cwd: Path, start: datetime, end: datetime, log_timezone: tzinfo
) -> dict[str, Any]:
    window = _empty_log_metrics()
    all_logs = _empty_log_metrics()
    paths = [
        path
        for path in cwd.glob("bot.log*")
        if path.is_file() and re.fullmatch(r"bot\.log(?:\.\d+)?", path.name)
    ]
    paths.sort(
        key=lambda path: (
            int(path.name.rsplit(".", 1)[1]) if path.name != "bot.log" else -1
        ),
        reverse=True,
    )
    previous_counters: Optional[dict[str, int]] = None
    for path in paths:
        current_ts: Optional[datetime] = None
        try:
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if "Single-instance lock acquired (PID" in line:
                    previous_counters = None
                own_ts = _log_ts(line, log_timezone)
                if own_ts is not None:
                    current_ts = own_ts
                stats_present, counters = _parse_session_stats(line)
                stats_delta = None
                session_started = False
                if counters is not None:
                    session_started = previous_counters is None or any(
                        counters[source] < previous_counters[source]
                        for source in LOG_COUNTERS
                    )
                    if session_started:
                        stats_delta = counters
                    else:
                        stats_delta = {
                            source: counters[source] - previous_counters[source]
                            for source in LOG_COUNTERS
                        }
                    previous_counters = counters
                _count_log_line(
                    all_logs,
                    line,
                    stats_present=stats_present,
                    stats_delta=stats_delta,
                    session_started=session_started,
                )
                if own_ts is None:
                    all_logs["lines_without_own_timestamp"] += 1
                if current_ts is None or not start <= current_ts <= end:
                    continue
                _count_log_line(
                    window,
                    line,
                    stats_present=stats_present,
                    stats_delta=stats_delta,
                    session_started=session_started,
                )
                if own_ts is None:
                    window["lines_without_own_timestamp"] += 1
    offset = end.astimezone(log_timezone).utcoffset()
    return {
        "log_files": [path.name for path in paths],
        "log_timezone_for_naive_timestamps": str(log_timezone),
        "log_naive_utc_offset_hours": offset.total_seconds() / 3600 if offset else 0.0,
        "session_stats_basis": (
            "counter deltas between records; the first observed record per process "
            "is counted in full"
        ),
        "session_stats_7d": _session_summary(window),
        "session_stats_all_logs": _session_summary(all_logs),
        "log_metrics_7d": window,
        "log_metrics_all_logs": all_logs,
    }


def _followers_report(raw: Any, start: datetime, end: datetime) -> dict[str, Any]:
    snapshots = raw.get("snapshots") if isinstance(raw, Mapping) else []
    parsed = []
    for snapshot in snapshots if isinstance(snapshots, list) else []:
        if not isinstance(snapshot, Mapping):
            continue
        ts = _parse_ts(snapshot.get("ts"))
        try:
            count = int(snapshot.get("count"))
        except (TypeError, ValueError):
            continue
        if ts is not None:
            parsed.append((ts, count, dict(snapshot)))
    parsed.sort(key=lambda item: item[0])
    by_day: dict[str, int] = {}
    for ts, count, _snapshot in parsed:
        by_day[ts.date().isoformat()] = count
    out: dict[str, Any] = {
        "followers_by_day": dict(sorted(by_day.items())),
        "followers_delta_7d": None,
    }
    if not parsed:
        return out
    out["followers_first"] = parsed[0][2]
    out["followers_last"] = parsed[-1][2]
    out["followers_delta_all"] = parsed[-1][1] - parsed[0][1]
    eligible_end = [item for item in parsed if item[0] <= end]
    before_start = [item for item in eligible_end if item[0] <= start]
    after_start = [item for item in eligible_end if item[0] >= start]
    first = before_start[-1] if before_start else (after_start[0] if after_start else None)
    last = eligible_end[-1] if eligible_end else None
    if first is not None and last is not None:
        out["followers_delta_7d"] = last[1] - first[1]
        out["followers_7d_span"] = [
            first[0].date().isoformat(),
            last[0].date().isoformat(),
            first[1],
            last[1],
        ]
        out["followers_window"] = {
            "start": first[2],
            "end": last[2],
            "span_days": round((last[0] - first[0]).total_seconds() / 86400, 4),
            "uses_snapshot_before_window": bool(before_start),
        }
    return out


def _decisions_report(path: Path, start: datetime, end: datetime) -> dict[str, Any]:
    by_day: Counter[str] = Counter()
    domains: Counter[str] = Counter()
    actions: Counter[str] = Counter()
    total = window_n = invalid_ts = 0
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        ts = _parse_ts(payload.get("ts"))
        if ts is None:
            invalid_ts += 1
            continue
        total += 1
        if not start <= ts <= end:
            continue
        window_n += 1
        by_day[ts.date().isoformat()] += 1
        domains[str(payload.get("domain") or "?")] += 1
        actions[str(payload.get("action") or "?")] += 1
    return {
        "agent_decisions_total": total,
        "agent_decisions_7d": window_n,
        "agent_decisions_without_valid_ts": invalid_ts,
        "decisions_by_day_7d": dict(sorted(by_day.items())),
        "domains_7d": dict(domains),
        "actions_7d": dict(actions),
    }


def _cohort_report(raw: Any, followers: Mapping[str, Any]) -> dict[str, Any]:
    history = raw.get("history") if isinstance(raw, Mapping) else []
    latest = history[-1] if isinstance(history, list) and history else {}
    if not isinstance(latest, Mapping):
        latest = {}
    curr_size = latest.get("curr_size")
    last_followers = followers.get("followers_last")
    profile_count = last_followers.get("count") if isinstance(last_followers, Mapping) else None
    difference = None
    ratio = None
    matches = None
    if isinstance(curr_size, int) and isinstance(profile_count, int):
        difference = profile_count - curr_size
        matches = difference == 0
        if profile_count > 0:
            ratio = round(curr_size / profile_count, 4)
    complete = bool(latest.get("complete", True)) if latest else None
    return {
        "updated_at": raw.get("updated_at") if isinstance(raw, Mapping) else None,
        "latest_ts": latest.get("ts"),
        "latest_complete": complete,
        "curr_size": curr_size,
        "profile_count": profile_count,
        "count_difference": difference,
        "coverage_ratio": ratio,
        "coverage_matches_profile": matches,
        "usable_for_retention": bool(complete and matches),
    }


def collect(
    cwd: Path,
    *,
    now: Optional[datetime] = None,
    window_days: int = 7,
    log_timezone: tzinfo = timezone.utc,
) -> dict[str, Any]:
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    ref = ref.astimezone(timezone.utc)
    days = max(1, int(window_days))
    start = ref - timedelta(days=days)
    out: dict[str, Any] = {
        "generated_at": ref.isoformat(),
        "cwd": str(cwd),
        "window_days": days,
        "window_start": start.isoformat(),
        "window_end": ref.isoformat(),
    }
    followers = _followers_report(
        _read_json(cwd / "learning_followers.json", {}), start, ref
    )
    out.update(followers)
    out.update(_collect_logs(cwd, start, ref, log_timezone))
    from post_performance import build_post_performance_report

    memory = _read_json(cwd / "bot_memory.json", {})
    memory_posts = memory.get("successful_posts") if isinstance(memory, Mapping) else []
    history_events = read_publication_events(cwd / PUBLICATION_HISTORY_PATH)
    merged_posts = merge_publication_history(
        memory_posts if isinstance(memory_posts, list) else [], history_events
    )
    out["post_performance"] = build_post_performance_report(merged_posts, now=ref)
    published_uris = {
        str(event.get("uri"))
        for event in history_events
        if event.get("type") == "published"
        and event.get("uri")
        and (ts := _parse_ts(event.get("ts"))) is not None
        and start <= ts <= ref
    }
    session_posts = int(out["session_stats_7d"]["posts"])
    out["publication_stats_7d"] = {
        "posts": len(published_uris),
        "basis": "unique URIs from confirmed published events; excludes backfill_post",
        "history_available": bool(history_events),
    }
    out["post_counter_discrepancy_7d"] = {
        "session_minus_publications": session_posts - len(published_uris),
        "matches": session_posts == len(published_uris),
        "note": "session counters and confirmed publication events are independent sources",
    }
    out.update(_decisions_report(cwd / "reports" / "agent_decisions.jsonl", start, ref))

    cfg = _read_json(cwd / "bot_config.json", {})
    if isinstance(cfg, Mapping):
        out["follow_strategy"] = cfg.get("follow_strategy")
        out["llm_retro_dry_run"] = (cfg.get("llm_retro") or {}).get("dry_run")
        out["engagement_mode"] = cfg.get("engagement_mode")
    outcomes_path = cwd / "follow_outcomes.json"
    if outcomes_path.exists():
        out["follow_outcomes"] = FollowOutcomeTracker(str(outcomes_path)).report(now=ref)
    cohort_path = cwd / "learning_followers_cohort.json"
    if cohort_path.exists():
        out["follower_cohort"] = _cohort_report(
            _read_json(cohort_path, {}), followers
        )
    if "follow_outcomes" in out:
        cohort = out.get("follower_cohort") or {}
        out["follow_outcomes"]["cohort_coverage_available"] = bool(cohort)
        out["follow_outcomes"]["usable_for_retention"] = bool(
            cohort.get("usable_for_retention")
        )
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--path", type=Path, default=Path("."))
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument(
        "--log-timezone",
        default="local",
        help="timezone for naive bot.log timestamps (default: local; e.g. UTC)",
    )
    args = ap.parse_args()
    data = collect(
        args.path.resolve(), log_timezone=_resolve_log_timezone(args.log_timezone)
    )
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
        print(f"wrote {args.out}", flush=True)
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
