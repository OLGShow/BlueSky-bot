from __future__ import annotations

import asyncio
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _install_hermetic_import_stubs() -> None:
    if "atproto" not in sys.modules:
        atproto_mod = types.ModuleType("atproto")
        atproto_mod.AsyncClient = mock.MagicMock
        atproto_mod.models = types.ModuleType("atproto.models")
        sys.modules["atproto"] = atproto_mod
        sys.modules["atproto.models"] = atproto_mod.models
    models = sys.modules["atproto"].models
    if not hasattr(models, "ComAtprotoRepoStrongRef"):
        models.ComAtprotoRepoStrongRef = SimpleNamespace(
            Main=lambda **kwargs: SimpleNamespace(**kwargs),
        )
    if not hasattr(models, "AppBskyFeedPost"):
        models.AppBskyFeedPost = SimpleNamespace(
            ReplyRef=lambda **kwargs: SimpleNamespace(**kwargs),
        )
    if "emoji" not in sys.modules:
        sys.modules["emoji"] = types.ModuleType("emoji")


_install_hermetic_import_stubs()

from bluesky_bot_v2 import AutonomousBlueskyBotV2
from bluesky_post_formatter import RichTextPost


class BotReplyFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.post_text = "How should Python API clients handle retries?"
        self.bot = AutonomousBlueskyBotV2.__new__(AutonomousBlueskyBotV2)
        self.bot.config = {
            "reply_engagement": {"language": "en"},
            "content_authenticity": {"enabled": True},
        }
        self.bot.recent_comments = []
        self.bot.commented_posts = set()
        self.bot.session_stats = {"comments_made": 0}
        self.bot.memory = SimpleNamespace(save=lambda: None)
        self.bot._sync_duplicate_caches_to_memory = lambda: None

    def test_generation_skips_generic_reply(self) -> None:
        async def generate(*args, **kwargs):
            return "Great post, thanks for sharing these Python API retry ideas!"

        self.bot.pollinations_ai = SimpleNamespace(generate_content=generate)
        result = asyncio.run(self.bot.generate_smart_comment(self.post_text))
        self.assertEqual("", result)

    def test_generation_accepts_substantive_reply(self) -> None:
        reply = (
            "For Python API retries, should clients prioritize rate-limit headers "
            "or consecutive failures when choosing a backoff?"
        )
        prompts = []

        async def generate(prompt, **kwargs):
            prompts.append(prompt)
            return reply

        self.bot.pollinations_ai = SimpleNamespace(generate_content=generate)
        result = asyncio.run(self.bot.generate_smart_comment(self.post_text))
        self.assertEqual(reply, result)
        self.assertIn("Write one substantive en reply", prompts[0])

    def _prepare_publish(self):
        calls = []

        async def create_post_async(text, auto_format=True):
            return RichTextPost(text=text)

        async def send_post(**kwargs):
            calls.append(kwargs)

        async def execute(operation, **kwargs):
            return await operation(**kwargs)

        self.bot.formatter = SimpleNamespace(create_post_async=create_post_async)
        self.bot.bluesky_client = SimpleNamespace(send_post=send_post)
        self.bot._atproto_execute = execute
        self.bot._enforce_bluesky_text_limit = lambda post, max_graphemes: post
        post = SimpleNamespace(post=SimpleNamespace(
            uri="at://parent",
            cid="parent-cid",
            author=SimpleNamespace(handle="author"),
            record=SimpleNamespace(
                text=self.post_text,
                reply=SimpleNamespace(root=SimpleNamespace(
                    uri="at://root", cid="root-cid",
                )),
            ),
        ))
        reply = (
            "For Python API retries, which signal should trigger a longer backoff: "
            "rate-limit headers or consecutive failures?"
        )
        return post, reply, calls

    def test_publish_preserves_thread_root(self) -> None:
        post, reply, calls = self._prepare_publish()
        self.assertTrue(asyncio.run(self.bot.reply_to_post(post, reply)))
        self.assertEqual("at://root", calls[0]["reply_to"].root.uri)
        self.assertEqual("at://parent", calls[0]["reply_to"].parent.uri)
        self.assertIn("at://parent", self.bot.commented_posts)

    def test_publish_success_is_not_lost_when_cache_save_fails(self) -> None:
        post, reply, calls = self._prepare_publish()

        def fail_save():
            raise OSError("disk unavailable")

        self.bot.memory.save = fail_save
        self.assertTrue(asyncio.run(self.bot.reply_to_post(post, reply)))
        self.assertEqual(1, len(calls))
        self.assertIn("at://parent", self.bot.commented_posts)

    def test_publish_rejects_generic_reply(self) -> None:
        post, _, calls = self._prepare_publish()
        generic = "Great post about Python API retries, thanks for sharing!"
        self.assertFalse(asyncio.run(self.bot.reply_to_post(post, generic)))
        self.assertEqual([], calls)


if __name__ == "__main__":
    unittest.main()
