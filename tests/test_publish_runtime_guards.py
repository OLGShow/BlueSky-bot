from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

if "atproto" not in sys.modules:
    atproto = types.ModuleType("atproto")
    atproto.AsyncClient = mock.MagicMock
    atproto.models = types.ModuleType("atproto.models")
    sys.modules["atproto"] = atproto
    sys.modules["atproto.models"] = atproto.models
if "emoji" not in sys.modules:
    sys.modules["emoji"] = types.ModuleType("emoji")

from bluesky_bot_v2 import AutonomousBlueskyBotV2
from content_service import OutboundContentError
from publication_history import PublicationHistory


def _bot(config: dict) -> AutonomousBlueskyBotV2:
    bot = AutonomousBlueskyBotV2.__new__(AutonomousBlueskyBotV2)
    bot.config = config
    bot.session_stats = {}
    bot.quality_pipeline = None
    bot.dry_run = False
    bot.content_service = SimpleNamespace(
        schedule_post_performance_checks=lambda uri: None
    )
    bot._atproto_execute = mock.AsyncMock()
    bot.bluesky_client = SimpleNamespace(send_post=mock.AsyncMock())
    return bot


def _post(text: str) -> SimpleNamespace:
    return SimpleNamespace(text=text, facets=None, embed=None, langs=["en"])


def test_send_boundary_rejects_unsupported_experience_before_atproto() -> None:
    bot = _bot({"content_authenticity": {"enabled": True}})
    ports = bot._build_publish_ports()

    with mock.patch("bluesky_bot_v2.validate_authenticity", return_value=["unsupported_personal_experience"]):
        try:
            asyncio.run(ports.send_post(_post("I've been experimenting with tools")))
        except OutboundContentError as exc:
            assert "unsupported_personal_experience" in str(exc)
        else:
            raise AssertionError("OutboundContentError was not raised")

    bot._atproto_execute.assert_not_awaited()
    bot.bluesky_client.send_post.assert_not_awaited()


def test_send_boundary_treats_attached_link_as_source() -> None:
    bot = _bot({"content_authenticity": {"enabled": True}})
    ports = bot._build_publish_ports()
    post = _post("70% of teams use AI. #AI")
    post.url = "https://example.com/report"

    asyncio.run(ports.send_post(post))

    bot._atproto_execute.assert_awaited_once()


def test_pre_media_gate_uses_real_pipeline_and_recent_posts() -> None:
    bot = _bot({})
    bot.memory = SimpleNamespace(successful_posts=[{"text": "Earlier post"}])
    bot.quality_pipeline = mock.MagicMock()
    bot.quality_pipeline.evaluate.return_value = SimpleNamespace(
        ok=False, stage="authenticity", reason="unsupported_personal_experience"
    )

    assert not bot._pre_media_quality(
        "I've been experimenting with tools",
        source_url="https://example.com/source",
    )
    context = bot.quality_pipeline.evaluate.call_args.args[1]
    assert context.recent_posts == ["Earlier post"]
    assert context.source_url == "https://example.com/source"
    assert bot.session_stats["quality_rejections"] == {
        "authenticity:unsupported_personal_experience": 1
    }


def test_snapshot_helper_uses_durable_ledger_without_breaking_new_fakes(tmp_path: Path) -> None:
    bot = _bot({})
    bot.publication_history = PublicationHistory(tmp_path / "events.jsonl")
    post = {"uri": "at://post", "timestamp": "2026-11-25T10:00:00+00:00"}

    assert bot._record_post_metric_snapshot(
        post, "1h", {"available": True, "likes": 1, "replies": 2, "reposts": 3}
    )
    event = bot.publication_history.read_events()[0]
    assert event["type"] == "metric_snapshot"
    assert event["snapshot"]["replies"] == 2

    del bot.publication_history
    other = {"uri": "at://other", "timestamp": "2026-11-25T10:00:00+00:00"}
    assert bot._record_post_metric_snapshot(
        other, "1h", {"available": True, "likes": 0, "replies": 0, "reposts": 0}
    )


def test_follower_wiring_replaces_hash_state_with_full_baseline(tmp_path: Path) -> None:
    from follower_analytics import MODE_HASH_BUCKET, empty_state, save_state

    path = tmp_path / "cohort.json"
    old = empty_state(MODE_HASH_BUCKET)
    old["prev"] = old["ever_seen"] = ["0123456789abcdef"]
    save_state(path, old)
    bot = _bot({
        "follower_analytics": {
            "enabled": True,
            "every_n_cycles": 10,
            "mode": "full",
            "state_path": str(path),
            "reports_dir": str(tmp_path),
        }
    })
    dids = ["did:plc:alice", "did:plc:bob"]

    async def fetch(**kwargs):
        return dids

    bot.fetch_followers_dids = fetch
    bot._last_followers_fetch_complete = True
    with mock.patch("bluesky_bot_v2.write_followers_cohort_daily_report", return_value=tmp_path / "report.json"):
        asyncio.run(bot.maybe_refresh_follower_cohort(10))

    import json
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["mode"] == "full"
    assert state["prev"] == dids
    assert state["history"][0]["baseline"] is True
    assert state["history"][0]["curr_size"] == 2
    assert state["history"][0]["new"] == 0
    assert state["history"][0]["churned"] == 0
    assert len(list(tmp_path.glob("cohort.json.hash_bucket.*.bak"))) == 1
