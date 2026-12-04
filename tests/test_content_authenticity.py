from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from content_authenticity import build_authenticity_prompt, validate_authenticity
from quality_pipeline import QualityPipeline, STAGE_AUTHENTICITY


class ContentAuthenticityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.now = date(2026, 11, 17)

    def test_rejects_unsupported_personal_experience(self) -> None:
        text = "After 10 years in tech, I learned that tools matter. #tech"
        self.assertIn(
            "unsupported_personal_experience",
            validate_authenticity(text, now=self.now),
        )

    def test_rejects_stale_prediction(self) -> None:
        issues = validate_authenticity("Prediction: By 2025, AI will change work.", now=self.now)
        self.assertEqual(["stale_prediction(2025)"], issues)

    def test_accepts_future_prediction_without_invented_experience(self) -> None:
        text = "By 2028, more developer tools may include local models. #AI"
        self.assertEqual([], validate_authenticity(text, now=self.now))

    def test_requires_source_for_percentage(self) -> None:
        self.assertIn(
            "unsourced_statistic",
            validate_authenticity("70% of teams use AI. #AI", now=self.now),
        )
        self.assertEqual(
            [],
            validate_authenticity(
                "70% in this survey: https://example.com/survey #AI",
                now=self.now,
            ),
        )

    def test_attached_source_url_satisfies_statistic_rule(self) -> None:
        self.assertEqual(
            [],
            validate_authenticity(
                "70% of teams use AI. #AI",
                now=self.now,
                source_url="https://example.com/report",
            ),
        )

    def test_named_attribution_satisfies_statistic_rule(self) -> None:
        self.assertEqual(
            [],
            validate_authenticity(
                "70% of teams use AI, according to Stanford HAI. #AI",
                now=self.now,
            ),
        )
        self.assertIn(
            "unsourced_statistic",
            validate_authenticity(
                "70% of teams use AI, according to the latest report. #AI",
                now=self.now,
            ),
        )

    def test_prompt_contains_date_and_personal_experience_ban(self) -> None:
        prompt = build_authenticity_prompt(now=self.now)
        self.assertIn("2026-11-17", prompt)
        self.assertIn("Do not invent or claim personal experience", prompt)

    def test_rejects_real_generated_personal_experience_variants(self) -> None:
        examples = (
            "I've been experimenting with a robotic arm for 3D printing. #3Dprinting",
            "I’ve noticed a shift in my creative process since using tools like Miro. #design",
            "I've recently started using a smart home assistant. #smarthome",
            "I have recently been using local models for experiments. #AI",
        )
        for text in examples:
            with self.subTest(text=text):
                self.assertIn(
                    "unsupported_personal_experience",
                    validate_authenticity(text, now=self.now),
                )

    def test_allows_opinion_without_claimed_experience(self) -> None:
        text = "I think local models can improve privacy for developers. #AI"
        self.assertEqual([], validate_authenticity(text, now=self.now))

    def test_guard_can_be_disabled(self) -> None:
        cfg = {"content_authenticity": {"enabled": False}}
        self.assertEqual([], validate_authenticity("After 10 years in tech", cfg, now=self.now))
        self.assertEqual("", build_authenticity_prompt(cfg, now=self.now))

    def test_pipeline_context_source_url_skips_statistic_block(self) -> None:
        from quality_pipeline import QualityContext

        pipeline = QualityPipeline({})
        result = pipeline.evaluate(
            "70% of teams use AI. #AI",
            QualityContext(
                source_url="https://example.com/report",
                run_gate=False,
                run_score=False,
            ),
        )
        self.assertTrue(result.ok, result.reason)

    def test_pipeline_uses_authenticity_stage(self) -> None:
        pipeline = QualityPipeline({})
        result = pipeline.evaluate(
            "After 10 years in tech, I learned this. #tech",
            SimpleNamespace(
                recent_posts=[],
                min_viral_score=None,
                min_combined_score=None,
                required_engagement_triggers=None,
                require_hashtags=None,
                run_authenticity=True,
                run_gate=True,
                run_score=True,
            ),
        )
        self.assertFalse(result.ok)
        self.assertEqual(STAGE_AUTHENTICITY, result.stage)


if __name__ == "__main__":
    unittest.main()
