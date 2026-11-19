from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from post_performance import (  # noqa: E402
    build_post_performance_report,
    checkpoint_for_delay,
    due_metric_checkpoint,
    record_metric_snapshot,
)

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def test_checkpoint_delays_are_explicit() -> None:
    assert checkpoint_for_delay(3600) == "1h"
    assert checkpoint_for_delay(21600) == "6h"
    assert checkpoint_for_delay(86400) == "24h"
    assert checkpoint_for_delay(604800) == "7d"
    assert checkpoint_for_delay(999) is None


def test_snapshots_are_idempotent_and_accept_real_zeroes() -> None:
    post = {
        "uri": "at://did:plc:test/app.bsky.feed.post/one",
        "timestamp": (NOW - timedelta(days=1)).isoformat(),
    }
    metrics = {"available": True, "likes": 0, "replies": 0, "reposts": 0}

    assert record_metric_snapshot(post, "24h", metrics, observed_at=NOW)
    assert post["likes"] == 0
    assert post["metric_snapshots"]["24h"]["late_by_seconds"] == 0
    assert not record_metric_snapshot(
        post,
        "24h",
        {"available": True, "likes": 99, "replies": 99, "reposts": 99},
        observed_at=NOW,
    )


def test_failed_api_response_does_not_create_a_zero_snapshot() -> None:
    post = {"timestamp": NOW.isoformat()}

    assert not record_metric_snapshot(
        post,
        "24h",
        {"available": False, "likes": 0, "replies": 0, "reposts": 0},
        observed_at=NOW,
    )
    assert "metric_snapshots" not in post


def test_catch_up_does_not_backfill_24h_with_seven_day_counters() -> None:
    post = {
        "uri": "at://did:plc:test/app.bsky.feed.post/one",
        "timestamp": (NOW - timedelta(days=8)).isoformat(),
    }
    assert due_metric_checkpoint(post, NOW) == "7d"
    post["metric_snapshots"] = {"7d": {"likes": 0, "replies": 0, "reposts": 0}}
    assert due_metric_checkpoint(post, NOW) is None

    recent = {**post, "metric_snapshots": {}, "timestamp": (NOW - timedelta(days=2)).isoformat()}
    assert due_metric_checkpoint(recent, NOW) == "24h"


def test_report_separates_maturity_coverage_and_content_value() -> None:
    posts = [
        {
            "uri": "at://one",
            "type": "news",
            "ab_format": "format_a",
            "strategy_key": "analysis",
            "timestamp": (NOW - timedelta(days=8)).isoformat(),
            "metric_snapshots": {
                "7d": {"likes": 5, "replies": 2, "reposts": 1}
            },
        },
        {
            "uri": "at://two",
            "type": "news",
            "ab_format": "format_b",
            "timestamp": (NOW - timedelta(days=8)).isoformat(),
        },
        {
            "uri": "at://three",
            "type": "news",
            "timestamp": (NOW - timedelta(days=1)).isoformat(),
        },
    ]

    report = build_post_performance_report(posts, now=NOW)

    assert report["posts_total"] == 3
    assert report["7d"]["matured_posts"] == 2
    assert report["7d"]["covered_posts"] == 1
    assert report["7d"]["coverage_ratio"] == 0.5
    assert report["7d"]["metrics"]["posts_with_reply_or_repost"] == 1
    assert report["by_format_7d"]["format_a"]["avg_replies"] == 2.0
    assert report["by_format_7d"]["format_a"]["reposts"] == 1
