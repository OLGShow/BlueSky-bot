from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from publication_history import (
    PublicationHistory,
    merge_publication_history,
    read_publication_events,
)


def _post(uri: str = "at://did:plc:test/app.bsky.feed.post/one") -> dict:
    return {
        "uri": uri,
        "text": "Observed result",
        "created_at": datetime(2026, 11, 25, tzinfo=timezone.utc),
        "timestamp": "2026-11-25T10:00:00+00:00",
        "type": "news",
    }


def test_publication_round_trip_serializes_datetime_and_tolerates_bad_lines(tmp_path: Path) -> None:
    path = tmp_path / "reports" / "publication_events.jsonl"
    history = PublicationHistory(path)

    assert history.record_publication(_post())
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not-json\n[]\n")

    events = history.read_events()
    assert len(events) == 1
    assert events[0]["type"] == "published"
    assert events[0]["post"]["created_at"] == "2026-11-25 00:00:00+00:00"
    assert read_publication_events(tmp_path / "missing.jsonl") == []


def test_merge_restores_pruned_post_and_late_snapshot(tmp_path: Path) -> None:
    history = PublicationHistory(tmp_path / "events.jsonl")
    history.record_publication(_post())
    snapshot = {"observed_at": "2026-11-26T10:00:00+00:00", "likes": 4, "replies": 2, "reposts": 1}
    history.record_metric_snapshot(_post()["uri"], "24h", snapshot)

    merged = merge_publication_history([], history.read_events())

    assert len(merged) == 1
    assert merged[0]["metric_snapshots"]["24h"] == snapshot


def test_backfill_only_seeds_empty_history_and_does_not_count_as_publish(tmp_path: Path) -> None:
    history = PublicationHistory(tmp_path / "events.jsonl")

    assert history.backfill_posts([_post(), {"text": "no URI"}]) == 1
    assert history.backfill_posts([_post("at://other")]) == 0
    assert [event["type"] for event in history.read_events()] == ["backfill_post"]


def test_failed_history_write_does_not_raise(tmp_path: Path) -> None:
    history = PublicationHistory(tmp_path / "directory")
    history.path = str(tmp_path)

    assert not history.record_publication(_post())


def test_merge_prefers_newer_memory_fields_but_keeps_ledger_snapshots() -> None:
    uri = _post()["uri"]
    events = [{
        "type": "metric_snapshot",
        "uri": uri,
        "checkpoint": "1h",
        "snapshot": {"likes": 1, "replies": 0, "reposts": 0},
    }]

    merged = merge_publication_history([{**_post(), "likes": 2}], events)

    assert merged[0]["likes"] == 2
    assert merged[0]["metric_snapshots"]["1h"]["likes"] == 1
    assert json.loads(json.dumps(merged, default=str))[0]["uri"] == uri
