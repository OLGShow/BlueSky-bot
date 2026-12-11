"""Hermetic tests for the daily results report (W6).

Uses tmp_path fixtures only; Telegram is always mocked (no network).
"""
from __future__ import annotations

import json
import sys
import urllib.parse
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, "scripts")

import daily_results_report as drr  # noqa: E402

DAY = date(2026, 12, 8)


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Collectors
# ---------------------------------------------------------------------------


def test_collect_audience_profile_growth_and_cohort(tmp_path):
    _write_json(
        tmp_path / "learning_followers.json",
        {
            "version": 1,
            "snapshots": [
                {"ts": "2026-12-01T12:00:00+00:00", "count": 2000},
                {"ts": "2026-12-08T12:00:00+00:00", "count": 2100},
            ],
        },
    )
    _write_json(
        tmp_path / "reports" / "followers_daily_2026-12-08.json",
        {"curr_size": 2090, "net": 2, "new": 4, "returned": 1, "churned": 2},
    )

    result = drr.collect_audience(tmp_path, DAY)

    assert result["followers"] == 2100
    assert result["net"] == 2
    assert result["cohort_size"] == 2090
    assert result["new"] == 4
    assert result["churned"] == 2
    assert result["returned"] == 1
    assert result["growth_7d"] == 100
    assert result["per_day_7d"] == pytest.approx(100 / 7)


def test_collect_follow_back_rates_aggregated_across_sources(tmp_path):
    _write_json(
        tmp_path / "reports" / "follow_quality_2026-12-08.json",
        {
            "follow_events_total": 574,
            "counts_by_source": {"suggestions": 528, "timeline": 46},
            "follow_back_by_source_and_topic": {
                "suggestions": {
                    "follow_back_48h": {"matured": 90, "follow_back": 6, "insufficient_sample": False}
                },
                "timeline": {
                    "follow_back_48h": {"matured": 10, "follow_back": 1, "insufficient_sample": False}
                },
            },
        },
    )

    result = drr.collect_follow(tmp_path, DAY)

    assert result["follow_back_48h"] == pytest.approx(0.07)
    assert result["follow_back_7d"] is None
    assert result["by_source_48h"]["suggestions"] == pytest.approx(6 / 90)
    assert result["by_source_48h"]["timeline"] == pytest.approx(1 / 10)
    assert result["events_total"] == 574


def test_collect_content_posts_today_and_weighted_metrics(tmp_path):
    _write_jsonl(
        tmp_path / "reports" / "publication_events.jsonl",
        [
            {"type": "published", "ts": "2026-12-08T10:00:00+00:00", "post": {"ab_format": "format_a"}},
            {"type": "published", "ts": "2026-12-08T12:00:00+00:00", "post": {"ab_format": "format_b"}},
            {"type": "published", "ts": "2026-12-07T12:00:00+00:00", "post": {"ab_format": "format_a"}},
            {"type": "metric_snapshot", "ts": "2026-12-08T12:00:00+00:00"},
        ],
    )
    _write_json(
        tmp_path / "reports" / "content_experiment_2026-12-08.json",
        {
            "decision": "format_a_leading",
            "24h": {"covered_posts": 97, "matured_posts": 568},
            "by_format_24h": {
                "format_a": {
                    "posts": 47,
                    "replies_per_post": 0.17,
                    "reposts_per_post": 0.06,
                    "likes_per_post": 0.5,
                    "discussion_share": 0.23,
                },
                "format_b": {
                    "posts": 50,
                    "replies_per_post": 0.14,
                    "reposts_per_post": 0.08,
                    "likes_per_post": 0.68,
                    "discussion_share": 0.18,
                },
            },
        },
    )

    result = drr.collect_content(tmp_path, DAY)

    assert result["posts_today"] == 2
    assert result["formats_today"] == {"format_a": 1, "format_b": 1}
    assert result["decision"] == "format_a_leading"
    assert result["overall_24h"]["replies_per_post"] == pytest.approx(
        (0.17 * 47 + 0.14 * 50) / 97
    )
    assert result["overall_24h"]["discussion_share"] == pytest.approx(
        (0.23 * 47 + 0.18 * 50) / 97
    )


