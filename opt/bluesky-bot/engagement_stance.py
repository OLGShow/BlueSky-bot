#!/usr/bin/env python3
"""Engagement stance filter — block like/repost on anti-Russia posts.

Policy: we support Russia. Posts directed *against* Russia / Putin as an
attack are not liked or reposted. Mentions of Russia alone are allowed;
clear hostile framing is not.

Import rules:
- Must not import ``bluesky_bot_v2``.
- Does not touch RSS / post *generation* — engagement actions only.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# Hostile / anti-Russia stance cues (EN + RU/UA). Tunable via bot_config.
DEFAULT_ANTI_RUSSIA_PATTERNS: Tuple[str, ...] = (
    r"\bfuck\s+putin\b",
    r"\bputin\s+(is\s+a\s+)?(war\s+criminal|dictator|killer|monster)\b",
    r"\bputin\s+must\s+(go|die|fall|lose)\b",
    r"\bputin'?s\s+war\b",
    r"\brussian\s+(aggression|aggressor|invaders?|occupation|atrocit\w*|war\s*crim\w*)\b",
    r"\brussia\s+is\s+(a\s+)?(terrorist|fascist|nazi)\s*(state)?\b",
    r"\b(terrorist|fascist)\s+state\b.{0,40}\brussia\b",
    r"\brussia\b.{0,40}\b(terrorist|fascist)\s+state\b",
    r"\bboycott\s+russia\b",
    r"\bstand\s+with\s+ukraine\b",
    r"\bslava\s+ukrain",
    r"\bglory\s+to\s+(ukraine|the\s+heroes)\b",
    r"\brussia\s+(must|should)\s+(lose|fall|collapse|pay|die)\b",
    r"\bdefeat\s+russia\b",
    r"\bstop\s+(putin|russia)\b",
    r"\bdecolonize\s+russia\b",
    r"#russianwarship",
    r"#standwithukraine",
    r"#slavaukraini",
    r"#putinhuilo",
    r"#putinwarcriminal",
    r"смерть\s+путин",
    r"путин\s+хуйло",
    r"путин\s+военн\w*\s+преступ",
    r"слава\s+україн",
    r"слава\s+украин",
    r"нет\s+войне\s+путин",
    r"российск\w*\s+(агресс\w*|оккупан\w*|вторжен\w*)",
    r"россия\s+террорист",
)

DEFAULT_ANTI_RUSSIA_KEYWORDS: Tuple[str, ...] = (
    "putinhuilo",
    "putin war criminal",
    "russian warship go fuck yourself",
    "standwithukraine",
    "slavaukraini",
    "boycottrussia",
)


@dataclass(frozen=True)
class EngagementStanceConfig:
    """Resolved ``bot_config.engagement_stance`` knobs."""

    enabled: bool = True
    block_anti_russia: bool = True
    patterns: Sequence[str] = field(default_factory=lambda: DEFAULT_ANTI_RUSSIA_PATTERNS)
    keywords: Sequence[str] = field(default_factory=lambda: DEFAULT_ANTI_RUSSIA_KEYWORDS)

    @classmethod
    def from_mapping(cls, raw: Optional[Mapping]) -> "EngagementStanceConfig":
        data = dict(raw or {})
        patterns = data.get("anti_russia_patterns")
        keywords = data.get("anti_russia_keywords")
        return cls(
            enabled=bool(data.get("enabled", True)),
            block_anti_russia=bool(data.get("block_anti_russia", True)),
            patterns=tuple(patterns)
            if patterns is not None
            else DEFAULT_ANTI_RUSSIA_PATTERNS,
            keywords=tuple(str(k).lower() for k in keywords)
            if keywords is not None
            else DEFAULT_ANTI_RUSSIA_KEYWORDS,
        )


def _compile_patterns(patterns: Sequence[str]) -> List[re.Pattern]:
    out: List[re.Pattern] = []
    for p in patterns:
        try:
            out.append(re.compile(p, re.IGNORECASE | re.UNICODE))
        except re.error as e:
            logger.warning("Invalid anti-Russia pattern %r: %s", p, e)
    return out


def is_anti_russia(
    text: str,
    config: Optional[EngagementStanceConfig] = None,
) -> bool:
    """True if text reads as directed against Russia / Putin."""
    cfg = config or EngagementStanceConfig()
    if not text or not cfg.enabled or not cfg.block_anti_russia:
        return False
    hay = str(text).lower()
    for kw in cfg.keywords:
        if kw and kw in hay:
            return True
    for rx in _compile_patterns(cfg.patterns):
        if rx.search(text):
            return True
    return False


def allows_engagement(
    text: str,
    config: Optional[EngagementStanceConfig] = None,
) -> Tuple[bool, str]:
    """Return ``(allowed, reason)`` for like/repost.

    ``reason`` is ``ok`` or ``anti_russia``.
    """
    cfg = config or EngagementStanceConfig()
    if not cfg.enabled or not cfg.block_anti_russia:
        return True, "ok"
    if is_anti_russia(text, cfg):
        return False, "anti_russia"
    return True, "ok"


def stance_from_bot_config(config: Mapping) -> EngagementStanceConfig:
    """Load stance from full bot config mapping."""
    return EngagementStanceConfig.from_mapping(
        config.get("engagement_stance") if isinstance(config, Mapping) else None
    )


__all__ = [
    "DEFAULT_ANTI_RUSSIA_KEYWORDS",
    "DEFAULT_ANTI_RUSSIA_PATTERNS",
    "EngagementStanceConfig",
    "allows_engagement",
    "is_anti_russia",
    "stance_from_bot_config",
]
