#!/usr/bin/env python3
"""Learning stack composition root (Wave 1–3 + closed-loop guard).

Owns construction of PolicyLearner, FormatBandit, EngagementLearner,
FollowerTracker, LlmRetro, SafetyGovernor, LearningGuard, HypothesisLedger,
and AgentDecisionLog.

Import rules:
- Must not import ``bluesky_bot_v2``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from agent_decision_log import AgentDecisionLog
from engagement_learner import (
    EngagementLearner,
    eligible_engagement_catch_up_checks,
)
from follower_tracker import FollowerTracker
from learning_guard import LearningGuard, LearningGuardStatus
from learning_hypotheses import HypothesisLedger, _parse_iso as _parse_iso_ts
from learning_public_report import write_weekly_reports
from llm_retro import LlmRetro
from policy_learner import (
    FORMAT_ARM_KEYS,
    PolicyLearner,
    eligible_catch_up_checks,
    eligible_format_catch_up_checks,
)
from safety_governor import SafetyGovernor, SafetyStatus

logger = logging.getLogger(__name__)


class LearningOrchestrator:
    """Holds learning-stack references; thin facades for safety + decision log."""

    def __init__(
        self,
        *,
        policy_learner: PolicyLearner,
        format_bandit: Optional[PolicyLearner],
        engagement_learner: EngagementLearner,
        follower_tracker: FollowerTracker,
        llm_retro: LlmRetro,
        safety_governor: SafetyGovernor,
        decision_log: AgentDecisionLog,
        config_path: str,
        learning_guard: Optional[LearningGuard] = None,
        hypothesis_ledger: Optional[HypothesisLedger] = None,
    ) -> None:
        self.policy_learner = policy_learner
        self.format_bandit = format_bandit
        self.engagement_learner = engagement_learner
        self.follower_tracker = follower_tracker
        self.llm_retro = llm_retro
        self.safety_governor = safety_governor
        self.decision_log = decision_log
        self.config_path = config_path
        self.learning_guard = learning_guard or LearningGuard({"enabled": False})
        self.hypothesis_ledger = hypothesis_ledger or HypothesisLedger()

    @classmethod
    def from_config(
        cls,
        config: dict,
        *,
        config_path: str,
        decision_log_path: str | None = None,
    ) -> "LearningOrchestrator":
        """Build the full learning stack from bot config."""
        cfg = config or {}
        lp = cfg.get("learning_parameters", {}) or {}
        state_path = lp.get("state_path", "learning_state.json")
        arms = list(cfg.get("post_strategies", {}).keys())
        boot = dict(cfg.get("post_strategies", {}))

        policy_learner = PolicyLearner.load(
            path=state_path,
            params=lp,
            arm_keys=arms,
            bootstrap_weights=boot,
        )
        policy_learner.sync_arms_with_config(arms, boot)

        follower_tracker = FollowerTracker(
            path=lp.get("followers_state_path", "learning_followers.json")
        )

        fl = cfg.get("format_learning", {}) or {}
        if fl.get("enabled", True):
            fmt_params = {**lp, **fl}
            if "max_arm_share_24h" in fl:
                fmt_params["max_arm_share_24h"] = fl["max_arm_share_24h"]
            format_bandit: Optional[PolicyLearner] = PolicyLearner.load(
                path=fl.get("state_path", "learning_state_format.json"),
                params=fmt_params,
                arm_keys=list(FORMAT_ARM_KEYS),
                bootstrap_weights={"format_a": 0.5, "format_b": 0.5},
            )
        else:
            format_bandit = None

        engagement_learner = EngagementLearner.load(cfg, base_params=lp)

        log_path = (
            decision_log_path
            if decision_log_path is not None
            else lp.get("decision_log_path", "reports/agent_decisions.jsonl")
        )
        decision_log = AgentDecisionLog(
            path=log_path,
            max_lines=int(lp.get("decision_log_max_lines", 10000)),
        )

        retro_cfg = cfg.get("llm_retro", {}) or {}
        llm_retro = LlmRetro(
            state_path=retro_cfg.get("state_path", "learning_retro_state.json"),
            report_dir=retro_cfg.get("report_dir", "reports"),
            dry_run=bool(retro_cfg.get("dry_run", False)),
            interval_days=int(retro_cfg.get("interval_days", 7) or 7),
        )

        safety_governor = SafetyGovernor(cfg.get("safety_governor", {}))
        learning_guard = LearningGuard(cfg.get("learning_guard", {}))
        hyp_cfg = cfg.get("llm_retro", {}) or {}
        hypothesis_ledger = HypothesisLedger(
            path=hyp_cfg.get("hypothesis_path", "reports/learning_hypotheses.jsonl"),
            review_days=int(hyp_cfg.get("review_days", 7) or 7),
        )

        return cls(
            policy_learner=policy_learner,
            format_bandit=format_bandit,
            engagement_learner=engagement_learner,
            follower_tracker=follower_tracker,
            llm_retro=llm_retro,
            safety_governor=safety_governor,
            decision_log=decision_log,
            config_path=config_path,
            learning_guard=learning_guard,
            hypothesis_ledger=hypothesis_ledger,
        )

    def safety_status(
        self,
        budget_summary: dict | None,
        circuit_open: dict[str, bool] | None,
        followers_delta_1h: float | None,
        consecutive_errors: int = 0,
        *,
        strategy_report: Mapping[str, Any] | None = None,
        persist_learning_guard: bool = False,
    ) -> SafetyStatus:
        """Operational SafetyGovernor + LearningGuard KPI gates."""
        status = self.safety_governor.evaluate(
            budget_summary=budget_summary,
            circuit_open=circuit_open,
            followers_delta_1h=followers_delta_1h,
            consecutive_errors=consecutive_errors,
        )
        report = strategy_report
        if report is None:
            try:
                report = self.policy_learner.report()
            except Exception:
                report = {}
        guard = self.learning_guard.evaluate(
            report, persist=persist_learning_guard
        )
        return self.merge_learning_guard(status, guard)

    @staticmethod
    def merge_learning_guard(
        status: SafetyStatus, guard: LearningGuardStatus
    ) -> SafetyStatus:
        reasons = list(status.reasons) + [
            f"learning:{r}" for r in (guard.reasons or [])
        ]
        return SafetyStatus(
            ok=status.ok and guard.ok,
            reasons=reasons,
            can_credit=status.can_credit,
            can_sync_config=status.can_sync_config and guard.can_sync_config,
            can_publish=status.can_publish,
            can_engagement=status.can_engagement,
            can_apply_retro=status.can_apply_retro and guard.can_apply_retro,
        )

    def build_weekly_snapshot(
        self,
        *,
        safety: SafetyStatus | None = None,
        retro: Mapping[str, Any] | None = None,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Unified strategy+format+engagement+guard snapshot for LLM/humans."""
        now_utc = now or datetime.now(timezone.utc)
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        strategy = {}
        fmt: dict[str, Any] = {}
        eng: dict[str, Any] = {}
        try:
            strategy = self.policy_learner.report()
        except Exception as exc:
            logger.warning("weekly snapshot strategy report failed: %s", exc)
        if self.format_bandit is not None:
            try:
                fmt = self.format_bandit.report()
            except Exception as exc:
                logger.warning("weekly snapshot format report failed: %s", exc)
        if self.engagement_learner is not None:
            try:
                eng = self.engagement_learner.report()
            except Exception as exc:
                logger.warning("weekly snapshot engagement report failed: %s", exc)

        guard_status = self.learning_guard.evaluate(strategy, persist=False)
        open_hyps = []
        hypotheses_summary: dict[str, Any] = {
            "total": 0,
            "open": 0,
            "overdue": 0,
            "oldest_overdue_days": 0.0,
            "expired": 0,
        }
        try:
            all_hyps = self.hypothesis_ledger.read_all()
            hypotheses_summary["total"] = len(all_hyps)
            hypotheses_summary["expired"] = sum(
                1 for h in all_hyps if h.get("status") == "expired"
            )
            open_all = [
                h
                for h in all_hyps
                if h.get("status") in ("applied", "proposed")
                and h.get("outcome") is None
            ]
            hypotheses_summary["open"] = len(open_all)
            overdue = []
            oldest_days = 0.0
            for hyp in open_all:
                review_at = _parse_iso_ts(hyp.get("review_at"))
                if review_at is None or review_at > now_utc:
                    continue
                overdue.append(hyp)
                age_days = (now_utc - review_at).total_seconds() / 86400.0
                oldest_days = max(oldest_days, age_days)
            hypotheses_summary["overdue"] = len(overdue)
            hypotheses_summary["oldest_overdue_days"] = round(oldest_days, 2)
            open_hyps = open_all[-20:]
        except Exception:
            open_hyps = []

        retro_age_days: Optional[float] = None
        try:
            retro_age_days = self.llm_retro.days_since_last_run(now=now_utc)
        except Exception:
            retro_age_days = None
        retro_interval = max(1, int(getattr(self.llm_retro, "interval_days", 7) or 7))
        retro_health = {
            "age_days": None if retro_age_days is None else round(retro_age_days, 2),
            "interval_days": retro_interval,
            "never_ran": retro_age_days is None,
            "overdue": bool(
                retro_age_days is not None
                and retro_age_days > retro_interval + 1
            ),
        }

        safety_payload = {}
        if safety is not None:
            safety_payload = {
                "ok": safety.ok,
                "reasons": list(safety.reasons),
                "can_sync_config": safety.can_sync_config,
                "can_apply_retro": safety.can_apply_retro,
                "can_credit": safety.can_credit,
            }

        return {
            "date": now_utc.date().isoformat(),
            "generated_at": now_utc.isoformat(),
            "strategy": strategy,
            "format": fmt,
            "engagement": eng,
            "learning_guard": {
                "ok": guard_status.ok,
                "reasons": list(guard_status.reasons),
                "can_sync_config": guard_status.can_sync_config,
                "can_apply_retro": guard_status.can_apply_retro,
                "metrics": dict(guard_status.metrics),
            },
            "safety": safety_payload,
            "retro": dict(retro or {}),
            "retro_health": retro_health,
            "hypotheses_open": open_hyps,
            "hypotheses_summary": hypotheses_summary,
        }

    def write_weekly_public_report(
        self,
        snapshot: Mapping[str, Any] | None = None,
        *,
        report_dir: str = "reports",
        now: Optional[datetime] = None,
    ) -> dict[str, str]:
        snap = snapshot or self.build_weekly_snapshot(now=now)
        return write_weekly_reports(snap, report_dir=report_dir, now=now)

    def hot_reload_learning_params(self, patch: Mapping[str, Any]) -> None:
        """Push allowlisted knobs into live learner param dicts."""
        if not patch:
            return
        for learner in (
            self.policy_learner,
            self.format_bandit,
            getattr(self.engagement_learner, "learner", None),
        ):
            if learner is None or not isinstance(getattr(learner, "params", None), dict):
                continue
            for key, value in patch.items():
                learner.params[key] = value

    def review_due_hypotheses(
        self,
        *,
        config: dict | None = None,
        mean_reward_drop_pct: float = 0.25,
        now: Optional[datetime] = None,
    ) -> list[dict[str, Any]]:
        """Review applied hypotheses; rollback on fail. Returns outcomes."""
        results: list[dict[str, Any]] = []
        # Dry-run proposals never get applied; close them once the window ends
        # instead of leaving them ``proposed`` forever.
        try:
            for entry in self.hypothesis_ledger.due_for_expiry(now=now):
                expired = self.hypothesis_ledger.mark_expired(
                    str(entry.get("id")),
                    reason="dry_run_not_applied",
                    now=now,
                )
                if not expired:
                    continue
                results.append(expired)
                try:
                    self.decision_log.log(
                        domain="learning",
                        action="hypothesis_expire",
                        arm=str(entry.get("id") or ""),
                        reason="dry_run_not_applied",
                        context={"patch": entry.get("patch") or {}},
                    )
                except Exception:
                    pass
        except Exception as exc:
            logger.warning("hypothesis expiry failed: %s", exc)
        try:
            metrics = self.learning_guard.evaluate(
                self.policy_learner.report(), persist=False
            ).metrics
        except Exception:
            metrics = {}
        for entry in self.hypothesis_ledger.due_for_review(now=now):
            outcome = self.hypothesis_ledger.review_against_metrics(
                entry, metrics, mean_reward_drop_pct=mean_reward_drop_pct
            )
            rolled = False
            if outcome == "fail" and entry.get("applied"):
                rolled = self.hypothesis_ledger.rollback_patch(
                    self.config_path, entry
                )
                if rolled and config is not None:
                    before = entry.get("before") or {}
                    lp = config.setdefault("learning_parameters", {})
                    if not isinstance(lp, dict):
                        lp = {}
                        config["learning_parameters"] = lp
                    for key, value in before.items():
                        lp[key] = value
                    self.hot_reload_learning_params(before)
            updated = self.hypothesis_ledger.mark_outcome(
                str(entry.get("id")),
                outcome,
                metrics=metrics,
                rolled_back=rolled,
                now=now,
            )
            if updated:
                results.append(updated)
                try:
                    self.decision_log.log(
                        domain="learning",
                        action="hypothesis_review",
                        arm=str(entry.get("id") or ""),
                        reason=outcome,
                        context={
                            "rolled_back": rolled,
                            "patch": entry.get("patch") or {},
                        },
                    )
                except Exception:
                    pass
        return results

    def log_pick(
        self,
        domain: str,
        action: str,
        learner: Optional[PolicyLearner] = None,
        arm: Optional[str] = None,
        reason: Optional[str] = None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> None:
        """Write one AgentDecisionLog line from learner meta or explicit reason."""
        log = self.decision_log
        if log is None:
            return
        meta = getattr(learner, "last_pick_meta", None) if learner else None
        resolved_reason = reason
        if not resolved_reason and isinstance(meta, dict):
            resolved_reason = meta.get("reason")
        resolved_arm = arm
        if resolved_arm is None and isinstance(meta, dict):
            resolved_arm = meta.get("arm")
        try:
            log.log(
                domain=domain,
                action=action,
                arm=resolved_arm or "",
                reason=resolved_reason or "thompson_or_epsilon",
                context=dict(context or {}),
            )
        except Exception as exc:
            logger.warning("decision_log failed: %s", exc)

    def apply_post_credits(
        self,
        post: dict,
        strategy_checks: list[str],
        format_checks: list[str],
        *,
        can_credit: bool,
        can_sync_config: bool,
        followers_delta: float | None = None,
        config: dict | None = None,
    ) -> dict:
        """Credit strategy + format for given check_ids. Mutates post rewarded lists.

        Returns ``{strategy_credited, format_credited, synced}``.
        If not ``can_credit``: return zeros (caller may log).
        """
        empty = {"strategy_credited": 0, "format_credited": 0, "synced": False}
        if not can_credit:
            return empty
        if not isinstance(post, dict):
            return empty

        strategy_credited = 0
        format_credited = 0
        synced = False

        strategy_key = post.get("strategy_key")
        likes = post.get("likes")
        reposts = post.get("reposts")
        replies = post.get("replies")
        rewarded = post.setdefault("rewarded_checks", [])
        if not isinstance(rewarded, list):
            rewarded = []
            post["rewarded_checks"] = rewarded

        for check_id in strategy_checks or []:
            if check_id in rewarded:
                continue
            if not strategy_key:
                continue
            ok = self.policy_learner.credit(
                strategy_key,
                likes,
                reposts,
                replies,
                check_id,
                followers_delta=followers_delta,
            )
            if ok:
                rewarded.append(check_id)
                strategy_credited += 1
                logger.info(
                    "🧠 PolicyLearner credit %s arm=%s likes=%s "
                    "reposts=%s replies=%s",
                    check_id,
                    strategy_key,
                    likes,
                    reposts,
                    replies,
                )

        ab_fmt = post.get("ab_format")
        if self.format_bandit is not None and ab_fmt and format_checks:
            fmt_rewarded = post.setdefault("format_rewarded_checks", [])
            if not isinstance(fmt_rewarded, list):
                fmt_rewarded = []
                post["format_rewarded_checks"] = fmt_rewarded
            for check_id in format_checks:
                if check_id in fmt_rewarded:
                    continue
                ok = self.format_bandit.credit(
                    ab_fmt,
                    likes,
                    reposts,
                    replies,
                    check_id,
                )
                if ok:
                    fmt_rewarded.append(check_id)
                    format_credited += 1
                    logger.info(
                        "🧠 FormatBandit credit %s arm=%s likes=%s "
                        "reposts=%s replies=%s",
                        check_id,
                        ab_fmt,
                        likes,
                        reposts,
                        replies,
                    )

        if strategy_credited > 0:
            # Refresh learning KPI baseline after real credit.
            try:
                self.learning_guard.evaluate(
                    self.policy_learner.report(), persist=True
                )
            except Exception as exc:
                logger.debug("learning_guard persist after credit failed: %s", exc)
            if can_sync_config and config is not None:
                self.policy_learner.sync_config_weights(self.config_path)
                config["post_strategies"] = self.policy_learner.export_weights()
                synced = True
            elif not can_sync_config:
                logger.info(
                    "🛡️ SafetyGovernor: config sync blocked"
                )
            self.policy_learner.save()

        if format_credited > 0 and self.format_bandit is not None:
            self.format_bandit.save()

        return {
            "strategy_credited": strategy_credited,
            "format_credited": format_credited,
            "synced": synced,
        }

    def credit_checks_for_post(
        self,
        post: dict,
        now,
        *,
        can_credit: bool,
        can_sync_config: bool,
        followers_delta: float | None = None,
        config: dict | None = None,
    ) -> dict:
        """Resolve eligible strategy+format checks, then :meth:`apply_post_credits`."""
        strategy_checks = eligible_catch_up_checks(post, now)
        format_checks = (
            eligible_format_catch_up_checks(post, now)
            if self.format_bandit is not None
            else []
        )
        if not strategy_checks and not format_checks:
            return {"strategy_credited": 0, "format_credited": 0, "synced": False}
        return self.apply_post_credits(
            post,
            strategy_checks,
            format_checks,
            can_credit=can_credit,
            can_sync_config=can_sync_config,
            followers_delta=followers_delta,
            config=config,
        )

    def apply_engagement_credits(
        self,
        action: dict,
        check_ids: list[str],
        likes,
        replies,
        reposts,
        *,
        can_credit: bool,
    ) -> int:
        """Credit engagement topic arms; mutate ``rewarded_checks``; save if any."""
        if not can_credit:
            return 0
        eng = self.engagement_learner
        if eng is None or not eng.enabled:
            return 0
        if not isinstance(action, dict):
            return 0

        topic = action.get("topic") or "_other"
        rewarded = action.setdefault("rewarded_checks", [])
        if not isinstance(rewarded, list):
            rewarded = []
            action["rewarded_checks"] = rewarded

        credited = 0
        for check_id in check_ids or []:
            if check_id in rewarded:
                continue
            ok = eng.credit(topic, likes, replies, reposts, check_id)
            if ok:
                rewarded.append(check_id)
                credited += 1
                logger.info(
                    "🧠 EngagementLearner credit %s topic=%s likes=%s "
                    "reposts=%s replies=%s",
                    check_id,
                    topic,
                    likes,
                    reposts,
                    replies,
                )

        if credited > 0:
            eng.save()
        return credited

    def credit_checks_for_action(
        self,
        action: dict,
        now,
        likes,
        replies,
        reposts,
        *,
        can_credit: bool,
    ) -> int:
        """Resolve eligible engagement checks, then :meth:`apply_engagement_credits`."""
        checks = eligible_engagement_catch_up_checks(action, now)
        if not checks:
            return 0
        return self.apply_engagement_credits(
            action,
            checks,
            likes,
            replies,
            reposts,
            can_credit=can_credit,
        )
