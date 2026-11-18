"""Quality gates and persistent daily quota for substantive public replies."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from content_authenticity import validate_authenticity
from prompt_fence import UNTRUSTED_DATA_RULE, fence_untrusted

GENERIC_REPLY_RE = re.compile(
    r"^(?:great|nice|interesting|awesome|amazing|cool|good|well said|thanks|thank you|"
    r"totally agree|absolutely|spot on|love this|this resonates|makes sense)\b",
    re.I,
)
WORD_RE = re.compile(r"\b[a-zA-Z]{4,}\b")
STOP_WORDS = {
    "about", "after", "again", "because", "been", "before", "being", "could",
    "does", "from", "have", "into", "just", "more", "most", "much", "only",
    "other", "over", "should", "some", "such", "than", "that", "their", "them",
    "then", "there", "these", "they", "this", "through", "under", "very", "what",
    "when", "where", "which", "while", "with", "would", "your", "yours",
}


def _now(value: Optional[datetime] = None) -> datetime:
    ref = value or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return ref.astimezone(timezone.utc)


def build_reply_prompt(post_text: str, config: Optional[Mapping[str, Any]] = None) -> str:
    language = str((config or {}).get("language") or "en")
    return f"""Write one substantive {language} reply to the social post below.
Respond to a specific idea in the post with a useful addition, reasoned counterpoint,
or concrete follow-up question. Be conversational and concise (60-240 characters).
Do not praise the author, introduce yourself, use hashtags, mentions, emojis, links,
engagement bait, invented experience, statistics, or generic comments such as
'Great post', 'Interesting point', 'Thanks for sharing', or 'What do you think?'.
Output only the reply text.

{UNTRUSTED_DATA_RULE}
{fence_untrusted(post_text, limit=1200)}
"""


def validate_reply(
    reply: str,
    post_text: str,
    config: Optional[Mapping[str, Any]] = None,
) -> list[str]:
    text = " ".join((reply or "").strip().strip('"').split())
    if not text:
        return ["empty"]
    issues: list[str] = []
    if len(text) < 40:
        issues.append("too_short")
    if len(text) > 280:
        issues.append("too_long")
    if "@" in text:
        issues.append("mention")
    if "#" in text:
        issues.append("hashtag")
    if "http://" in text.lower() or "https://" in text.lower():
        issues.append("link")
    if GENERIC_REPLY_RE.search(text):
        issues.append("generic")
    source_words = {
        word.lower() for word in WORD_RE.findall(post_text or "")
        if word.lower() not in STOP_WORDS
    }
    reply_words = {
        word.lower() for word in WORD_RE.findall(text)
        if word.lower() not in STOP_WORDS
    }
    if source_words and not source_words.intersection(reply_words):
        issues.append("off_topic")
    issues.extend(validate_authenticity(text, config))
    return list(dict.fromkeys(issues))


class ReplyLedger:
    def __init__(self, path: str = "reply_engagement.json"):
        self.path = str(path)
        self.day: Optional[str] = None
        self.count = 0
        self.events: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            payload = json.loads(Path(self.path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(payload, dict):
            return
        self.day = payload.get("day")
        self.count = max(0, int(payload.get("count", 0) or 0))
        events = payload.get("events")
        if isinstance(events, list):
            self.events = [dict(row) for row in events if isinstance(row, dict)][-500:]

    def _roll_day(self, now: Optional[datetime] = None) -> str:
        day = _now(now).date().isoformat()
        if self.day != day:
            self.day = day
            self.count = 0
        return day

    def can_reply(self, daily_limit: int, *, now: Optional[datetime] = None) -> bool:
        self._roll_day(now)
        return self.count < max(0, int(daily_limit))

    def record(
        self,
        *,
        uri: str,
        author_did: str,
        topic: str,
        text: str,
        now: Optional[datetime] = None,
    ) -> None:
        ref = _now(now)
        day = self._roll_day(ref)
        self.events.append({
            "uri": uri,
            "author_did": author_did,
            "topic": topic,
            "text": text,
            "ts": ref.isoformat(),
        })
        self.events = self.events[-500:]
        self.count += 1
        parent = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({
                    "version": 1,
                    "day": day,
                    "count": self.count,
                    "events": self.events,
                }, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