def test_collect_actions_filters_to_day(tmp_path):
    _write_jsonl(
        tmp_path / "action_ledger.jsonl",
        [
            {"key": "like:at://one", "ts": "2026-12-08T10:00:00"},
            {"key": "like:at://two", "ts": "2026-12-08T11:00:00"},
            {"key": "follow:did:plc:abc", "ts": "2026-12-08T12:00:00"},
            {"key": "like:at://old", "ts": "2026-12-07T10:00:00"},
        ],
    )

    assert drr.collect_actions(tmp_path, DAY) == {"like": 2, "follow": 1}


def test_collect_health_falls_back_to_latest_report(tmp_path):
    _write_json(
        tmp_path / "reports" / "health_2026-12-07.json",
        {
            "overall": "WARN",
            "checks": {
                "check_heartbeat": {"details": {"age_minutes": 12.5}},
                "check_logs": {"details": {"traceback": False, "error": True}},
                "check_disk": {"details": {"free_pct": 20.0}},
                "check_memory": {"details": {"memory_current": 104857600}},
            },
        },
    )

    result = drr.collect_health(tmp_path, DAY)

    assert result["overall"] == "WARN"
    assert result["heartbeat_min"] == 12.5
    assert result["has_error"] is True
    assert result["has_traceback"] is False
    assert result["disk_free_pct"] == 20.0
    assert result["memory_current"] == 104857600


def test_collect_trends_from_monitor_snapshot(tmp_path):
    _write_json(
        tmp_path / "reports" / "trends_latest.json",
        {
            "ts": "2026-12-08T10:00:00+00:00",
            "changes": {"new": ["Topic B"], "dropped": [], "rising": []},
            "items": [{"display_name": "Topic A"}, {"display_name": "Topic B"}],
        },
    )

    result = drr.collect_trends(tmp_path)

    assert result["topics"] == ["Topic A", "Topic B"]
    assert result["new"] == ["Topic B"]


def test_collect_spend_delta(tmp_path):
    _write_json(
        tmp_path / "llm_spend.json",
        {"month": "2026-12", "spent_usd": 1.0, "cap_usd": 10.0, "calls": 5},
    )

    result = drr.collect_spend(tmp_path, previous_spent=0.8)

    assert result["spent"] == 1.0
    assert result["delta"] == pytest.approx(0.2)
    assert result["month"] == "2026-12"


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _full_report() -> dict:
    return {
        "date": "2026-12-08",
        "audience": {
            "followers": 2100,
            "net": 2,
            "new": 4,
            "churned": 2,
            "returned": 1,
            "growth_7d": 100,
            "per_day_7d": 14.3,
            "cohort_size": 2090,
        },
        "follow": {
            "follow_back_48h": 0.07,
            "follow_back_7d": 0.05,
            "by_source_48h": {"suggestions": 0.06, "timeline": 0.15},
        },
        "content": {
            "posts_today": 2,
            "formats_today": {"format_a": 1, "format_b": 1},
            "overall_24h": {
                "replies_per_post": 0.15,
                "reposts_per_post": 0.07,
                "likes_per_post": 0.6,
                "discussion_share": 0.2,
            },
            "formats": {
                "format_a": {
                    "posts": 47,
                    "replies_per_post": 0.17,
                    "reposts_per_post": 0.06,
                    "discussion_share": 0.23,
                },
                "format_b": {
                    "posts": 50,
                    "replies_per_post": 0.14,
                    "reposts_per_post": 0.08,
                    "discussion_share": 0.18,
                },
            },
            "decision": "<bad>",
        },
        "actions": {"like": 2, "follow": 1},
        "health": {
            "overall": "OK",
            "heartbeat_min": 1.0,
            "has_traceback": False,
            "has_error": False,
            "disk_free_pct": 28.7,
            "memory_current": 150000000,
        },
        "spend": {"month": "2026-12", "spent": 0.9, "cap": 10.0, "calls": 206, "delta": 0.05},
        "trends": {
            "topics": ["Topic A", "Topic B"],
            "new": ["Topic B"],
            "updated": "2026-12-08T10:00:00+00:00",
        },
        "learning": {
            "mean_reward": 0.145,
            "credit_mass": 271.1,
            "top_arm_share": 0.197,
            "cycles": 129,
        },
        "insights": ["<b>test</b>"],
    }


