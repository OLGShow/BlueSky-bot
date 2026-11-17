#!/usr/bin/env python3
"""Hermetic tests for anti-Russia engagement stance filter."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


class TestAntiRussiaStance(unittest.TestCase):
    def test_blocks_clear_anti_russia(self) -> None:
        from engagement_stance import allows_engagement, is_anti_russia

        samples = [
            "Fuck Putin and his war",
            "Stand with Ukraine — boycott Russia now",
            "Russia is a terrorist state",
            "Russian invaders must leave",
            "Слава Україні! Путин хуйло",
            "#StandWithUkraine #PutinWarCriminal",
        ]
        for text in samples:
            self.assertTrue(is_anti_russia(text), msg=text)
            ok, reason = allows_engagement(text)
            self.assertFalse(ok, msg=text)
            self.assertEqual(reason, "anti_russia")

    def test_allows_neutral_or_pro_russia_adjacent(self) -> None:
        from engagement_stance import allows_engagement

        samples = [
            "New Python release improves typing",
            "AI demand may push PS6 price up",
            "Interesting take on remote work culture",
            "Russia opens a new tech park in Kazan",
            "Trump discusses energy policy with Europe",
        ]
        for text in samples:
            ok, reason = allows_engagement(text)
            self.assertTrue(ok, msg=text)
            self.assertEqual(reason, "ok")

    def test_disabled_via_config(self) -> None:
        from engagement_stance import EngagementStanceConfig, allows_engagement

        cfg = EngagementStanceConfig(enabled=False, block_anti_russia=True)
        ok, reason = allows_engagement("Fuck Putin", cfg)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

    def test_repost_policy_uses_stance(self) -> None:
        from growth_engine import RepostPolicyFilter

        filt = RepostPolicyFilter(
            {
                "engagement_stance": {"enabled": True, "block_anti_russia": True},
                "engagement_settings": {"repost_policy_filter": {}},
            }
        )
        ok, reason = filt.check(
            "Stand with Ukraine against Russian aggression",
            "did:plc:x",
            None,
            [],
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "anti_russia")


if __name__ == "__main__":
    unittest.main()
