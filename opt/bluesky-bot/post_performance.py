"""Durable, explicitly timed engagement snapshots for original posts."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Mapping, MutableMapping, Optional

CHECKPOINT_DELAYS = {
    "1h": 3_600,
    "6h": 21_600,
    "24h": 86_400,
    "7d": 604_800,
}
METRIC_FIELDS = ("likes", "replies", "reposts")


def parse_timestamp(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def post_timestamp(post: Mapping[str, Any]) -> Optional[datetime]:
    return parse_timestamp(post.get("created_at") or post.get("timestamp"))


def checkpoint_for_delay(delay: int) -> Optional[str]:
    return next(
        (name for name, seconds in CHECKPOINT_DELAYS.items() if int(delay) == seconds),
        None,
    )


def metrics_available(metrics: Mapping[str, Any]) -> bool:
    if not isinstance(metrics, Mapping) or metrics.get("available") is False:
        return False
    try:
        return all(int(metrics.get(field, 0)) >= 0 for field in METRIC_FIELDS)
    except (TypeError, ValueError):
        return False


def record_metric_snapshot(
    post: MutableMapping[str, Any],
    checkpoint: str,
    metrics: Mapping[str, Any],
    *,
    observed_at: Optional[datetime] = None,
) -> bool:
    if checkpoint not in CHECKPOINT_DELAYS or not metrics_available(metrics):
        return False
    snapshots = post.setdefault("metric_snapshots", {})
    if not isinstance(snapshots, dict):
        snapshots = {}
        post["metric_snapshots"] = snapshots
    if checkpoint in snapshots:
        return False
    observed = observed_at or datetime.now(timezone.utc)
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    observed = observed.astimezone(timezone.utc)
    snapshot: dict[str, Any] = {"observed_at": observed.isoformat()}
    for field in METRIC_FIELDS:
        snapshot[field] = int(metrics.get(field, 0))
    created = post_timestamp(post)
    if created is not None:
        age = max(0, int((observed - created).total_seconds()))
        snapshot["age_seconds"] = age
        snapshot["late_by_seconds"] = max(0, age - CHECKPOINT_DELAYS[checkpoint])
    snapshots[checkpoint] = snapshot
    for field in METRIC_FIELDS:
        post[field] = snapshot[field]
    post["metrics_updated"] = snapshot["observed_at"]
    return True


def due_metric_checkpoint(
    post: Mapping[str, Any], now: Optional[datetime] = None
) -> Optional[str]:
    if not post.get("uri") or post.get("type") == "comment":
        return None
    created = post_timestamp(post)
    if created is None:
        return None
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    age = (ref.astimezone(timezone.utc) - created).total_seconds()
    snapshots = post.get("metric_snapshots")
    if not isinstance(snapshots, Mapping):
        snapshots = {}
    if age >= CHECKPOINT_DELAYS["7d"]:
        return "7d" if "7d" not in snapshots else None
    if age >= CHECKPOINT_DELAYS["24h"]:
        return "24h" if "24h" not in snapshots else None
    return None


def _counter_summary(
    posts: list[Mapping[str, Any]], checkpoint: str
) -> dict[str, Any]:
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
            snapshot["replies"] > 0 or snapshot["reposts"] > 0
            for snapshot in snapshots
        ),
    }


def _grouped_summary(
    posts: list[Mapping[str, Any]], checkpoint: str, field: str
) -> dict[str, Any]:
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
        }
    return result


def build_post_performance_report(
    posts: list[Mapping[str, Any]], *, now: Optional[datetime] = None
) -> dict[str, Any]:
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    ref = ref.astimezone(timezone.utc)
    originals = [
        post
        for post in posts
        if isinstance(post, Mapping) and post.get("uri") and post.get("type") != "comment"
    ]
    result: dict[str, Any] = {
        "generated_at": ref.isoformat(),
        "posts_total": len(originals),
        "attribution": "aggregate engagement only; not unique users or follower attribution",
    }
    for checkpoint in ("24h", "7d"):
        minimum_age = CHECKPOINT_DELAYS[checkpoint]
        matured = []
        for post in originals:
            created = post_timestamp(post)
            if created is not None and (ref - created).total_seconds() >= minimum_age:
                matured.append(post)
        covered = _counter_summary(matured, checkpoint)["posts"]
        result[checkpoint] = {
            "matured_posts": len(matured),
            "covered_posts": covered,
            "coverage_ratio": round(covered / len(matured), 4) if matured else None,
            "metrics": _counter_summary(matured, checkpoint),
        }
    result["by_format_7d"] = _grouped_summary(originals, "7d", "ab_format")
    result["by_strategy_7d"] = _grouped_summary(originals, "7d", "strategy_key")
    return result
