#!/usr/bin/env python3
"""Closed learning loop: hypotheses, rollback, weekly public report, retro prompt."""

from __future__ import annotations

import json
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

from learning_hypotheses import HypothesisLedger  # noqa: E402
from learning_orchestrator import LearningOrchestrator  # noqa: E402
from learning_public_report import render_what_we_learned, write_weekly_reports  # noqa: E402
from llm_retro import LlmRetro  # noqa: E402


class TestHypothesisLedger(unittest.TestCase):
    def test_record_and_due_review_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "bot_config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "learning_parameters": {"epsilon": 0.2, "reward_scale": 10},
                        "post_strategies": {"a": 1.0},
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            ledger = HypothesisLedger(
                path=str(Path(tmp) / "hyp.jsonl"), review_days=7
            )
            past = datetime.now(timezone.utc) - timedelta(days=8)
            entry = ledger.record(
                {"epsilon": 0.05},
                before={"epsilon": 0.2},
                baseline_metrics={"mean_reward": 0.7},
                applied=True,
                now=past,
            )
            # Simulate applied patch on disk, then force review_at into the past.
            mutated = json.loads(cfg.read_text(encoding="utf-8"))
            mutated["learning_parameters"]["epsilon"] = 0.05
            cfg.write_text(json.dumps(mutated, indent=2), encoding="utf-8")
            rows = ledger.read_all()
            rows[0]["review_at"] = past.isoformat()
            ledger._rewrite(rows)

            due = ledger.due_for_review()
            self.assertEqual(len(due), 1)
            outcome = ledger.review_against_metrics(
                due[0], {"mean_reward": 0.2}, mean_reward_drop_pct=0.25
            )
            self.assertEqual(outcome, "fail")
            ok = ledger.rollback_patch(str(cfg), due[0])
            self.assertTrue(ok)
            data = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertAlmostEqual(data["learning_parameters"]["epsilon"], 0.2)

            ledger.mark_outcome(entry["id"], "fail", rolled_back=True)
            again = ledger.due_for_review()
            self.assertEqual(again, [])


class TestPublicReport(unittest.TestCase):
    def test_markdown_and_files(self) -> None:
        snap = {
            "date": "2026-10-28",
            "strategy": {
                "total_credit_mass": 12,
                "export_weights": {"_create_quality_news_post": 0.4, "other": 0.3},
            },
            "format": {"export_weights": {"format_a": 0.6, "format_b": 0.4}},
            "engagement": {"export_weights": {"ai": 0.5}},
            "learning_guard": {
                "ok": True,
                "reasons": [],
                "can_sync_config": True,
                "can_apply_retro": True,
                "metrics": {"mean_reward": 0.55, "credit_mass": 12, "top_arm_share": 0.4},
            },
            "safety": {"reasons": []},
            "retro": {"patch": {"epsilon": 0.12}, "applied": False, "dry_run": True},
            "hypotheses_open": [],
        }
        md = render_what_we_learned(snap)
        self.assertIn("What we learned", md)
        self.assertIn("_create_quality_news_post", md)
        self.assertIn("epsilon", md)
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_weekly_reports(snap, report_dir=tmp)
            self.assertTrue(Path(paths["json"]).is_file())
            self.assertTrue(Path(paths["markdown"]).is_file())


class TestRetroPromptUsesSnapshot(unittest.TestCase):
    def test_prompt_includes_format_and_engagement(self) -> None:
        retro = LlmRetro()
        prompt = retro.build_prompt(
            {"total_credit_mass": 1},
            [],
            weekly_snapshot={
                "strategy": {"total_credit_mass": 9},
                "format": {"export_weights": {"format_a": 0.7}},
                "engagement": {"export_weights": {"ai": 0.4}},
                "learning_guard": {"can_apply_retro": False, "reasons": ["x"]},
            },
        )
        self.assertIn("format_a", prompt)
        self.assertIn('"ai"', prompt)
        self.assertIn("learning_guard", prompt)


class TestOrchestratorWeeklySnapshot(unittest.TestCase):
    def test_from_config_builds_guard_and_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bot_config.json"
            cfg = {
                "post_strategies": {"arm_a": 1.0},
                "learning_parameters": {
                    "state_path": str(Path(tmp) / "ls.json"),
                    "followers_state_path": str(Path(tmp) / "fol.json"),
                    "decision_log_path": str(Path(tmp) / "dec.jsonl"),
                    "min_settled_posts": 0,
                },
                "format_learning": {
                    "enabled": True,
                    "state_path": str(Path(tmp) / "fmt.json"),
                },
                "engagement_learning": {
                    "enabled": True,
                    "state_path": str(Path(tmp) / "eng.json"),
                },
                "relevance_settings": {"topic_groups": {"ai": {"keywords": ["ai"], "weight": 1}}},
                "llm_retro": {
                    "dry_run": True,
                    "state_path": str(Path(tmp) / "retro.json"),
                    "hypothesis_path": str(Path(tmp) / "hyp.jsonl"),
                },
                "learning_guard": {
                    "enabled": True,
                    "state_path": str(Path(tmp) / "guard.json"),
                    "min_credit_mass": 0,
                    "baseline_min_samples": 100,
                },
                "safety_governor": {"enabled": True},
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            orch = LearningOrchestrator.from_config(cfg, config_path=str(cfg_path))
            snap = orch.build_weekly_snapshot()
            self.assertIn("strategy", snap)
            self.assertIn("format", snap)
            self.assertIn("engagement", snap)
            self.assertIn("learning_guard", snap)
            paths = orch.write_weekly_public_report(snap, report_dir=tmp)
            self.assertTrue(Path(paths["markdown"]).read_text(encoding="utf-8"))


class TestMaybeRunWiringAst(unittest.TestCase):
    def test_bot_retro_checks_can_apply_retro(self) -> None:
        import ast

        tree = ast.parse((APP_DIR / "bluesky_bot_v2.py").read_text(encoding="utf-8"))
        found_sync = found_apply = found_hyp = found_weekly = False
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "maybe_run_llm_retro":
                src = ast.get_source_segment(
                    (APP_DIR / "bluesky_bot_v2.py").read_text(encoding="utf-8"), node
                ) or ""
                found_sync = "can_sync_config" in src
                found_apply = "can_apply_retro" in src
                found_hyp = "hypothesis" in src
                found_weekly = "write_weekly_public_report" in src or "what_we_learned" in src
        self.assertTrue(found_sync)
        self.assertTrue(found_apply)
        self.assertTrue(found_hyp)
        self.assertTrue(found_weekly)


if __name__ == "__main__":
    unittest.main()
