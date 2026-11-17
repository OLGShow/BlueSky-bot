#!/usr/bin/env python3
"""Learning KPI kill-switch hermetic tests."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from learning_guard import LearningGuard, extract_kpis  # noqa: E402
from learning_orchestrator import LearningOrchestrator  # noqa: E402
from safety_governor import SafetyStatus  # noqa: E402


def _report(mean_a=0.6, mean_b=0.4, mass=10.0, wa=0.6, wb=0.4, trials=10.0):
    return {
        "total_credit_mass": mass,
        "export_weights": {"arm_a": wa, "arm_b": wb},
        "arms": {
            "arm_a": {"mean": mean_a, "trials": trials, "alpha": 1, "beta": 1},
            "arm_b": {"mean": mean_b, "trials": trials, "alpha": 1, "beta": 1},
        },
    }


class TestExtractKpis(unittest.TestCase):
    def test_basic(self) -> None:
        k = extract_kpis(_report())
        self.assertAlmostEqual(k["credit_mass"], 10.0)
        self.assertAlmostEqual(k["top_arm_share"], 0.6)
        self.assertGreater(k["mean_reward"], 0.0)


class TestLearningGuard(unittest.TestCase):
    def test_blocks_retro_when_credit_mass_low(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            guard = LearningGuard(
                {
                    "enabled": True,
                    "state_path": str(Path(tmp) / "g.json"),
                    "min_credit_mass": 5,
                    "baseline_min_samples": 100,
                }
            )
            st = guard.evaluate(_report(mass=1.0), persist=False)
            self.assertFalse(st.can_apply_retro)
            self.assertTrue(st.can_sync_config)
            self.assertTrue(st.ok)  # soft gate — not a hard degradation
            self.assertTrue(any("credit_mass" in r for r in st.reasons))

    def test_blocks_on_top_arm_monopoly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            guard = LearningGuard(
                {
                    "enabled": True,
                    "state_path": str(Path(tmp) / "g.json"),
                    "min_credit_mass": 1,
                    "max_top_arm_share": 0.8,
                    "baseline_min_samples": 100,
                }
            )
            st = guard.evaluate(_report(wa=0.9, wb=0.1, mass=10), persist=False)
            self.assertFalse(st.can_sync_config)
            self.assertFalse(st.can_apply_retro)

    def test_mean_reward_drop_vs_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "g.json")
            guard = LearningGuard(
                {
                    "enabled": True,
                    "state_path": path,
                    "min_credit_mass": 1,
                    "baseline_min_samples": 2,
                    "mean_reward_drop_pct": 0.3,
                }
            )
            # Build baseline with healthy means.
            for _ in range(3):
                guard.evaluate(_report(mean_a=0.7, mean_b=0.7, mass=20), persist=True)
            st = guard.evaluate(
                _report(mean_a=0.2, mean_b=0.2, mass=20), persist=False
            )
            self.assertFalse(st.can_apply_retro)
            self.assertTrue(any("mean_reward_drop" in r for r in st.reasons))

    def test_merge_into_safety_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            guard = LearningGuard(
                {
                    "enabled": True,
                    "state_path": str(Path(tmp) / "g.json"),
                    "min_credit_mass": 50,
                    "baseline_min_samples": 100,
                }
            )
            g = guard.evaluate(_report(mass=1), persist=False)
            base = SafetyStatus(ok=True, can_apply_retro=True, can_sync_config=True)
            merged = LearningOrchestrator.merge_learning_guard(base, g)
            self.assertFalse(merged.can_apply_retro)
            self.assertTrue(any(r.startswith("learning:") for r in merged.reasons))


if __name__ == "__main__":
    unittest.main()
