#!/usr/bin/env python3
"""One-shot host smoke after learning closed-loop deploy."""
from __future__ import annotations

import json
from pathlib import Path

from learning_guard import LearningGuard, extract_kpis
from learning_hypotheses import HypothesisLedger
from learning_orchestrator import LearningOrchestrator
from learning_public_report import render_what_we_learned
from llm_retro import LlmRetro
from safety_governor import SafetyStatus

root = Path(__file__).resolve().parent
src = (root / "bluesky_bot_v2.py").read_text(encoding="utf-8")
assert "can_apply_retro" in src
assert "write_weekly_public_report" in src
assert "hypothesis_ledger" in src
assert "review_due_hypotheses" in src

orch_src = (root / "learning_orchestrator.py").read_text(encoding="utf-8")
assert "LearningGuard" in orch_src
assert "HypothesisLedger" in orch_src

cfg = json.loads((root / "bot_config.json").read_text(encoding="utf-8"))
etc = json.loads(Path("/etc/bluesky-bot/bot_config.json").read_text(encoding="utf-8"))
assert cfg["learning_guard"]["enabled"] is True
assert etc["learning_guard"]["max_top_arm_share"] == 0.85
assert cfg["llm_retro"]["hypothesis_path"]
assert cfg["llm_retro"]["dry_run"] is True

guard = LearningGuard(cfg["learning_guard"])
kpis = extract_kpis({"total_credit_mass": 10, "export_weights": {"a": 0.6}, "arms": {}})
assert "mean_reward" in kpis
st = guard.evaluate(
    {"total_credit_mass": 0, "export_weights": {}, "arms": {}}, persist=False
)
assert st.can_apply_retro is False

ledger = HypothesisLedger(path="/tmp/hyp_smoke.jsonl", review_days=7)
assert callable(ledger.record)

status = SafetyStatus(ok=True, can_apply_retro=True)
assert status.can_apply_retro is True

md = render_what_we_learned(
    {
        "date": "2026-10-28",
        "strategy": {"total_credit_mass": 1, "export_weights": {"x": 1.0}},
        "format": {},
        "engagement": {},
        "learning_guard": {"ok": True, "reasons": [], "metrics": {}},
        "safety": {},
        "retro": {},
        "hypotheses_open": [],
    }
)
assert "What we learned" in md

prompt = LlmRetro().build_prompt(
    {},
    [],
    weekly_snapshot={"format": {"export_weights": {"format_a": 1.0}}, "engagement": {}},
)
assert "format_a" in prompt

print("SMOKE_OK", {"guard_enabled": True, "dry_run": cfg["llm_retro"]["dry_run"]})
