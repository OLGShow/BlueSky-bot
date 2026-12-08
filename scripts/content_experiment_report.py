#!/usr/bin/env python3
"""Content format experiment report (W3.2).

Reads publication events JSONL, aggregates by format (format_a/format_b) and
strategy, compares with baseline, and emits a decision.

CLI:
  python scripts/content_experiment_report.py [--events PATH] [--out-dir PATH]
  python app/content_experiment_report.py [--events PATH] [--out-dir PATH]  # flat deploy

Env overrides:
  EVENTS_PATH   default /opt/bluesky-bot/reports/publication_events.jsonl
  REPORT_DIR    default <events_parent>/../reports or ./reports

Exit code: 0 always (report generation never fails the pipeline).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

# Baseline metrics (from production data, 24h)
BASELINE_REPLIES_PER_POST = 0.145
BASELINE_REPOSTS_PER_POST = 0.039
BASELINE_DISCUSSION_SHARE = 0.13  # ~13%

# Target metrics (24h)
TARGET_REPLIES_PER_POST = 0.25
TARGET_REPOSTS_PER_POST = 0.08
TARGET_DISCUSSION_SHARE = 0.25

# Minimum posts per format for a valid decision
MIN_POSTS_PER_FORMAT = 30

# Checkpoint delays (match post_performance.py)
CHECKPOINT_DELAYS = {
    "24h": 86_400,
    "7d": 604_800,
}

METRIC_FIELDS = ("likes", "replies", "reposts")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _post_timestamp(post: Mapping[str, Any]) -> Optional[datetime]:
    return _parse_ts(post.get("created_at") or post.get("timestamp"))


def _metrics_available(metrics: Mapping[str, Any]) -> bool:
    if not isinstance(metrics, Mapping) or metrics.get("available") is False:
        return False
    try:
        return all(int(metrics.get(field, 0)) >= 0 for field in METRIC_FIELDS)
    except (TypeError, ValueError):
        return False


def _counter_summary(posts: list[Mapping[str, Any]], checkpoint: str) -> dict[str, Any]:
    """Aggregate metric snapshots for a list of posts at a checkpoint."""
    snapshots = []
    for post in posts:
        all_snapshots = post.get("metric_snapshots")
        if not isinstance(all_snapshots, Mapping):
            continue
        snapshot = all_snapshots.get(checkpoint)
        if isinstance(snapshot, Mapping) and all(
            isinstance(snapshot.get(field), int) for field in METRIC_FIELDS
        ):
            snapshots.append(snapshot)

    if not snapshots:
        return {
            "posts": 0,
            "replies": 0,
            "reposts": 0,
            "likes": 0,
            "posts_with_replies": 0,
            "posts_with_reposts": 0,
            "posts_with_reply_or_repost": 0,
        }

    totals = {
        field: sum(int(snapshot[field]) for snapshot in snapshots)
        for field in METRIC_FIELDS
    }
    return {
        "posts": len(snapshots),
        **totals,
        "posts_with_replies": sum(snapshot["replies"] > 0 for snapshot in snapshots),
        "posts_with_reposts": sum(snapshot["reposts"] > 0 for snapshot in snapshots),
        "posts_with_reply_or_repost": sum(
            snapshot["replies"] > 0 or snapshot["reposts"] > 0 for snapshot in snapshots
        ),
    }


def _grouped_summary(
    posts: list[Mapping[str, Any]], checkpoint: str, field: str
) -> dict[str, Any]:
    """Group posts by a field (e.g., ab_format, strategy_key) and summarize."""
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for post in posts:
        snapshots = post.get("metric_snapshots")
        if isinstance(snapshots, Mapping) and checkpoint in snapshots:
            groups[str(post.get(field) or "unknown")].append(post)

    result = {}
    for key, group in sorted(groups.items()):
        summary = _counter_summary(group, checkpoint)
        count = summary["posts"]
        result[key] = {
            **summary,
            "avg_replies": round(summary["replies"] / count, 4) if count else None,
            "avg_reposts": round(summary["reposts"] / count, 4) if count else None,
            "avg_likes": round(summary["likes"] / count, 4) if count else None,
            "discussion_share": round(summary["posts_with_reply_or_repost"] / count, 4) if count else None,
        }
    return result


def _matured_posts(posts: list[Mapping[str, Any]], checkpoint: str, ref: datetime) -> list[Mapping[str, Any]]:
    """Filter posts that have reached the checkpoint age."""
    min_age = CHECKPOINT_DELAYS[checkpoint]
    matured = []
    for post in posts:
        created = _post_timestamp(post)
        if created is not None and (ref - created).total_seconds() >= min_age:
            matured.append(post)
    return matured


def _read_events(path: Path) -> list[dict[str, Any]]:
    """Read publication events from JSONL file."""
    events: list[dict[str, Any]] = []
    if not path.exists():
        return events
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        pass
    return events


def _merge_publication_history(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge ledger events by URI, preserving metric snapshots."""
    import copy

    merged: dict[str, dict[str, Any]] = {}

    def merge_post(post: Mapping[str, Any]) -> None:
        uri = str(post.get("uri") or "").strip()
        if not uri:
            return
        target = merged.setdefault(uri, {"uri": uri})
        old_snapshots = target.get("metric_snapshots")
        new_snapshots = post.get("metric_snapshots")
        target.update(copy.deepcopy(dict(post)))
        snapshots = dict(old_snapshots) if isinstance(old_snapshots, Mapping) else {}
        if isinstance(new_snapshots, Mapping):
            snapshots.update(copy.deepcopy(dict(new_snapshots)))
        if snapshots:
            target["metric_snapshots"] = snapshots

    for event in events:
        if event.get("type") in ("published", "backfill_post"):
            post = event.get("post")
            if isinstance(post, Mapping):
                merge_post(post)

    for event in events:
        if event.get("type") != "metric_snapshot":
            continue
        uri = str(event.get("uri") or "").strip()
        checkpoint = str(event.get("checkpoint") or "")
        snapshot = event.get("snapshot")
        if not uri or not checkpoint or not isinstance(snapshot, Mapping):
            continue
        post = merged.setdefault(uri, {"uri": uri})
        snapshots = post.setdefault("metric_snapshots", {})
        if not isinstance(snapshots, dict):
            snapshots = {}
            post["metric_snapshots"] = snapshots
        snapshots[checkpoint] = copy.deepcopy(dict(snapshot))

    return list(merged.values())


