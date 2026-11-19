"""Persistent outbound-follow outcomes and mature 48h/7d conversion reports."""

from __future__ import annotations

import json
import os
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

DEFAULT_STATE_PATH = "follow_outcomes.json"
MAX_EVENTS = 10_000


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime] = None) -> str:
    return (value or _utc_now()).isoformat()


def _parse(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _atomic_write(path: str, payload: Mapping[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _window_rate(events: list[Mapping[str, Any]], hours: int, now: datetime) -> dict[str, Any]:
    matured = []
    for event in events:
        followed = _parse(event.get("followed_at"))
        if followed is None or (now - followed).total_seconds() < hours * 3600:
            continue
        matured.append(event)
    converted = 0
    for event in matured:
        followed = _parse(event.get("followed_at"))
        follow_back = _parse(event.get("follow_back_at"))
        if followed and follow_back and (follow_back - followed).total_seconds() <= hours * 3600:
            converted += 1
    return {
        "matured": len(matured),
        "follow_back": converted,
        "rate": round(converted / len(matured), 4) if matured else None,
    }


def _retention_rate(
    events: list[Mapping[str, Any]], days: int, now: datetime
) -> dict[str, Any]:
    matured = []
    for event in events:
        follow_back = _parse(event.get("follow_back_at"))
        if follow_back is None or (now - follow_back).total_seconds() < days * 86400:
            continue
        matured.append(event)
    retained = 0
    for event in matured:
        follow_back = _parse(event.get("follow_back_at"))
        unfollowed = _parse(event.get("unfollowed_at"))
        if follow_back and (
            unfollowed is None
            or (unfollowed - follow_back).total_seconds() >= days * 86400
        ):
            retained += 1
    return {
        "matured": len(matured),
        "retained": retained,
        "rate": round(retained / len(matured), 4) if matured else None,
    }


class FollowOutcomeTracker:
    def __init__(self, path: str = DEFAULT_STATE_PATH):
        self.path = str(path)
        self.events: list[dict[str, Any]] = []
        self.updated_at: Optional[str] = None
        self.load()

    def load(self) -> None:
        path = Path(self.path)
        if not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        raw = payload.get("events") if isinstance(payload, dict) else None
        if isinstance(raw, list):
            self.events = [dict(row) for row in raw if isinstance(row, dict) and row.get("did")][-MAX_EVENTS:]
        self.updated_at = payload.get("updated_at") if isinstance(payload, dict) else None

    def save(self) -> None:
        _atomic_write(
            self.path,
            {
                "version": 1,
                "updated_at": self.updated_at or _iso(),
                "events": self.events[-MAX_EVENTS:],
            },
        )

    def record(
        self,
        did: str,
        *,
        source: str,
        reason: str,
        topic: str = "_other",
        followed_at: Optional[str] = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        did = str(did).strip()
        if not did:
            raise ValueError("did is required")
        for event in reversed(self.events):
            if event.get("did") == did and not event.get("unfollowed_at"):
                return event
        event = {
            "did": did,
            "source": str(source or "unknown"),
            "reason": str(reason or "unknown"),
            "topic": str(topic or "_other"),
            "followed_at": followed_at or _iso(),
            "follow_back_at": None,
            "unfollowed_at": None,
        }
        self.events.append(event)
        self.events = self.events[-MAX_EVENTS:]
        self.updated_at = event["followed_at"]
        if persist:
            self.save()
        return event

    def reconcile(
        self,
        current_followers: Iterable[str],
        *,
        now: Optional[datetime] = None,
        complete: bool = True,
        persist: bool = True,
    ) -> dict[str, int]:
        if not complete:
            return {"follow_back_new": 0, "unfollow_new": 0, "returned": 0}
        ref = now or _utc_now()
        stamp = _iso(ref)
        current = {str(did) for did in current_followers}
        counts = {"follow_back_new": 0, "unfollow_new": 0, "returned": 0}
        for event in self.events:
            is_follower = event.get("did") in current
            if is_follower:
                event.pop("unfollow_candidate_at", None)
                if not event.get("follow_back_at"):
                    event["follow_back_at"] = stamp
                    counts["follow_back_new"] += 1
                elif event.get("unfollowed_at"):
                    event["unfollowed_at"] = None
                    counts["returned"] += 1
            elif event.get("follow_back_at") and not event.get("unfollowed_at"):
                if event.get("unfollow_candidate_at"):
                    event["unfollowed_at"] = stamp
                    event.pop("unfollow_candidate_at", None)
                    counts["unfollow_new"] += 1
                else:
                    event["unfollow_candidate_at"] = stamp
        self.updated_at = stamp
        if persist:
            self.save()
        return counts

    def report(self, *, now: Optional[datetime] = None) -> dict[str, Any]:
        ref = now or _utc_now()
        events = list(self.events)
        by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
        by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for event in events:
            by_source[str(event.get("source") or "unknown")].append(event)
            by_topic[str(event.get("topic") or "_other")].append(event)

        def grouped(rows: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
            return {
                key: {
                    "events": len(group),
                    "follow_back_total": sum(bool(row.get("follow_back_at")) for row in group),
                    "follow_back_48h": _window_rate(group, 48, ref),
                    "follow_back_7d": _window_rate(group, 168, ref),
                    "retained_30d": _retention_rate(group, 30, ref),
                }
                for key, group in sorted(rows.items())
            }

        return {
            "updated_at": self.updated_at,
            "events_total": len(events),
            "follow_back_total": sum(bool(row.get("follow_back_at")) for row in events),
            "unfollowed_after_follow_back": sum(bool(row.get("unfollowed_at")) for row in events),
            "follow_back_48h": _window_rate(events, 48, ref),
            "follow_back_7d": _window_rate(events, 168, ref),
            "retained_30d": _retention_rate(events, 30, ref),
            "by_source": grouped(by_source),
            "by_topic": grouped(by_topic),
        }

    def write_daily_report(self, out_dir: str = "reports", *, now: Optional[datetime] = None) -> Path:
        ref = now or _utc_now()
        path = Path(out_dir) / f"follow_outcomes_{ref.date().isoformat()}.json"
        payload = self.report(now=ref)
        payload["date"] = ref.date().isoformat()
        _atomic_write(str(path), payload)
        return path
