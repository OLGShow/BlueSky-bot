from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _install_import_stubs() -> None:
    if "atproto" not in sys.modules:
        atproto = types.ModuleType("atproto")
        atproto.AsyncClient = mock.MagicMock
        atproto.models = types.ModuleType("atproto.models")
        sys.modules["atproto"] = atproto
        sys.modules["atproto.models"] = atproto.models
    models = sys.modules["atproto"].models
    if not hasattr(models, "ComAtprotoRepoStrongRef"):
        models.ComAtprotoRepoStrongRef = SimpleNamespace(
            Main=lambda **kwargs: SimpleNamespace(**kwargs)
        )
    if not hasattr(models, "AppBskyFeedPost"):
        models.AppBskyFeedPost = SimpleNamespace(
            ReplyRef=lambda **kwargs: SimpleNamespace(**kwargs)
        )
    if "emoji" not in sys.modules:
        sys.modules["emoji"] = types.ModuleType("emoji")


_install_import_stubs()

from bluesky_bot_v2 import AutonomousBlueskyBotV2  # noqa: E402

URI = "at://did:plc:test/app.bsky.feed.post/one"
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def _bot(post: dict) -> AutonomousBlueskyBotV2:
    bot = AutonomousBlueskyBotV2.__new__(AutonomousBlueskyBotV2)
    bot.memory = SimpleNamespace(
        successful_posts=[post],
        topic_outcomes={},
        ab_results={},
        save=mock.MagicMock(),
    )
    bot.ab_engine = SimpleNamespace(record_er=mock.MagicMock(), results={})
    bot.format_bandit = None
    bot.learning = SimpleNamespace(
        apply_post_credits=mock.MagicMock(return_value={}),
        credit_checks_for_post=mock.MagicMock(return_value={}),
    )
    return bot


def test_seven_day_observation_does_not_credit_learning() -> None:
    post = {"uri": URI, "type": "news", "timestamp": NOW.isoformat()}
    bot = _bot(post)

    async def analyze(uri: str) -> dict:
        return {
            "available": True,
            "likes": 3,
            "replies": 2,
            "reposts": 1,
            "engagement_rate": 6,
        }

    bot.analyze_post_performance = analyze

    async def no_sleep(_delay: float) -> None:
        return None

    with mock.patch("bluesky_bot_v2.asyncio.sleep", new=no_sleep):
        asyncio.run(bot.delayed_performance_check(URI, 604800))

    assert post["metric_snapshots"]["7d"]["replies"] == 2
    bot.ab_engine.record_er.assert_not_called()
    bot.learning.apply_post_credits.assert_not_called()
    bot.memory.save.assert_called_once()


def test_unavailable_metrics_do_not_write_or_credit() -> None:
    post = {"uri": URI, "type": "news", "timestamp": NOW.isoformat()}
    bot = _bot(post)

    async def analyze(uri: str) -> dict:
        return {
            "available": False,
            "likes": 0,
            "replies": 0,
            "reposts": 0,
            "engagement_rate": 0,
        }

    bot.analyze_post_performance = analyze

    async def no_sleep(_delay: float) -> None:
        return None

    with mock.patch("bluesky_bot_v2.asyncio.sleep", new=no_sleep):
        asyncio.run(bot.delayed_performance_check(URI, 86400))

    assert "metric_snapshots" not in post
    bot.learning.apply_post_credits.assert_not_called()
    bot.memory.save.assert_not_called()


def test_startup_catch_up_records_due_seven_day_snapshot() -> None:
    post = {
        "uri": URI,
        "type": "news",
        "timestamp": (NOW - timedelta(days=8)).isoformat(),
    }
    bot = _bot(post)
    bot._safety_status = lambda: SimpleNamespace(can_credit=True, can_sync_config=True)
    bot.config = {}

    async def analyze(uri: str) -> dict:
        return {
            "available": True,
            "likes": 0,
            "replies": 0,
            "reposts": 0,
            "engagement_rate": 0,
        }

    async def refresh() -> None:
        return None

    async def engagement_catch_up() -> None:
        return None

    bot.analyze_post_performance = analyze
    bot.refresh_followers_count = refresh
    bot.catch_up_engagement_credits = engagement_catch_up

    async def no_sleep(_delay: float) -> None:
        return None

    with mock.patch("bluesky_bot_v2.asyncio.sleep", new=no_sleep):
        asyncio.run(bot.catch_up_pending_credits())

    assert post["metric_snapshots"]["7d"]["likes"] == 0
    assert post["metric_snapshots"]["7d"]["late_by_seconds"] >= 0
    bot.memory.save.assert_called_once()