def _format_metrics_summary(
    summary: dict[str, Any],
    baseline_replies: float,
    baseline_reposts: float,
    baseline_discussion: float,
) -> dict[str, Any]:
    """Add derived metrics and baseline comparison to a format/strategy summary."""
    count = summary.get("posts", 0)
    out = dict(summary)
    if count > 0:
        out["replies_per_post"] = round(summary["replies"] / count, 4)
        out["reposts_per_post"] = round(summary["reposts"] / count, 4)
        out["likes_per_post"] = round(summary["likes"] / count, 4)
        out["discussion_share"] = round(summary["posts_with_reply_or_repost"] / count, 4)
        # Baseline deltas
        out["replies_delta_vs_baseline"] = round(out["replies_per_post"] - baseline_replies, 4)
        out["reposts_delta_vs_baseline"] = round(out["reposts_per_post"] - baseline_reposts, 4)
        out["discussion_delta_vs_baseline"] = round(out["discussion_share"] - baseline_discussion, 4)
        # Target achievement
        out["replies_meets_target"] = out["replies_per_post"] >= TARGET_REPLIES_PER_POST
        out["reposts_meets_target"] = out["reposts_per_post"] >= TARGET_REPOSTS_PER_POST
        out["discussion_meets_target"] = out["discussion_share"] >= TARGET_DISCUSSION_SHARE
    return out


def _decide_leader(
    format_a: dict[str, Any], format_b: dict[str, Any]
) -> tuple[str, str]:
    """Return (decision, reason) for the experiment leader."""
    a_posts = format_a.get("posts", 0)
    b_posts = format_b.get("posts", 0)

    if a_posts < MIN_POSTS_PER_FORMAT or b_posts < MIN_POSTS_PER_FORMAT:
        return "insufficient_data", (
            f"format_a posts={a_posts}, format_b posts={b_posts}; "
            f"minimum {MIN_POSTS_PER_FORMAT} per format required"
        )

    # Compare on 3 primary metrics at 24h
    metrics = ["replies_per_post", "reposts_per_post", "discussion_share"]
    a_wins = 0
    b_wins = 0
    for m in metrics:
        a_val = format_a.get(m)
        b_val = format_b.get(m)
        if a_val is not None and b_val is not None:
            if a_val > b_val:
                a_wins += 1
            elif b_val > a_val:
                b_wins += 1

    if a_wins >= 2:
        return "format_a_leading", f"format_a wins {a_wins}/3 metrics"
    if b_wins >= 2:
        return "format_b_leading", f"format_b wins {b_wins}/3 metrics"
    return "no_difference", f"format_a wins {a_wins}, format_b wins {b_wins} (no clear leader)"


