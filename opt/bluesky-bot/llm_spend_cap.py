#!/usr/bin/env python3
"""Hard monthly USD ceiling for paid LLM and image calls.

ActivityBudget counts ATProto write-points. This ledger counts dollars.
The estimate is persisted before the HTTP call, so a crash or a retry
loop cannot reset the meter. Generation is refused once
spent + in-flight + estimate would pass max_monthly_spend_usd.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

DEFAULT_MAX_MONTHLY_USD = 10.0
DEFAULT_TEXT_ESTIMATE_USD = 0.003
DEFAULT_IMAGE_ESTIMATE_USD = 0.02
DEFAULT_STATE_PATH = "llm_spend.json"
# A single usage.cost above this is treated as missing (poisoned / glitch field).
_MAX_SANE_USAGE_COST_USD = 1000.0


def extract_usage_cost_usd(usage: Any) -> Optional[float]:
    """Pull a non-negative USD cost from an OpenRouter ``usage`` object."""
    if not isinstance(usage, dict):
        return None
    for key in ("cost", "total_cost"):
        parsed = _as_usd(usage.get(key))
        if parsed is not None:
            return parsed
    details = usage.get("cost_details")
    if isinstance(details, dict):
        return _as_usd(details.get("upstream_inference_cost"))
    return None


def _as_usd(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num < 0 or num == float("inf"):
        return None
    if num > _MAX_SANE_USAGE_COST_USD:
        logger.error("Ignoring absurd usage cost %s", num)
        return None
    return num


def _month_key(now: datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    return now.strftime("%Y-%m")


@dataclass
class UsageMeter:
    """One in-flight paid call. HTTP layer records what was actually billed."""

    estimate: float
    billed_calls: int = 0
    known_cost_usd: float = 0.0
    known_cost_calls: int = 0
    settled: bool = False

    def note_billed(self) -> None:
        """A 2xx response was received (provider may have charged)."""
        self.billed_calls += 1

    def note_usage(self, usage: Any) -> None:
        cost = extract_usage_cost_usd(usage)
        if cost is None:
            return
        self.known_cost_usd += cost
        self.known_cost_calls += 1

    def charge_usd(self) -> float:
        """Known costs plus one estimate per 2xx that omitted usage.cost."""
        unknown = self.billed_calls - self.known_cost_calls
        if unknown < 0:
            unknown = 0
        return self.known_cost_usd + unknown * self.estimate


class MonthlySpendCap:
    """Persisted UTC-month spend ledger. Fail-closed if the file is unreadable."""

    def __init__(
        self,
        max_monthly_usd: float = DEFAULT_MAX_MONTHLY_USD,
        state_path: str = DEFAULT_STATE_PATH,
        text_estimate_usd: float = DEFAULT_TEXT_ESTIMATE_USD,
        image_estimate_usd: float = DEFAULT_IMAGE_ESTIMATE_USD,
        now: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.max_monthly_usd = _cap_amount(max_monthly_usd, DEFAULT_MAX_MONTHLY_USD)
        self.path = (state_path or DEFAULT_STATE_PATH).strip() or DEFAULT_STATE_PATH
        self.text_estimate_usd = _estimate_amount(
            text_estimate_usd, DEFAULT_TEXT_ESTIMATE_USD
        )
        self.image_estimate_usd = _estimate_amount(
            image_estimate_usd, DEFAULT_IMAGE_ESTIMATE_USD
        )
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.month = _month_key(self._now())
        self.spent = 0.0
        self.inflight = 0.0
        self.calls = 0
        self.blocked = 0
        self.previous_month: Optional[Dict[str, Any]] = None
        self._fail_closed = False
        self._lock = threading.Lock()
        self._load()

    @classmethod
    def from_mapping(cls, raw: Optional[Dict[str, Any]]) -> "MonthlySpendCap":
        cfg = raw if isinstance(raw, dict) else {}
        return cls(
            max_monthly_usd=_cap_amount(
                cfg.get("max_monthly_spend_usd", DEFAULT_MAX_MONTHLY_USD),
                DEFAULT_MAX_MONTHLY_USD,
            ),
            state_path=str(cfg.get("state_path") or DEFAULT_STATE_PATH),
            text_estimate_usd=_estimate_amount(
                cfg.get("text_estimate_usd", DEFAULT_TEXT_ESTIMATE_USD),
                DEFAULT_TEXT_ESTIMATE_USD,
            ),
            image_estimate_usd=_estimate_amount(
                cfg.get("image_estimate_usd", DEFAULT_IMAGE_ESTIMATE_USD),
                DEFAULT_IMAGE_ESTIMATE_USD,
            ),
        )

    def estimate_for(self, kind: str) -> float:
        if kind == "image":
            return self.image_estimate_usd
        return self.text_estimate_usd

    def begin(self, kind: str) -> Optional[UsageMeter]:
        """Reserve the estimate and persist it. None means do not call the API."""
        estimate = self.estimate_for(kind)
        with self._lock:
            if not self._reserve(estimate):
                return None
        return UsageMeter(estimate=estimate)

    def settle(self, meter: UsageMeter) -> float:
        """Replace the reservation with the real charge. Returns USD kept."""
        with self._lock:
            if meter.settled:
                return 0.0
            meter.settled = True
            try:
                self._roll()
                if meter.billed_calls <= 0:
                    self.inflight = max(0.0, self.inflight - meter.estimate)
                    kept = 0.0
                else:
                    charge = meter.charge_usd()
                    self.inflight = max(0.0, self.inflight - meter.estimate)
                    self.spent = max(0.0, self.spent + charge)
                    kept = charge
                self.spent = round(self.spent, 6)
                self.inflight = round(self.inflight, 6)
                self._save()
                logger.debug(
                    "OpenRouter spend settle kept=$%.6f month=$%.6f",
                    kept,
                    self.spent,
                )
                return round(kept, 6)
            except Exception as exc:
                logger.error(
                    "OpenRouter spend settle failed — blocking further paid calls: %s",
                    exc,
                )
                self._fail_closed = True
                return 0.0

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            self._roll()
            committed = self.spent + self.inflight
            if self._fail_closed:
                remaining = 0.0
            else:
                remaining = max(0.0, self.max_monthly_usd - committed)
            return {
                "month": self.month,
                "spent_usd": round(self.spent, 6),
                "inflight_usd": round(self.inflight, 6),
                "cap_usd": round(self.max_monthly_usd, 6),
                "blocked": self.blocked,
                "fail_closed": self._fail_closed,
                "remaining_usd": round(remaining, 6),
            }

    def _reserve(self, estimate: float) -> bool:
        try:
            self._roll()
            projected = self.spent + self.inflight + estimate
            if self._fail_closed or projected > self.max_monthly_usd + 1e-12:
                self.blocked += 1
                self._save()
                return False
            self.inflight = round(self.inflight + estimate, 6)
            self.calls += 1
            self._save()
            return True
        except Exception as exc:
            logger.error("OpenRouter spend reserve failed — blocking paid call: %s", exc)
            self._fail_closed = True
            return False

    def _roll(self) -> None:
        key = _month_key(self._now())
        if key == self.month:
            return
        self.previous_month = {"month": self.month, "spent_usd": round(self.spent, 6)}
        self.month = key
        self.spent = 0.0
        self.calls = 0
        self.blocked = 0

    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError("spend ledger is not an object")
            month = str(data.get("month") or "")
            spent = _as_usd(data.get("spent_usd"))
            inflight = _as_usd(data.get("inflight_usd")) or 0.0
            if spent is None or len(month) != 7:
                raise ValueError("spend ledger missing month or spent_usd")
            current = _month_key(self._now())
            # A crash mid-call left inflight on disk. Count it (do not drop it).
            if month == current:
                self.month = month
                self.spent = round(spent + inflight, 6)
            else:
                self.previous_month = {"month": month, "spent_usd": round(spent, 6)}
                self.month = current
                self.spent = round(inflight, 6)
            self.calls = int(data.get("calls") or 0)
            self.blocked = int(data.get("blocked") or 0)
            self.inflight = 0.0
        except Exception as exc:
            logger.error(
                "OpenRouter spend ledger %s is unreadable — blocking paid calls: %s",
                self.path,
                exc,
            )
            self._fail_closed = True

    def _save(self) -> None:
        if self._fail_closed:
            return
        payload = {
            "v": 1,
            "month": self.month,
            "spent_usd": round(self.spent, 6),
            "inflight_usd": round(self.inflight, 6),
            "calls": self.calls,
            "blocked": self.blocked,
            "cap_usd": round(self.max_monthly_usd, 6),
            "updated_at": self._now().isoformat(),
            "previous_month": self.previous_month,
        }
        parent = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            if os.path.exists(self.path):
                try:
                    shutil.copy2(self.path, self.path + ".bak")
                except OSError:
                    pass
            os.replace(tmp, self.path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            raise


def _cap_amount(value: Any, default: float) -> float:
    if value is None:
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        logger.warning("Invalid max_monthly_spend_usd %r — using %s", value, default)
        return default
    if num != num or num == float("inf"):
        return default
    if num < 0:
        return 0.0
    return num


def _estimate_amount(value: Any, default: float) -> float:
    """Estimates must stay > 0. A zero estimate would never trip the cap."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num or num <= 0 or num == float("inf"):
        return default
    return num
