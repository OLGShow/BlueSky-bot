#!/usr/bin/env python3
"""Human-readable weekly learning narrative (no secrets)."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

try:
    from state_service import AtomicConfigWriter
except ImportError:  # pragma: no cover
    AtomicConfigWriter = None  # type: ignore[misc, assignment]

logger = logging.getLogger(__name__)


def _utc_now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _top_arms(report: Mapping[str, Any] | None, n: int = 3) -> list[tuple[str, float]]:
    if not isinstance(report, dict):
        return []
    weights = report.get("export_weights") or {}
    if not isinstance(weights, dict) or not weights:
        arms = report.get("arms") or {}
        scored = []
        for key, arm in (arms or {}).items():
            if isinstance(arm, dict):
                try:
                    scored.append((str(key), float(arm.get("mean", 0.0))))
                except (TypeError, ValueError):
                    continue
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:n]
    items = []
    for key, value in weights.items():
        try:
            items.append((str(key), float(value)))
        except (TypeError, ValueError):
            continue
    items.sort(key=lambda x: x[1], reverse=True)
    return items[:n]


def render_what_we_learned(snapshot: Mapping[str, Any]) -> str:
    """Markdown narrative from a weekly learning snapshot."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    day = snap.get("date") or _utc_now().date().isoformat()
    strategy = snap.get("strategy") or {}
    fmt = snap.get("format") or {}
    eng = snap.get("engagement") or {}
    guard = snap.get("learning_guard") or {}
    safety = snap.get("safety") or {}
    retro = snap.get("retro") or {}
    hypotheses = snap.get("hypotheses_open") or []

    lines = [
        f"# What we learned — {day}",
        "",
        "Automated weekly digest from the learning stack "
        "(strategy / format / engagement bandits).",
        "",
        "## Strategy arms",
    ]
    top = _top_arms(strategy)
    if top:
        for name, score in top:
            lines.append(f"- **{name}**: weight/mean `{score:.3f}`")
    else:
        lines.append("- (no strategy data yet)")
    lines.append(
        f"- credit_mass: `{strategy.get('total_credit_mass', 0)}`"
    )

    lines.extend(["", "## Format arms"])
    ftop = _top_arms(fmt)
    if ftop:
        for name, score in ftop:
            lines.append(f"- **{name}**: `{score:.3f}`")
    else:
        lines.append("- format learning disabled or empty")

    lines.extend(["", "## Engagement topics"])
    etop = _top_arms(eng)
    if etop:
        for name, score in etop:
            lines.append(f"- **{name}**: `{score:.3f}`")
    else:
        lines.append("- engagement learning empty")

    lines.extend(["", "## Safety / learning guard"])
    reasons = list(guard.get("reasons") or []) + list(safety.get("reasons") or [])
    if reasons:
        lines.append("- blocked: " + ", ".join(str(r) for r in reasons))
    else:
        lines.append("- clear")
    lines.append(
        f"- can_sync_config={guard.get('can_sync_config', safety.get('can_sync_config'))}"
        f", can_apply_retro={guard.get('can_apply_retro', safety.get('can_apply_retro'))}"
    )
    metrics = guard.get("metrics") or {}
    if metrics:
        lines.append(
            f"- KPIs: mean_reward=`{metrics.get('mean_reward')}` "
            f"top_arm=`{metrics.get('top_arm_share')}` "
            f"credit=`{metrics.get('credit_mass')}`"
        )

    lines.extend(["", "## Last retro"])
    health = snap.get("retro_health") or {}
    if health.get("age_days") is not None:
        lines.append(
            f"- last completed run: `{health.get('age_days')}` days ago "
            f"(interval={health.get('interval_days')}d)"
        )
    elif health:
        lines.append("- last completed run: never")
    if health.get("overdue"):
        lines.append("- **retro overdue**: no completed run within interval + 1 day")
    patch = retro.get("patch") or {}
    if patch:
        lines.append(f"- patch keys: `{', '.join(sorted(patch.keys()))}`")
        lines.append(f"- applied: `{retro.get('applied')}` dry_run=`{retro.get('dry_run')}`")
        if retro.get("skip_reason"):
            lines.append(f"- skip: {retro.get('skip_reason')}")
    else:
        lines.append("- no patch this week")

    summary = snap.get("hypotheses_summary") or {}
    if summary:
        lines.extend(["", "## Hypothesis health"])
        lines.append(
            f"- total=`{summary.get('total', 0)}` open=`{summary.get('open', 0)}` "
            f"overdue=`{summary.get('overdue', 0)}` expired=`{summary.get('expired', 0)}`"
        )
        oldest = float(summary.get("oldest_overdue_days") or 0.0)
        if oldest:
            lines.append(f"- oldest overdue: `{oldest:.1f}` days")

    lines.extend(["", "## Open hypotheses"])
    if hypotheses:
        for hyp in hypotheses[:10]:
            if not isinstance(hyp, dict):
                continue
            lines.append(
                f"- `{hyp.get('id')}` status=`{hyp.get('status')}` "
                f"review_at=`{hyp.get('review_at')}` "
                f"keys=`{', '.join((hyp.get('patch') or {}).keys())}`"
            )
    else:
        lines.append("- none")

    lines.append("")
    return "\n".join(lines)


def write_weekly_reports(
    snapshot: Mapping[str, Any],
    *,
    report_dir: str = "reports",
    now: Optional[datetime] = None,
) -> dict[str, str]:
    """Write JSON snapshot + markdown digest. Returns paths."""
    now_utc = _utc_now(now)
    day = now_utc.date().isoformat()
    os.makedirs(report_dir, exist_ok=True)
    json_path = os.path.join(report_dir, f"learning_weekly_{day}.json")
    md_path = os.path.join(report_dir, f"what_we_learned_{day}.md")

    payload = dict(snapshot)
    payload.setdefault("date", day)
    payload["generated_at"] = now_utc.isoformat()

    try:
        if AtomicConfigWriter is not None:
            AtomicConfigWriter.save(payload, json_path)
        else:
            with open(json_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, ensure_ascii=False, default=str)
    except OSError as exc:
        logger.warning("weekly snapshot write failed: %s", exc)

    markdown = render_what_we_learned(payload)
    try:
        with open(md_path, "w", encoding="utf-8") as handle:
            handle.write(markdown)
    except OSError as exc:
        logger.warning("what_we_learned write failed: %s", exc)

    return {"json": json_path, "markdown": md_path}