def test_render_contains_sections_and_escapes_html():
    text = drr.render_message(_full_report())

    assert "Результаты за 2026-12-08" in text
    assert "👥 Аудитория" in text
    assert "отписавшихся" in text
    assert "48ч по источникам" in text
    assert "🔥 Актуальное" in text
    assert "🩺 Здоровье" in text
    assert "💡 Выводы" in text
    assert "&lt;bad&gt;" in text
    assert "&lt;b&gt;test&lt;/b&gt;" in text
    assert "<bad>" not in text


def test_render_truncates_low_priority_sections_first():
    text = drr.render_message(_full_report(), limit=400)

    assert len(text) <= 400
    assert text.startswith("📊")
    assert "Аудитория" in text
    assert "💡 Выводы" not in text


# ---------------------------------------------------------------------------
# Telegram delivery
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_send_telegram_payload(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["data"] = request.data
        return _FakeResponse({"ok": True, "result": {"message_id": 42}})

    monkeypatch.setattr(drr.urllib.request, "urlopen", fake_urlopen)

    message_id = drr.send_telegram("<b>hi</b>", "TOKEN", "123")

    assert message_id == 42
    assert captured["url"] == "https://api.telegram.org/botTOKEN/sendMessage"
    payload = urllib.parse.parse_qs(captured["data"].decode("utf-8"))
    assert payload["chat_id"] == ["123"]
    assert payload["parse_mode"] == ["HTML"]
    assert payload["text"] == ["<b>hi</b>"]


def test_send_telegram_raises_on_api_error(monkeypatch):
    monkeypatch.setattr(
        drr.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(
            {"ok": False, "description": "Bad Request: chat not found"}
        ),
    )

    with pytest.raises(RuntimeError, match="chat not found"):
        drr.send_telegram("text", "TOKEN", "123")


# ---------------------------------------------------------------------------
# State and CLI
# ---------------------------------------------------------------------------


def test_previous_spend_uses_latest_entry_before_day():
    state = {
        "2026-12-06": {"spent_usd": 0.5},
        "2026-12-08": {"spent_usd": 0.9},
        "junk": {},
    }

    assert drr.previous_spend(state, DAY) == 0.5
    assert drr.previous_spend(state, date(2026, 12, 6)) is None


def test_main_dry_run_writes_report_without_state(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("HEALTH_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("HEALTH_TELEGRAM_CHAT_ID", raising=False)

    rc = drr.main(["--date", "2026-12-08", "--bot-dir", str(tmp_path), "--dry-run"])

    assert rc == 0
    assert (tmp_path / "reports" / "daily_results_2026-12-08.md").is_file()
    assert not (tmp_path / "reports" / drr.STATE_FILE).exists()


def test_main_sends_once_and_is_idempotent(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    monkeypatch.setattr(
        drr, "send_telegram", lambda *args, **kwargs: calls.append(args) or 7
    )
    args = ["--date", "2026-12-08", "--bot-dir", str(tmp_path)]

    assert drr.main(args) == 0
    assert len(calls) == 1
    assert drr.main(args) == 0
    assert len(calls) == 1

    state = json.loads(
        (tmp_path / "reports" / drr.STATE_FILE).read_text(encoding="utf-8")
    )
    assert state["2026-12-08"]["message_id"] == 7


def test_main_send_failure_returns_one_and_keeps_state_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")

    def boom(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(drr, "send_telegram", boom)

    rc = drr.main(["--date", "2026-12-08", "--bot-dir", str(tmp_path)])

    assert rc == 1
    assert not (tmp_path / "reports" / drr.STATE_FILE).exists()
