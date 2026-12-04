from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.growth_baseline import collect


NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _fixture(tmp_path: Path) -> None:
    _write_json(
        tmp_path / "learning_followers.json",
        {
            "snapshots": [
                {"ts": "2026-11-08T12:00:00+00:00", "count": 100},
                {"ts": "2026-11-11T12:00:00+00:00", "count": 110},
                {"ts": "2026-11-14T12:00:00+00:00", "count": 125},
                {"ts": "2026-11-18T11:00:00+00:00", "count": 130},
            ]
        },
    )
    (tmp_path / "bot.log").write_text(
        "\n".join(
            [
                "2026-11-10 11:59:00,000 - state - INFO - Single-instance lock acquired (PID 100)",
                "2026-11-10 12:00:00,000 - test - INFO - Статистика сессии: "
                "{'posts_created': 100, 'likes_given': 1000, 'follows_made': 50, 'errors': 5}",
                "Traceback (most recent call last):",
                "2026-11-12 11:59:00,000 - state - INFO - Single-instance lock acquired (PID 101)",
                "2026-11-12 12:00:00,000 - test - INFO - Статистика сессии: "
                "{'posts_created': 2, 'likes_given': 3, 'follows_made': 1, 'errors': 0}",
                "Traceback (most recent call last):",
                "2026-11-12 12:01:00,000 - test - ERROR - HTTP 429",
                "2026-11-12 12:02:00,000 - test - INFO - Подписок сделано: 1",
                "2026-11-12 12:03:00,000 - test - INFO - Follow pass done: 1",
                "2026-11-12 12:04:00,000 - test - INFO - Статистика сессии: {broken}",
                "2026-11-19 11:59:00,000 - state - INFO - Single-instance lock acquired (PID 102)",
                "2026-11-19 12:00:00,000 - test - INFO - Статистика сессии: "
                "{'posts_created': 9, 'likes_given': 9, 'follows_made': 9, 'errors': 9}",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "agent_decisions.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"ts": "2026-11-10T12:00:00Z", "domain": "follow", "action": "follow"}),
                json.dumps({"ts": "2026-11-12T15:00:00+03:00", "domain": "follow", "action": "follow"}),
                json.dumps({"ts": "2026-11-19T12:00:00Z", "domain": "follow", "action": "follow"}),
                json.dumps({"domain": "follow", "action": "follow"}),
            ]
        ),
        encoding="utf-8",
    )
    _write_json(
        tmp_path / "learning_followers_cohort.json",
        {
            "updated_at": "2026-11-18T11:00:00+00:00",
            "history": [
                {
                    "ts": "2026-11-18T11:00:00+00:00",
                    "complete": True,
                    "curr_size": 120,
                }
            ],
        },
    )


def test_collect_separates_window_from_all_available_logs(tmp_path: Path) -> None:
    _fixture(tmp_path)

    report = collect(tmp_path, now=NOW)

    assert report["window_start"] == "2026-11-11T12:00:00+00:00"
    assert report["window_end"] == NOW.isoformat()
    assert report["session_stats_7d"] == {
        "sessions": 1,
        "posts": 2,
        "likes": 3,
        "follows": 1,
        "errors": 0,
        "like_per_follow": 3.0,
    }
    assert report["session_stats_all_logs"]["sessions"] == 3
    assert report["session_stats_all_logs"]["posts"] == 111
    assert report["log_metrics_7d"]["traceback_count"] == 1
    assert report["log_metrics_all_logs"]["traceback_count"] == 2
    assert report["log_metrics_7d"]["error_log_lines"] == 1
    assert report["log_metrics_7d"]["http_429_approx"] == 1
    assert report["log_metrics_7d"]["podpisor_sdelano_sum"] == 1
    assert report["log_metrics_7d"]["follow_pass_done_lines"] == 1
    assert report["log_metrics_7d"]["session_stats_unparsed"] == 1
    assert report["agent_decisions_7d"] == 1
    assert report["agent_decisions_total"] == 3
    assert report["agent_decisions_without_valid_ts"] == 1


def test_collect_uses_real_window_boundaries_and_cohort_coverage(tmp_path: Path) -> None:
    _fixture(tmp_path)

    report = collect(tmp_path, now=NOW)

    assert report["followers_delta_all"] == 30
    assert report["followers_delta_7d"] == 20
    assert report["followers_window"]["start"]["count"] == 110
    assert report["followers_window"]["end"]["count"] == 130
    cohort = report["follower_cohort"]
    assert cohort["profile_count"] == 130
    assert cohort["curr_size"] == 120
    assert cohort["count_difference"] == 10
    assert cohort["coverage_matches_profile"] is False
    assert cohort["usable_for_retention"] is False
    assert cohort["coverage_ratio"] == 0.9231