def _build_report(
    events: list[dict[str, Any]], ref: datetime
) -> dict[str, Any]:
    """Build the full experiment report dict."""
    posts = _merge_publication_history(events)

    # Only original posts (not comments)
    originals = [
        p for p in posts
        if isinstance(p, Mapping) and p.get("uri") and p.get("type") != "comment"
    ]

    report: dict[str, Any] = {
        "generated_at": ref.isoformat(),
        "experiment": "content_format_ab",
        "formats": {
            "format_a": "practical_checklist",
            "format_b": "argued_opinion_plus_question",
        },
        "baseline_24h": {
            "replies_per_post": BASELINE_REPLIES_PER_POST,
            "reposts_per_post": BASELINE_REPOSTS_PER_POST,
            "discussion_share": BASELINE_DISCUSSION_SHARE,
        },
        "targets_24h": {
            "replies_per_post": TARGET_REPLIES_PER_POST,
            "reposts_per_post": TARGET_REPOSTS_PER_POST,
            "discussion_share": TARGET_DISCUSSION_SHARE,
        },
        "min_posts_per_format": MIN_POSTS_PER_FORMAT,
        "total_posts": len(originals),
    }

    # Per-checkpoint summaries
    for checkpoint in ("24h", "7d"):
        matured = _matured_posts(originals, checkpoint, ref)
        covered = _counter_summary(matured, checkpoint)["posts"]
        report[checkpoint] = {
            "matured_posts": len(matured),
            "covered_posts": covered,
            "coverage_ratio": round(covered / len(matured), 4) if matured else None,
        }

        # By format
        by_format = _grouped_summary(matured, checkpoint, "ab_format")
        report[f"by_format_{checkpoint}"] = {}
        for fmt in ("format_a", "format_b"):
            fmt_data = by_format.get(fmt, {"posts": 0})
            report[f"by_format_{checkpoint}"][fmt] = _format_metrics_summary(
                fmt_data,
                BASELINE_REPLIES_PER_POST,
                BASELINE_REPOSTS_PER_POST,
                BASELINE_DISCUSSION_SHARE,
            )

        # By strategy
        by_strategy = _grouped_summary(matured, checkpoint, "strategy_key")
        report[f"by_strategy_{checkpoint}"] = {}
        for strat, strat_data in by_strategy.items():
            report[f"by_strategy_{checkpoint}"][strat] = _format_metrics_summary(
                strat_data,
                BASELINE_REPLIES_PER_POST,
                BASELINE_REPOSTS_PER_POST,
                BASELINE_DISCUSSION_SHARE,
            )

    # Leader decision (based on 24h format metrics)
    fmt_a_24h = report.get("by_format_24h", {}).get("format_a", {"posts": 0})
    fmt_b_24h = report.get("by_format_24h", {}).get("format_b", {"posts": 0})
    decision, reason = _decide_leader(fmt_a_24h, fmt_b_24h)
    report["decision"] = decision
    report["decision_reason"] = reason

    return report


