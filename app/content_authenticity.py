"""Prompt rules and output checks for truthful, time-aware social posts."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from typing import Any, Mapping, Optional

PERSONAL_EXPERIENCE_PATTERNS = (
    re.compile(r"\bafter\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\+?\s+years\b", re.I),
    re.compile(r"\bin\s+my\s+\d+\+?\s+years\b", re.I),
    re.compile(
        r"\bi(?:['’]ve|\s+have)\s+(?:"
        r"(?:hired|managed|founded|built|led|worked|spent|seen|used|tried|switched|learned|noticed|started)\b|"
        r"(?:recently\s+)?been\s+(?:\w+ing|a|an|the)\b|"
        r"recently\s+(?:started|begun|noticed)\b"
        r")",
        re.I,
    ),
    re.compile(r"\bmy\s+(?:startup|company|team|clients?|career|daily\s+work)\b", re.I),
    re.compile(r"\bi\s+(?:once|recently)\b", re.I),
)
STALE_PREDICTION_RE = re.compile(r"\bby\s+(?:the\s+end\s+of\s+)?(\d{4})\b", re.I)
STATISTIC_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s?%")
SOURCE_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)
# A named source is weaker than a URL but still explicit attribution, e.g.
# "according to Reuters", "per the IEA report", "source: Stanford HAI".
SOURCE_ATTRIBUTION_RE = re.compile(
    r"(?:(?i:\baccording\s+to\b|\bas\s+reported\s+by\b|\bper\b|"
    r"\bsource\s*:))\s+(?:the\s+)?[A-Z][\w.&-]*"
)


def _today(now: Optional[datetime | date] = None) -> date:
    if now is None:
        return datetime.now(timezone.utc).date()
    if isinstance(now, datetime):
        if now.tzinfo is not None:
            now = now.astimezone(timezone.utc)
        return now.date()
    return now


def build_authenticity_prompt(
    config: Optional[Mapping[str, Any]] = None,
    *,
    now: Optional[datetime | date] = None,
) -> str:
    cfg = (config or {}).get("content_authenticity") or {}
    if not bool(cfg.get("enabled", True)):
        return ""
    profile = (config or {}).get("author_profile") or {}
    allow_personal = bool(profile.get("allow_personal_experience", False))
    if allow_personal:
        facts = json.dumps(profile.get("facts") or [], ensure_ascii=False)
        personal_rule = (
            "Use first-person experience only when it is explicitly supported "
            f"by these verified author facts: {facts}."
        )
    else:
        personal_rule = (
            "Do not invent or claim personal experience, credentials, employment, "
            "hiring history, clients, a company, a startup, or past actions. "
            "Write an observation or analysis instead."
        )
    return (
        f"Current UTC date: {_today(now).isoformat()}. "
        "Do not make predictions for dates in the past. "
        f"{personal_rule} "
        "Do not invent statistics or factual claims; include a source URL for "
        "any percentage or precise quantitative claim. Prefer a named example, "
        "tool, or qualitative detail over numbers when no source is available. "
        "Avoid repetitive template openers, generic calls to action, and "
        "excessive emojis."
    )


def validate_authenticity(
    text: str,
    config: Optional[Mapping[str, Any]] = None,
    *,
    now: Optional[datetime | date] = None,
    source_url: Optional[str] = None,
) -> list[str]:
    cfg = (config or {}).get("content_authenticity") or {}
    if not bool(cfg.get("enabled", True)):
        return []
    text = text or ""
    issues: list[str] = []
    profile = (config or {}).get("author_profile") or {}
    if (
        not bool(profile.get("allow_personal_experience", False))
        and any(pattern.search(text) for pattern in PERSONAL_EXPERIENCE_PATTERNS)
    ):
        issues.append("unsupported_personal_experience")
    if bool(cfg.get("block_stale_predictions", True)):
        current_year = _today(now).year
        stale = sorted({int(year) for year in STALE_PREDICTION_RE.findall(text) if int(year) < current_year})
        if stale:
            issues.append("stale_prediction(" + ",".join(map(str, stale)) + ")")
    if bool(cfg.get("block_unsourced_statistics", True)) and STATISTIC_RE.search(
        text
    ):
        has_source = bool(
            (source_url or "").strip()
            or SOURCE_RE.search(text)
            or SOURCE_ATTRIBUTION_RE.search(text)
        )
        if not has_source:
            issues.append("unsourced_statistic")
    return issues