def test_collect_marks_matching_complete_cohort_usable(tmp_path: Path) -> None:
    _fixture(tmp_path)
    cohort_path = tmp_path / "learning_followers_cohort.json"
    payload = json.loads(cohort_path.read_text(encoding="utf-8"))
    payload["history"][-1]["curr_size"] = 130
    _write_json(cohort_path, payload)

    report = collect(tmp_path, now=NOW)

    assert report["follower_cohort"]["coverage_ratio"] == 1.0
    assert report["follower_cohort"]["usable_for_retention"] is True


def test_collect_uses_counter_deltas_rotation_order_and_log_timezone(
    tmp_path: Path,
) -> None:
    (tmp_path / "bot.log.1").write_text(
        "\n".join(
            [
                "2026-11-10 20:00:00,000 - state - INFO - Single-instance lock acquired (PID 200)",
                "2026-11-10 20:01:00,000 - test - INFO - Статистика сессии: "
                "{'posts_created': 100, 'likes_given': 300, 'follows_made': 50, 'errors': 4}",
                "2026-11-12 20:01:00,000 - test - INFO - Статистика сессии: "
                "{'posts_created': 102, 'likes_given': 303, 'follows_made': 51, 'errors': 4}",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "bot.log").write_text(
        "\n".join(
            [
                "2026-11-12 20:02:00,000 - test - INFO - Статистика сессии: "
                "{'posts_created': 105, 'likes_given': 308, 'follows_made': 53, 'errors': 5}",
                "2026-11-12 20:03:00,000 - state - INFO - Single-instance lock acquired (PID 201)",
                "2026-11-12 20:04:00,000 - test - INFO - Статистика сессии: "
                "{'posts_created': 1, 'likes_given': 2, 'follows_made': 1, 'errors': 0}",
            ]
        ),
        encoding="utf-8",
    )

    report = collect(
        tmp_path, now=NOW, log_timezone=timezone(timedelta(hours=8))
    )

    assert report["session_stats_7d"] == {
        "sessions": 1,
        "posts": 6,
        "likes": 10,
        "follows": 4,
        "errors": 1,
        "like_per_follow": 2.5,
    }
    assert report["session_stats_all_logs"]["sessions"] == 2
    assert report["session_stats_all_logs"]["posts"] == 106
    assert report["log_timezone_for_naive_timestamps"] == "UTC+08:00"
    assert report["log_naive_utc_offset_hours"] == 8.0
    assert "counter deltas" in report["session_stats_basis"]


def test_collect_merges_ledger_history_and_reports_counter_discrepancy(
    tmp_path: Path,
) -> None:
    _fixture(tmp_path)
    events = [
        {
            "type": "backfill_post",
            "ts": "2026-11-10T12:00:00+00:00",
            "uri": "at://old",
            "post": {
                "uri": "at://old",
                "timestamp": "2026-11-10T12:00:00+00:00",
                "type": "news",
                "metric_snapshots": {
                    "7d": {"likes": 3, "replies": 1, "reposts": 1}
                },
            },
        },
        {
            "type": "published",
            "ts": "2026-11-17T12:00:00+00:00",
            "uri": "at://new",
            "post": {"uri": "at://new", "timestamp": "2026-11-17T12:00:00+00:00"},
        },
        {
            "type": "published",
            "ts": "2026-11-17T12:00:01+00:00",
            "uri": "at://new",
            "post": {"uri": "at://new", "timestamp": "2026-11-17T12:00:00+00:00"},
        },
    ]
    (tmp_path / "reports" / "publication_events.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events), encoding="utf-8"
    )

    report = collect(tmp_path, now=NOW)

    assert report["publication_stats_7d"]["posts"] == 1
    assert report["post_performance"]["posts_total"] == 2
    assert report["post_performance"]["7d"]["metrics"]["replies"] == 1
    assert report["post_counter_discrepancy_7d"] == {
        "session_minus_publications": 1,
        "matches": False,
        "note": "session counters and confirmed publication events are independent sources",
    }


def test_missing_ledger_preserves_memory_metrics_and_exposes_counter_gap(
    tmp_path: Path,
) -> None:
    _fixture(tmp_path)

    report = collect(tmp_path, now=NOW)

    assert report["publication_stats_7d"]["posts"] == 0
    assert report["publication_stats_7d"]["history_available"] is False
    assert report["post_counter_discrepancy_7d"]["session_minus_publications"] == 2