def _render_markdown(report: dict[str, Any]) -> str:
    """Render human-readable markdown report."""
    lines = []
    lines.append("# Content Format Experiment Report (W3.2)")
    lines.append("")
    lines.append(f"**Generated:** {report['generated_at']}")
    lines.append(f"**Experiment:** {report['experiment']}")
    lines.append(f"**Total posts analyzed:** {report['total_posts']}")
    lines.append("")

    # Formats
    lines.append("## Format Definitions")
    for key, desc in report["formats"].items():
        lines.append(f"- **{key}**: {desc}")
    lines.append("")

    # Baseline & Targets
    lines.append("## Baseline & Targets (24h)")
    lines.append("")
    lines.append("| Metric | Baseline | Target |")
    lines.append("|--------|----------|--------|")
    b = report["baseline_24h"]
    t = report["targets_24h"]
    lines.append(f"| Replies/post | {b['replies_per_post']:.3f} | {t['replies_per_post']:.2f} |")
    lines.append(f"| Reposts/post | {b['reposts_per_post']:.3f} | {t['reposts_per_post']:.2f} |")
    lines.append(f"| Discussion share | {b['discussion_share']:.1%} | {t['discussion_share']:.0%} |")
    lines.append("")

    # 24h Results
    lines.append("## 24h Results by Format")
    lines.append("")
    by_fmt_24h = report.get("by_format_24h", {})
    lines.append("| Format | Posts | Replies/post | Reposts/post | Likes/post | Discussion share |")
    lines.append("|--------|-------|--------------|--------------|------------|------------------|")
    for fmt in ("format_a", "format_b"):
        d = by_fmt_24h.get(fmt, {})
        posts = d.get("posts", 0)
        rp = d.get("replies_per_post", "—")
        rsp = d.get("reposts_per_post", "—")
        lp = d.get("likes_per_post", "—")
        ds = d.get("discussion_share", "—")
        lines.append(f"| {fmt} | {posts} | {rp} | {rsp} | {lp} | {ds} |")
    lines.append("")

    # 7d Results
    lines.append("## 7d Results by Format")
    lines.append("")
    by_fmt_7d = report.get("by_format_7d", {})
    lines.append("| Format | Posts | Replies/post | Reposts/post | Likes/post | Discussion share |")
    lines.append("|--------|-------|--------------|--------------|------------|------------------|")
    for fmt in ("format_a", "format_b"):
        d = by_fmt_7d.get(fmt, {})
        posts = d.get("posts", 0)
        rp = d.get("replies_per_post", "—")
        rsp = d.get("reposts_per_post", "—")
        lp = d.get("likes_per_post", "—")
        ds = d.get("discussion_share", "—")
        lines.append(f"| {fmt} | {posts} | {rp} | {rsp} | {lp} | {ds} |")
    lines.append("")

    # Decision
    lines.append("## Experiment Decision")
    lines.append("")
    decision = report["decision"]
    reason = report["decision_reason"]
    decision_labels = {
        "insufficient_data": "❌ Insufficient Data",
        "format_a_leading": "✅ Format A Leading",
        "format_b_leading": "✅ Format B Leading",
        "no_difference": "➖ No Significant Difference",
    }
    lines.append(f"**Result:** {decision_labels.get(decision, decision)}")
    lines.append(f"**Reason:** {reason}")
    lines.append("")

    # Strategy breakdown (24h)
    lines.append("## 24h Results by Strategy")
    lines.append("")
    by_strat_24h = report.get("by_strategy_24h", {})
    if by_strat_24h:
        lines.append("| Strategy | Posts | Replies/post | Reposts/post | Likes/post | Discussion share |")
        lines.append("|----------|-------|--------------|--------------|------------|------------------|")
        for strat, d in sorted(by_strat_24h.items()):
            posts = d.get("posts", 0)
            rp = d.get("replies_per_post", "—")
            rsp = d.get("reposts_per_post", "—")
            lp = d.get("likes_per_post", "—")
            ds = d.get("discussion_share", "—")
            lines.append(f"| {strat} | {posts} | {rp} | {rsp} | {lp} | {ds} |")
    else:
        lines.append("_No strategy data available_")
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--events",
        type=Path,
        default=Path(os.environ.get("EVENTS_PATH", "/opt/bluesky-bot/reports/publication_events.jsonl")),
        help="Path to publication_events.jsonl",
    )
    ap.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output directory for reports (default: <events_parent>/../reports or ./reports)",
    )
    args = ap.parse_args()

    events_path = args.events.resolve()
    if args.out_dir:
        out_dir = args.out_dir.resolve()
    else:
        # Default: sibling reports/ directory
        out_dir = (events_path.parent / "reports").resolve()

    out_dir.mkdir(parents=True, exist_ok=True)

    ref = _now()
    events = _read_events(events_path)
    report = _build_report(events, ref)

    # Write JSON
    json_path = out_dir / f"content_experiment_{ref.strftime('%Y-%m-%d')}.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, default=str)
    print(f"wrote {json_path}", flush=True)

    # Write Markdown
    md_path = out_dir / f"content_experiment_{ref.strftime('%Y-%m-%d')}.md"
    md_content = _render_markdown(report)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md_content)
    print(f"wrote {md_path}", flush=True)

    # Print decision summary
    print(f"\nDecision: {report['decision']} ({report['decision_reason']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())