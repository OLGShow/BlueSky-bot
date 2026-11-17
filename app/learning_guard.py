#!/usr/bin/env python3
"""Learning KPI kill-switch (observe → degrade → block sync/retro).

Operational SafetyGovernor covers CB / budget / followers shock.
This guard covers *learning* health: credit mass, mean arm reward,
and top-arm monopoly. State is a rolling baseline on disk.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "state_path": "learning_guard_state.json",
    "min_credit_mass": 3.0,
    "baseline_min_samples": 5,
    "mean_reward_drop_pct": 0.35,
    "credit_mass_drop_pct": 0.50,
    "max_top_arm_share": 0.85,
}


@dataclass
class LearningGuardStatus:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    can_sync_config: bool = True
    can_apply_retro: bool = True
    metrics: dict[str, Any] = field(default_factory=dict)


def _utc_now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def extract_kpis(strategy_report: Mapping[str, Any] | None) -> dict[str, float]:
    """Derive scalar KPIs from a PolicyLearner.report()-shaped dict."""
    report = strategy_report if isinstance(strategy_report, dict) else {}
    arms = report.get("arms") or {}
    if not isinstance(arms, dict):
        arms = {}

    weighted_mean = 0.0
    trials_sum = 0.0
    top_share = 0.0
    weights = report.get("export_weights") or {}
    if isinstance(weights, dict) and weights:
        try:
            top_share = max(float(v) for v in weights.values())
        except (TypeError, ValueError):
            top_share = 0.0
    else:
        means = []
        for arm in arms.values():
            if not isinstance(arm, dict):
                continue
            try:
                means.append(float(arm.get("mean", 0.5)))
            except (TypeError, ValueError):
                continue
        if means:
            top_share = max(means)

    for arm in arms.values():
        if not isinstance(arm, dict):
            continue
        try:
            trials = float(arm.get("trials", 0.0))
            mean = float(arm.get("mean", 0.5))
        except (TypeError, ValueError):
            continue
        if trials <= 0:
            continue
        weighted_mean += mean * trials
        trials_sum += trials

    mean_reward = (weighted_mean / trials_sum) if trials_sum > 0 else 0.5
    try:
        credit_mass = float(report.get("total_credit_mass", 0.0) or 0.0)
    except (TypeError, ValueError):
        credit_mass = 0.0

    return {
        "mean_reward": round(mean_reward, 6),
        "credit_mass": round(credit_mass, 6),
        "top_arm_share": round(float(top_share or 0.0), 6),
        "arm_trials": round(trials_sum, 6),
    }


class LearningGuard:
    """Persist baseline KPIs and freeze sync/retro on degradation."""

    def __init__(self, params: Optional[Mapping[str, Any]] = None) -> None:
        raw = dict(_DEFAULTS)
        if params:
            raw.update(dict(params))
        self.enabled = bool(raw.get("enabled", True))
        self.state_path = str(raw.get("state_path") or _DEFAULTS["state_path"])
        self.min_credit_mass = float(raw.get("min_credit_mass", 3.0))
        self.baseline_min_samples = int(raw.get("baseline_min_samples", 5))
        self.mean_reward_drop_pct = float(raw.get("mean_reward_drop_pct", 0.35))
        self.credit_mass_drop_pct = float(raw.get("credit_mass_drop_pct", 0.50))
        self.max_top_arm_share = float(raw.get("max_top_arm_share", 0.85))

    def evaluate(
        self,
        strategy_report: Mapping[str, Any] | None,
        *,
        now: Optional[datetime] = None,
        persist: bool = True,
    ) -> LearningGuardStatus:
        metrics = extract_kpis(strategy_report)
        if not self.enabled:
            return LearningGuardStatus(ok=True, metrics=metrics)

        state = self._load_state()
        baseline = state.get("baseline") if isinstance(state.get("baseline"), dict) else {}
        samples = int(state.get("samples") or 0)
        reasons: list[str] = []
        can_sync = True
        can_retro = True

        credit = metrics["credit_mass"]
        soft: list[str] = []
        hard: list[str] = []

        # Soft: not enough data yet — block retro apply only (system still "ok").
        if credit < self.min_credit_mass:
            can_retro = False
            soft.append(f"credit_mass={credit:.3f}<{self.min_credit_mass}")

        if metrics["top_arm_share"] >= self.max_top_arm_share and credit >= self.min_credit_mass:
            can_sync = False
            can_retro = False
            hard.append(
                f"top_arm_share={metrics['top_arm_share']:.3f}>={self.max_top_arm_share}"
            )

        if samples >= self.baseline_min_samples and baseline:
            base_mean = _as_float(baseline.get("mean_reward"), 0.5)
            base_mass = _as_float(baseline.get("credit_mass"), 0.0)
            if base_mean > 0 and metrics["mean_reward"] < base_mean * (
                1.0 - self.mean_reward_drop_pct
            ):
                can_sync = False
                can_retro = False
                hard.append(
                    f"mean_reward_drop {metrics['mean_reward']:.4f}"
                    f"<{base_mean * (1.0 - self.mean_reward_drop_pct):.4f}"
                )
            if base_mass > 0 and metrics["credit_mass"] < base_mass * (
                1.0 - self.credit_mass_drop_pct
            ):
                # Credit mass should grow; a sharp drop means state wipe / bug.
                can_sync = False
                can_retro = False
                hard.append(
                    f"credit_mass_drop {metrics['credit_mass']:.3f}"
                    f"<{base_mass * (1.0 - self.credit_mass_drop_pct):.3f}"
                )

        if persist:
            self._update_baseline(state, metrics, now=_utc_now(now))

        reasons = hard + soft
        return LearningGuardStatus(
            ok=not hard,
            reasons=reasons,
            can_sync_config=can_sync,
            can_apply_retro=can_retro,
            metrics=metrics,
        )

    def _update_baseline(
        self,
        state: dict[str, Any],
        metrics: dict[str, float],
        *,
        now: datetime,
    ) -> None:
        samples = int(state.get("samples") or 0) + 1
        prev = state.get("baseline") if isinstance(state.get("baseline"), dict) else {}
        # Exponential moving baseline so one bad week does not reset forever.
        alpha = 0.2 if samples > 1 else 1.0
        baseline = {
            "mean_reward": _ema(prev.get("mean_reward"), metrics["mean_reward"], alpha),
            "credit_mass": max(
                _as_float(prev.get("credit_mass"), 0.0),
                metrics["credit_mass"],
            ),
            "top_arm_share": _ema(
                prev.get("top_arm_share"), metrics["top_arm_share"], alpha
            ),
            "updated_at": now.isoformat(),
        }
        payload = {
            "samples": samples,
            "baseline": baseline,
            "last_metrics": metrics,
            "updated_at": now.isoformat(),
        }
        self._save_state(payload)

    def _load_state(self) -> dict[str, Any]:
        if not os.path.isfile(self.state_path):
            return {}
        try:
            with open(self.state_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("learning_guard state load failed: %s", exc)
            return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        parent = os.path.dirname(os.path.abspath(self.state_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self.state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(state, handle, indent=2, ensure_ascii=False, default=str)
            os.replace(tmp, self.state_path)
        except OSError as exc:
            logger.warning("learning_guard state save failed: %s", exc)
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def _as_float(value: Any, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:
        return default
    return num


def _ema(prev: Any, current: float, alpha: float) -> float:
    prior = _as_float(prev, current)
    return round((1.0 - alpha) * prior + alpha * current, 6)