def _stub_catch_up(
    bot: AutonomousBlueskyBotV2, calls: list[str]
) -> None:
    bot._safety_status = lambda: SimpleNamespace(can_credit=True, can_sync_config=True)
    bot.config = {}

    async def analyze(uri: str) -> dict:
        calls.append(uri)
        return {
            "available": True,
            "likes": 0,
            "replies": 0,
            "reposts": 0,
            "engagement_rate": 0,
        }

    async def refresh() -> None:
        return None

    async def engagement_catch_up() -> None:
        return None

    bot.analyze_post_performance = analyze
    bot.refresh_followers_count = refresh
    bot.catch_up_engagement_credits = engagement_catch_up


def _old_posts(count: int) -> list[dict]:
    return [
        {
            "uri": f"at://did:plc:test/app.bsky.feed.post/{index}",
            "type": "news",
            "timestamp": (NOW - timedelta(days=8)).isoformat(),
        }
        for index in range(count)
    ]


def test_startup_metric_backfill_is_limited_to_ten_fetches() -> None:
    posts = _old_posts(12)
    bot = _bot(posts[0])
    bot.memory.successful_posts = posts
    calls: list[str] = []
    _stub_catch_up(bot, calls)

    async def no_sleep(_delay: float) -> None:
        return None

    with mock.patch("bluesky_bot_v2.asyncio.sleep", new=no_sleep):
        asyncio.run(bot.catch_up_pending_credits())

    assert len(calls) == 10
    assert sum("metric_snapshots" in post for post in posts) == 10
    assert all("metric_snapshots" not in post for post in posts[10:])
    bot.memory.save.assert_called_once()


def test_metric_limit_does_not_block_existing_credit_catch_up() -> None:
    posts = _old_posts(12)
    bot = _bot(posts[0])
    bot.memory.successful_posts = posts
    calls: list[str] = []
    _stub_catch_up(bot, calls)

    async def no_sleep(_delay: float) -> None:
        return None

    with (
        mock.patch("bluesky_bot_v2.asyncio.sleep", new=no_sleep),
        mock.patch("bluesky_bot_v2.eligible_catch_up_checks", return_value=[21600]),
    ):
        asyncio.run(bot.catch_up_pending_credits())

    assert len(calls) == 12
    assert bot.learning.credit_checks_for_post.call_count == 12
    assert sum("metric_snapshots" in post for post in posts) == 10


def test_post_metrics_use_public_client() -> None:
    post = SimpleNamespace(like_count=5, reply_count=4, repost_count=3)
    public_get_thread = mock.AsyncMock(
        return_value=SimpleNamespace(thread=SimpleNamespace(post=post))
    )
    authenticated_get_thread = mock.AsyncMock()
    bot = AutonomousBlueskyBotV2.__new__(AutonomousBlueskyBotV2)
    bot.public_bluesky_client = SimpleNamespace(get_post_thread=public_get_thread)
    bot.bluesky_client = SimpleNamespace(get_post_thread=authenticated_get_thread)

    async def execute(fn, *args, **kwargs):
        return await fn(*args, **kwargs)

    bot._atproto_execute = execute

    result = asyncio.run(bot.analyze_post_performance(URI))

    assert result == {
        "likes": 5,
        "replies": 4,
        "reposts": 3,
        "engagement_rate": 12,
        "available": True,
    }
    public_get_thread.assert_awaited_once_with(uri=URI)
    authenticated_get_thread.assert_not_awaited()
