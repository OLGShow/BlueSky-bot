from __future__ import annotations

import asyncio
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from follow_strategy import (
    CallableFollowPorts,
    FollowPolicy,
    FollowStrategyOrchestrator,
    should_follow_user,
)


def actor(**overrides):
    values = {
        "did": "did:candidate",
        "handle": "candidate",
        "description": "Python developer writing about API design",
        "followers_count": 100,
        "follows_count": 80,
        "posts_count": 30,
    }
    values.update(overrides)
    return types.SimpleNamespace(**values)


class StrictFollowPolicyTest(unittest.TestCase):
    def test_rejects_accounts_outside_quality_ranges(self) -> None:
        cases = (
            {"followers_count": 2},
            {"followers_count": 20000},
            {"posts_count": 4},
            {"follows_count": 500},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                ok, _ = should_follow_user(
                    actor(**overrides),
                    min_followers_count=10,
                    max_followers_count=10000,
                    min_posts_count=10,
                    max_following_ratio=3.0,
                )
                self.assertFalse(ok)

    def test_suggestions_skip_off_topic_profile(self) -> None:
        followed = []

        async def suggestions(*, limit=30):
            return types.SimpleNamespace(actors=[actor(description="coffee and travel")])

        async def profile(_did):
            return actor(description="coffee and travel")

        async def timeline(*, limit=30):
            return types.SimpleNamespace(feed=[])

        async def follow(**kwargs):
            followed.append(kwargs["did"])
            return True

        async def no_sleep(_seconds):
            return None

        ports = CallableFollowPorts(
            _get_suggestions=suggestions,
            _get_profile=profile,
            _get_timeline=timeline,
            _follow=follow,
            _update_relationship=lambda *args: None,
            _get_my_did=lambda: "did:me",
            _followed_users=set(),
            sleep=no_sleep,
        )
        policy = FollowPolicy(
            max_follows_per_pass=1,
            require_topic_match=True,
            topic_groups={"tech": {"keywords": ["python"], "weight": 1.0}},
        )
        count = asyncio.run(
            FollowStrategyOrchestrator(ports, policy=policy).from_suggestions()
        )
        self.assertEqual(0, count)
        self.assertEqual([], followed)


if __name__ == "__main__":
    unittest.main()
