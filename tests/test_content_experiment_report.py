#!/usr/bin/env python3
"""Tests for content_experiment_report.py (W3.2)."""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from content_experiment_report import (  # noqa: E402
    BASELINE_DISCUSSION_SHARE,
    BASELINE_REPLIES_PER_POST,
    BASELINE_REPOSTS_PER_POST,
    MIN_POSTS_PER_FORMAT,
    _build_report,
    _merge_publication_history,
    _read_events,
    main,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _post(
    uri: str,
    ab_format: str,
    strategy_key: str,
    hours_ago: float,
    replies: int = 0,
    reposts: int = 0,
    likes: int = 0,
) -> dict:
    """Create a post event with metric snapshot at 24h checkpoint."""
    created = _utc_now() - timedelta(hours=hours_ago)
    observed = created + timedelta(hours=25)  # past 24h checkpoint
    return {
        "type": "published",
        "uri": uri,
        "post": {
            "uri": uri,
            "ab_format": ab_format,
            "strategy_key": strategy_key,
            "created_at": created.isoformat(),
            "timestamp": created.isoformat(),
            "type": "news",
            "metric_snapshots": {
                "24h": {
                    "observed_at": observed.isoformat(),
                    "replies": replies,
                    "reposts": reposts,
                    "likes": likes,
                    "age_seconds": 86400,
                    "late_by_seconds": 3600,
                }
            },
        },
    }


def _write_jsonl(path: Path, events: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")


def test_empty_events_returns_insufficient_data(tmp_path: Path) -> None:
    """Empty JSONL → insufficient_data."""
    events_file = tmp_path / "publication_events.jsonl"
    events_file.write_text("")

    events = _read_events(events_file)
    report = _build_report(events, _utc_now())

    assert report["decision"] == "insufficient_data"
    assert "minimum 30" in report["decision_reason"]
    assert report["total_posts"] == 0


def test_format_a_wins(tmp_path: Path) -> None:
    """format_a clearly beats format_b on all 3 metrics."""
    events = []
    # 30 posts for format_a with high engagement
    for i in range(30):
        events.append(_post(f"at://a{i}", "format_a", "strat_a", 48, replies=5, reposts=2, likes=10))
    # 30 posts for format_b with low engagement
    for i in range(30):
        events.append(_post(f"at://b{i}", "format_b", "strat_b", 48, replies=0, reposts=0, likes=1))

    events_file = tmp_path / "publication_events.jsonl"
    _write_jsonl(events_file, events)

    events_read = _read_events(events_file)
    report = _build_report(events_read, _utc_now())

    assert report["decision"] == "format_a_leading"
    a = report["by_format_24h"]["format_a"]
    b = report["by_format_24h"]["format_b"]
    assert a["posts"] == 30
    assert b["posts"] == 30
    # format_a should have higher metrics
    assert a["replies_per_post"] > b["replies_per_post"]
    assert a["reposts_per_post"] > b["reposts_per_post"]
    assert a["discussion_share"] > b["discussion_share"]


def test_insufficient_sample_size(tmp_path: Path) -> None:
    """Less than 30 posts per format → insufficient_data."""
    events = []
    # Only 10 posts each
    for i in range(10):
        events.append(_post(f"at://a{i}", "format_a", "strat_a", 48, replies=5, reposts=2, likes=10))
    for i in range(10):
        events.append(_post(f"at://b{i}", "format_b", "strat_b", 48, replies=0, reposts=0, likes=1))

    events_file = tmp_path / "publication_events.jsonl"
    _write_jsonl(events_file, events)

    events_read = _read_events(events_file)
    report = _build_report(events_read, _utc_now())

    assert report["decision"] == "insufficient_data"
    assert "minimum 30" in report["decision_reason"]


def test_missing_format_field(tmp_path: Path) -> None:
    """Posts without ab_format field → grouped under 'unknown', insufficient_data for formats."""
    events = []
    # 30 posts with format_a
    for i in range(30):
        events.append(_post(f"at://a{i}", "format_a", "strat_a", 48, replies=2, reposts=1, likes=5))
    # 30 posts WITHOUT ab_format (missing field)
    for i in range(30):
        p = _post(f"at://b{i}", "format_b", "strat_b", 48, replies=1, reposts=0, likes=2)
        del p["post"]["ab_format"]
        events.append(p)

    events_file = tmp_path / "publication_events.jsonl"
    _write_jsonl(events_file, events)

    events_read = _read_events(events_file)
    report = _build_report(events_read, _utc_now())

    # format_b posts (missing ab_format) are grouped under 'unknown',
    # so format_b has 0 posts → insufficient_data
    assert report["decision"] == "insufficient_data"
    assert report["by_format_24h"]["format_b"]["posts"] == 0
    assert report["by_format_24h"]["format_a"]["posts"] == 30


def test_no_difference(tmp_path: Path) -> None:
    """Similar metrics → no_difference."""
    events = []
    # Both formats with similar mid-range engagement
    for i in range(30):
        events.append(_post(f"at://a{i}", "format_a", "strat_a", 48, replies=2, reposts=1, likes=5))
    for i in range(30):
        events.append(_post(f"at://b{i}", "format_b", "strat_b", 48, replies=2, reposts=1, likes=5))

    events_file = tmp_path / "publication_events.jsonl"
    _write_jsonl(events_file, events)

    events_read = _read_events(events_file)
    report = _build_report(events_read, _utc_now())

    assert report["decision"] == "no_difference"


def test_baseline_and_targets_present(tmp_path: Path) -> None:
    """Report contains baseline and target values."""
    events = []
    for i in range(30):
        events.append(_post(f"at://a{i}", "format_a", "strat_a", 48))
    for i in range(30):
        events.append(_post(f"at://b{i}", "format_b", "strat_b", 48))

    events_file = tmp_path / "publication_events.jsonl"
    _write_jsonl(events_file, events)

    events_read = _read_events(events_file)
    report = _build_report(events_read, _utc_now())

    assert "baseline_24h" in report
    assert report["baseline_24h"]["replies_per_post"] == BASELINE_REPLIES_PER_POST
    assert report["baseline_24h"]["reposts_per_post"] == BASELINE_REPOSTS_PER_POST
    assert report["baseline_24h"]["discussion_share"] == BASELINE_DISCUSSION_SHARE

    assert "targets_24h" in report
    assert report["targets_24h"]["replies_per_post"] == 0.25
    assert report["targets_24h"]["reposts_per_post"] == 0.08
    assert report["targets_24h"]["discussion_share"] == 0.25


def test_strategy_breakdown(tmp_path: Path) -> None:
    """Report includes by_strategy breakdown."""
    events = []
    for i in range(30):
        events.append(_post(f"at://a{i}", "format_a", "quality_news", 48, replies=2, reposts=1))
    for i in range(30):
        events.append(_post(f"at://b{i}", "format_b", "viral_hot_take", 48, replies=1, reposts=0))

    events_file = tmp_path / "publication_events.jsonl"
    _write_jsonl(events_file, events)

    events_read = _read_events(events_file)
    report = _build_report(events_read, _utc_now())

    assert "by_strategy_24h" in report
    assert "quality_news" in report["by_strategy_24h"]
    assert "viral_hot_take" in report["by_strategy_24h"]


def test_merge_preserves_snapshots(tmp_path: Path) -> None:
    """merge_publication_history preserves metric snapshots from metric_snapshot events."""
    uri = "at://test/post1"
    events = [
        {
            "type": "published",
            "uri": uri,
            "post": {
                "uri": uri,
                "ab_format": "format_a",
                "strategy_key": "strat_a",
                "created_at": (_utc_now() - timedelta(hours=48)).isoformat(),
                "type": "news",
            },
        },
        {
            "type": "metric_snapshot",
            "uri": uri,
            "checkpoint": "24h",
            "snapshot": {
                "observed_at": (_utc_now() - timedelta(hours=23)).isoformat(),
                "replies": 3,
                "reposts": 1,
                "likes": 7,
                "age_seconds": 86400,
                "late_by_seconds": 0,
            },
        },
    ]

    merged = _merge_publication_history(events)
    assert len(merged) == 1
    assert merged[0]["metric_snapshots"]["24h"]["replies"] == 3
    assert merged[0]["metric_snapshots"]["24h"]["reposts"] == 1
    assert merged[0]["metric_snapshots"]["24h"]["likes"] == 7


def test_cli_runs_without_error(tmp_path: Path, monkeypatch) -> None:
    """Main CLI function runs and produces output files."""
    events = []
    for i in range(30):
        events.append(_post(f"at://a{i}", "format_a", "strat_a", 48, replies=2, reposts=1))
    for i in range(30):
        events.append(_post(f"at://b{i}", "format_b", "strat_b", 48, replies=1, reposts=0))

    events_file = tmp_path / "publication_events.jsonl"
    _write_jsonl(events_file, events)

    out_dir = tmp_path / "reports"
    # Simulate CLI args
    monkeypatch.setattr(sys, "argv", [
        "content_experiment_report.py",
        "--events", str(events_file),
        "--out-dir", str(out_dir),
    ])

    exit_code = main()
    assert exit_code == 0

    # Check output files exist
    json_files = list(out_dir.glob("content_experiment_*.json"))
    md_files = list(out_dir.glob("content_experiment_*.md"))
    assert len(json_files) == 1
    assert len(md_files) == 1

    # Validate JSON content
    with open(json_files[0]) as f:
        data = json.load(f)
    assert data["decision"] in ("format_a_leading", "format_b_leading", "no_difference", "insufficient_data")
    assert "by_format_24h" in data


def test_min_posts_constant(tmp_path: Path) -> None:
    """MIN_POSTS_PER_FORMAT is 30."""
    assert MIN_POSTS_PER_FORMAT == 30


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])