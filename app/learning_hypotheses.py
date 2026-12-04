#!/usr/bin/env python3
"""Hypothesis ledger for allowlisted learning_parameters patches.

Each applied (or proposed) retro patch becomes a hypothesis with a review
window. On review, compare baseline vs current KPIs; fail → rollback the
touched keys from the config ``.bak`` (or recorded ``before`` values).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

try:
    from state_service import AtomicConfigWriter
except ImportError:  # pragma: no cover
    AtomicConfigWriter = None  # type: ignore[misc, assignment]

from llm_retro import ALLOWLIST_KEYS, _clamp

logger = logging.getLogger(__name__)

DEFAULT_PATH = "reports/learning_hypotheses.jsonl"
DEFAULT_REVIEW_DAYS = 7


def _utc_now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class HypothesisLedger:
    """Append-only JSONL of learning hypotheses + review/rollback helpers."""

    def __init__(
        self,
        path: str = DEFAULT_PATH,
        review_days: int = DEFAULT_REVIEW_DAYS,
    ) -> None:
        self.path = str(path or DEFAULT_PATH)
        self.review_days = max(1, int(review_days or DEFAULT_REVIEW_DAYS))

    def record(
        self,
        patch: Mapping[str, Any],
        *,
        before: Mapping[str, Any],
        baseline_metrics: Mapping[str, Any] | None = None,
        applied: bool = False,
        source: str = "retro",
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        now_utc = _utc_now(now)
        clean_patch = {
            k: v
            for k, v in dict(patch or {}).items()
            if k in ALLOWLIST_KEYS and _clamp(k, v) is not None
        }
        entry = {
            "id": f"hyp-{now_utc.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}",
            "source": source,
            "patch": clean_patch,
            "before": {
                k: before.get(k)
                for k in clean_patch.keys()
                if k in (before or {})
            },
            "applied": bool(applied),
            "status": "applied" if applied else "proposed",
            "baseline_metrics": dict(baseline_metrics or {}),
            "created_at": now_utc.isoformat(),
            "review_at": (now_utc + timedelta(days=self.review_days)).isoformat(),
            "outcome": None,
            "reviewed_at": None,
        }
        self._append(entry)
        return entry

    def due_for_review(self, now: Optional[datetime] = None) -> list[dict[str, Any]]:
        now_utc = _utc_now(now)
        due: list[dict[str, Any]] = []
        for entry in self.read_all():
            if entry.get("status") not in ("applied",):
                continue
            if entry.get("outcome") is not None:
                continue
            review_at = _parse_iso(entry.get("review_at"))
            if review_at is None or now_utc >= review_at:
                due.append(entry)
        return due

    def due_for_expiry(self, now: Optional[datetime] = None) -> list[dict[str, Any]]:
        """Proposed hypotheses whose review window closed without being applied.

        Dry-run retro patches are never applied, so without this they would
        stay ``proposed`` forever.
        """
        now_utc = _utc_now(now)
        due: list[dict[str, Any]] = []
        for entry in self.read_all():
            if entry.get("status") != "proposed":
                continue
            if entry.get("outcome") is not None:
                continue
            review_at = _parse_iso(entry.get("review_at"))
            if review_at is None or now_utc >= review_at:
                due.append(entry)
        return due

    def mark_outcome(
        self,
        hypothesis_id: str,
        outcome: str,
        *,
        metrics: Mapping[str, Any] | None = None,
        rolled_back: bool = False,
        now: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        now_utc = _utc_now(now)
        updated: Optional[dict[str, Any]] = None
        rows = self.read_all()
        for row in rows:
            if row.get("id") != hypothesis_id:
                continue
            row["outcome"] = outcome
            row["reviewed_at"] = now_utc.isoformat()
            row["review_metrics"] = dict(metrics or {})
            row["rolled_back"] = bool(rolled_back)
            row["status"] = "rolled_back" if rolled_back else f"reviewed_{outcome}"
            updated = row
            break
        if updated is not None:
            self._rewrite(rows)
        return updated

    def mark_expired(
        self,
        hypothesis_id: str,
        *,
        reason: str = "dry_run_not_applied",
        now: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        """Expire a still-``proposed`` hypothesis past its review window."""
        now_utc = _utc_now(now)
        updated: Optional[dict[str, Any]] = None
        rows = self.read_all()
        for row in rows:
            if row.get("id") != hypothesis_id:
                continue
            if row.get("status") != "proposed" or row.get("outcome") is not None:
                continue
            row["outcome"] = "expired"
            row["expire_reason"] = str(reason)
            row["reviewed_at"] = now_utc.isoformat()
            row["review_metrics"] = {}
            row["rolled_back"] = False
            row["status"] = "expired"
            updated = row
            break
        if updated is not None:
            self._rewrite(rows)
        return updated

    def review_against_metrics(
        self,
        entry: Mapping[str, Any],
        current_metrics: Mapping[str, Any],
        *,
        mean_reward_drop_pct: float = 0.25,
    ) -> str:
        """Return ``pass`` / ``fail`` / ``inconclusive``."""
        baseline = entry.get("baseline_metrics") or {}
        try:
            base_mean = float(baseline.get("mean_reward"))
            cur_mean = float(current_metrics.get("mean_reward"))
        except (TypeError, ValueError):
            return "inconclusive"
        if base_mean <= 0:
            return "inconclusive"
        if cur_mean < base_mean * (1.0 - mean_reward_drop_pct):
            return "fail"
        return "pass"

    def rollback_patch(
        self,
        config_path: str,
        entry: Mapping[str, Any],
    ) -> bool:
        """Restore allowlisted keys from ``before`` (or config.bak learning_parameters)."""
        path = str(config_path)
        before = entry.get("before") if isinstance(entry.get("before"), dict) else {}
        patch_keys = list((entry.get("patch") or {}).keys())
        if not patch_keys:
            return False

        config = _load_json(path)
        if config is None:
            return False
        lp = config.get("learning_parameters")
        if not isinstance(lp, dict):
            lp = {}
            config["learning_parameters"] = lp

        restored_from_bak = False
        bak_lp: dict[str, Any] = {}
        bak = path + ".bak"
        if os.path.isfile(bak):
            bak_cfg = _load_json(bak)
            if isinstance(bak_cfg, dict):
                maybe = bak_cfg.get("learning_parameters")
                if isinstance(maybe, dict):
                    bak_lp = maybe
                    restored_from_bak = True

        touched = False
        needs_write = False
        for key in patch_keys:
            if key not in ALLOWLIST_KEYS:
                continue
            if key in before and before[key] is not None:
                value = before[key]
            elif restored_from_bak and key in bak_lp:
                value = bak_lp[key]
            else:
                continue
            clamped = _clamp(key, value)
            if clamped is None:
                continue
            touched = True
            if lp.get(key) != clamped:
                lp[key] = clamped
                needs_write = True

        if not touched:
            return False
        if not needs_write:
            return True
        return _atomic_write_config(path, config)

    def read_all(self) -> list[dict[str, Any]]:
        if not os.path.isfile(self.path):
            return []
        rows: list[dict[str, Any]] = []
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        rows.append(obj)
        except OSError as exc:
            logger.warning("hypothesis ledger read failed: %s", exc)
        return rows

    def _append(self, entry: dict[str, Any]) -> None:
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except OSError as exc:
            logger.warning("hypothesis ledger append failed: %s", exc)

    def _rewrite(self, rows: list[dict[str, Any]]) -> None:
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                for row in rows:
                    handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("hypothesis ledger rewrite failed: %s", exc)
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def _load_json(path: str) -> Optional[dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("config load failed (%s): %s", path, exc)
        return None


def _atomic_write_config(path: str, config: dict[str, Any]) -> bool:
    bak = path + ".bak"
    try:
        if os.path.isfile(path):
            shutil.copy2(path, bak)
        if AtomicConfigWriter is not None:
            AtomicConfigWriter.save(config, path)
        else:
            parent = os.path.dirname(os.path.abspath(path)) or "."
            os.makedirs(parent, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(config, handle, indent=2, ensure_ascii=False, default=str)
            os.replace(tmp, path)
        return True
    except OSError as exc:
        logger.error("config write failed (%s): %s", path, exc)
        return False
