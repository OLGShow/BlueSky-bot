#!/usr/bin/env python3
"""W1: periodic retro guards and hypothesis lifecycle (expiry + health)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from learning_guard import LearningGuard  # noqa: E402
from learning_hypotheses import HypothesisLedger  # noqa: E402
from learning_orchestrator import LearningOrchestrator  # noqa: E402
from learning_public_report import render_what_we_learned  # noqa: E402
from llm_retro import LlmRetro  # noqa: E402

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _build_orchestrator(
    tmp: Path,
    *,
    ledger: HypothesisLedger,
    retro: LlmRetro,
) -> LearningOrchestrator:
    policy_learner = mock.Mock()
    policy_learner.report.return_value = {"arms": {}, "total_credit_mass": 0}
    engagement_learner = mock.Mock()
    engagement_learner.report.return_value = {}
    return LearningOrchestrator(
        policy_learner=policy_learner,
        format_bandit=None,
        engagement_learner=engagement_learner,
        follower_tracker=mock.Mock(),
        llm_retro=retro,
        safety_governor=mock.Mock(),
        decision_log=mock.Mock(),
        config_path=str(tmp / "bot_config.json"),
        learning_guard=LearningGuard({"enabled": False}),
        hypothesis_ledger=ledger,
    )


class TestLlmRetroGuards(unittest.TestCase):
    def test_interval_attempt_and_age(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            retro = LlmRetro(
                state_path=str(Path(tmp) / "retro.json"),
                report_dir=str(Path(tmp) / "reports"),
                interval_days=7,
            )
            self.assertTrue(retro.should_run(now=NOW))
            self.assertIsNone(retro.days_since_last_run(now=NOW))

            retro.mark_attempt(now=NOW)
            self.assertTrue(retro.attempted_today(now=NOW))
            self.assertFalse(
                retro.attempted_today(now=NOW + timedelta(days=1))
            )
            # An attempt without a completed run is still due next day.
            self.assertTrue(retro.should_run(now=NOW + timedelta(days=1)))

            retro.mark_ran(now=NOW)
            self.assertFalse(retro.should_run(now=NOW + timedelta(days=6)))
            self.assertTrue(retro.should_run(now=NOW + timedelta(days=7)))
            age = retro.days_since_last_run(now=NOW + timedelta(days=2))
            self.assertAlmostEqual(age, 2.0, places=3)

    def test_default_interval_honours_constructor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            retro = LlmRetro(
                state_path=str(Path(tmp) / "retro.json"),
                interval_days=3,
            )
            retro.mark_ran(now=NOW)
            self.assertFalse(retro.should_run(now=NOW + timedelta(days=2)))
            self.assertTrue(retro.should_run(now=NOW + timedelta(days=3)))
            # Explicit argument still wins.
            self.assertFalse(
                retro.should_run(
                    now=NOW + timedelta(days=3), interval_days=7
                )
            )


class TestProposedHypothesisExpiry(unittest.TestCase):
    def test_due_for_expiry_and_mark_expired(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = HypothesisLedger(
                path=str(Path(tmp) / "hyp.jsonl"), review_days=7
            )
            entry = ledger.record(
                {"epsilon": 0.05},
                before={"epsilon": 0.2},
                applied=False,
                now=NOW - timedelta(days=8),
            )
            due = ledger.due_for_expiry(now=NOW)
            self.assertEqual([h["id"] for h in due], [entry["id"]])
            self.assertEqual(ledger.due_for_review(now=NOW), [])

            updated = ledger.mark_expired(entry["id"], now=NOW)
            self.assertIsNotNone(updated)
            self.assertEqual(updated["status"], "expired")
            self.assertEqual(updated["outcome"], "expired")
            self.assertEqual(updated["expire_reason"], "dry_run_not_applied")
            self.assertEqual(ledger.due_for_expiry(now=NOW), [])
            self.assertEqual(len(ledger.read_all()), 1)

    def test_applied_hypothesis_is_not_expired(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = HypothesisLedger(
                path=str(Path(tmp) / "hyp.jsonl"), review_days=7
            )
            entry = ledger.record(
                {"epsilon": 0.05},
                before={"epsilon": 0.2},
                applied=True,
                now=NOW - timedelta(days=8),
            )
            self.assertEqual(ledger.due_for_expiry(now=NOW), [])
            self.assertEqual([h["id"] for h in ledger.due_for_review(now=NOW)], [entry["id"]])
            self.assertIsNone(ledger.mark_expired(entry["id"], now=NOW))
            rows = ledger.read_all()
            self.assertEqual(rows[0]["status"], "applied")

    def test_orchestrator_expires_and_reports_health(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ledger = HypothesisLedger(
                path=str(tmp_path / "hyp.jsonl"), review_days=7
            )
            entry = ledger.record(
                {"epsilon": 0.05},
                before={"epsilon": 0.2},
                applied=False,
                now=NOW - timedelta(days=8),
            )
            retro = LlmRetro(
                state_path=str(tmp_path / "retro.json"),
                report_dir=str(tmp_path / "reports"),
                interval_days=7,
            )
            retro.mark_ran(now=NOW - timedelta(days=9))
            orch = _build_orchestrator(tmp_path, ledger=ledger, retro=retro)

            results = orch.review_due_hypotheses(now=NOW)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["id"], entry["id"])
            self.assertEqual(results[0]["status"], "expired")
            self.assertEqual(ledger.due_for_expiry(now=NOW), [])

            snap = orch.build_weekly_snapshot(now=NOW)
            summary = snap["hypotheses_summary"]
            self.assertEqual(summary["expired"], 1)
            self.assertEqual(summary["open"], 0)
            self.assertEqual(summary["overdue"], 0)
            self.assertTrue(snap["retro_health"]["overdue"])
            self.assertAlmostEqual(
                snap["retro_health"]["age_days"], 9.0, places=2
            )

            md = render_what_we_learned(snap)
            self.assertIn("Hypothesis health", md)
            self.assertIn("retro overdue", md)

    def test_snapshot_counts_overdue_open_hypothesis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ledger = HypothesisLedger(
                path=str(tmp_path / "hyp.jsonl"), review_days=7
            )
            ledger.record(
                {"epsilon": 0.05},
                before={"epsilon": 0.2},
                applied=True,
                now=NOW - timedelta(days=3),
            )
            retro = LlmRetro(
                state_path=str(tmp_path / "retro.json"),
                interval_days=7,
            )
            retro.mark_ran(now=NOW)
            orch = _build_orchestrator(tmp_path, ledger=ledger, retro=retro)

            snap = orch.build_weekly_snapshot(
                now=NOW + timedelta(days=7)
            )
            summary = snap["hypotheses_summary"]
            self.assertEqual(summary["open"], 1)
            self.assertEqual(summary["overdue"], 1)
            self.assertGreater(summary["oldest_overdue_days"], 0)
            self.assertFalse(snap["retro_health"]["overdue"])


if __name__ == "__main__":
    unittest.main()
