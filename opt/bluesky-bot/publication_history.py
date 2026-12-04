"""Durable publication and engagement-snapshot history (append-only JSONL)."""

from __future__ import annotations

import copy
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Union

logger = logging.getLogger(__name__)

DEFAULT_PATH = "reports/publication_events.jsonl"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_publication_events(
    path: Union[str, Path] = DEFAULT_PATH,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError as exc:
        if Path(path).exists():
            logger.warning("Publication history read failed: %s", exc)
    return events


def merge_publication_history(
    posts: Iterable[Mapping[str, Any]],
    events: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Merge ledger posts and retained memory by URI without losing snapshots."""
    events = [event for event in events if isinstance(event, Mapping)]
    merged: dict[str, dict[str, Any]] = {}

    def merge_post(post: Mapping[str, Any]) -> None:
        uri = str(post.get("uri") or "").strip()
        if not uri:
            return
        target = merged.setdefault(uri, {"uri": uri})
        old_snapshots = target.get("metric_snapshots")
        new_snapshots = post.get("metric_snapshots")
        target.update(copy.deepcopy(dict(post)))
        snapshots = dict(old_snapshots) if isinstance(old_snapshots, Mapping) else {}
        if isinstance(new_snapshots, Mapping):
            snapshots.update(copy.deepcopy(dict(new_snapshots)))
        if snapshots:
            target["metric_snapshots"] = snapshots

    for event in events:
        if event.get("type") in ("published", "backfill_post"):
            post = event.get("post")
            if isinstance(post, Mapping):
                merge_post(post)
    for post in posts:
        if isinstance(post, Mapping):
            merge_post(post)
    for event in events:
        if event.get("type") != "metric_snapshot":
            continue
        uri = str(event.get("uri") or "").strip()
        checkpoint = str(event.get("checkpoint") or "")
        snapshot = event.get("snapshot")
        if not uri or not checkpoint or not isinstance(snapshot, Mapping):
            continue
        post = merged.setdefault(uri, {"uri": uri})
        snapshots = post.setdefault("metric_snapshots", {})
        if not isinstance(snapshots, dict):
            snapshots = {}
            post["metric_snapshots"] = snapshots
        snapshots[checkpoint] = copy.deepcopy(dict(snapshot))
    return list(merged.values())


class PublicationHistory:
    """Best-effort event ledger; write failures never fail a confirmed publish."""

    def __init__(self, path: Union[str, Path] = DEFAULT_PATH) -> None:
        self.path = str(path or DEFAULT_PATH)

    def _append(self, event: Mapping[str, Any]) -> bool:
        try:
            parent = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(parent, exist_ok=True)
            payload = dict(event)
            payload.setdefault("ts", _utc_now_iso())
            payload.setdefault("recorded_at", _utc_now_iso())
            line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line)
            return True
        except Exception as exc:
            logger.warning("Publication history write failed: %s", exc)
            return False

    def read_events(self) -> list[dict[str, Any]]:
        return read_publication_events(self.path)

    def record_publication(self, post: Mapping[str, Any]) -> bool:
        uri = str(post.get("uri") or "").strip()
        if not uri:
            logger.warning("Publication history skipped event without URI")
            return False
        return self._append({
            "type": "published",
            "uri": uri,
            "post": dict(post),
        })

    def record_metric_snapshot(
        self,
        uri: str,
        checkpoint: str,
        snapshot: Mapping[str, Any],
    ) -> bool:
        if not str(uri or "").strip() or not checkpoint:
            return False
        return self._append({
            "type": "metric_snapshot",
            "ts": snapshot.get("observed_at") or _utc_now_iso(),
            "uri": str(uri),
            "checkpoint": str(checkpoint),
            "snapshot": dict(snapshot),
        })

    def backfill_posts(self, posts: Iterable[Mapping[str, Any]]) -> int:
        """Seed an entirely new ledger without representing old posts as new."""
        if self.read_events():
            return 0
        written = 0
        for post in posts:
            if not isinstance(post, Mapping) or not post.get("uri"):
                continue
            if self._append({
                "type": "backfill_post",
                "ts": post.get("timestamp") or post.get("created_at") or _utc_now_iso(),
                "uri": str(post["uri"]),
                "post": dict(post),
            }):
                written += 1
        return written
