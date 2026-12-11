#!/usr/bin/env python3
"""Viral hot-take + trending commentary strategies — ADR-001 / STRAT-010.

Extracts former ``AutonomousBlueskyBotV2._create_viral_hot_take`` and
``_create_trending_commentary`` behind :class:`~post_strategies.PostStrategy`
using :class:`~strategies.ports.ViralPostsPorts` /
:class:`~strategies.image_post.ImagePostHelper`.

Import rules:
- Must not import ``bluesky_bot_v2``.
- Composition root builds ports and registers instances under stable
  ``STRATEGY_NAME`` keys in the hybrid registry.
"""

from __future__ import annotations

import random
from typing import Any, Dict, Mapping, Optional, Sequence

from content_authenticity import build_authenticity_prompt

from .image_post import ImagePostHelper
from .ports import ViralPostsPorts


async def _resolve_trending_theme(
    ports: ViralPostsPorts,
) -> str:
    """Prefer live getTrends theme; else static TRENDING_THEMES."""
    picker = getattr(ports, "pick_trending_theme", None)
    if picker is not None:
        try:
            live = await picker()
            if live:
                return str(live)
        except Exception:
            pass
    return random.choice(list(TRENDING_THEMES))


async def _resolve_trending_context(
    ports: ViralPostsPorts,
) -> tuple[str, list[str]]:
    """Prefer trend label + what people post about it; else theme only."""
    provider = getattr(ports, "trending_context", None)
    if provider is not None:
        try:
            data = await provider()
        except Exception:
            data = None
        if isinstance(data, Mapping):
            theme = str(data.get("theme") or "").strip()
            posts = [
                " ".join(str(text).split())[:220]
                for text in (data.get("posts") or [])
                if str(text).strip()
            ]
            if theme:
                return theme, posts[:5]
    return await _resolve_trending_theme(ports), []

# Stable config / learning / A/B / registry keys (do not rename).
VIRAL_HOT_TAKE_STRATEGY_NAME = "_create_viral_hot_take"
TRENDING_COMMENTARY_STRATEGY_NAME = "_create_trending_commentary"

HOT_TAKE_TOPICS: Sequence[str] = (
    "AI replacing developers is overhyped",
    "Remote work is killing innovation",
    "Most startups fail because of ego, not market",
    "College degrees are becoming irrelevant in tech",
    "Open source is not sustainable long-term",
    "Crypto is just gambling with extra steps",
    "Social media algorithms are destroying creativity",
    "The metaverse was a $100B mistake",
)

TRENDING_THEMES: Sequence[str] = (
    "latest AI breakthrough",
    "tech layoffs",
    "startup funding news",
    "new programming language",
    "security breach",
    "platform changes",
    "industry controversy",
    "major acquisition",
    "economic changes",
    "regulatory changes in tech",
)


def _build_hot_take_prompt(selected_topic: str) -> str:
    return f"""
            Create a contrarian but thoughtful opinion about: "{selected_topic}"
            {build_authenticity_prompt()}

            Requirements:
            - Challenge one assumption without being offensive
            - Give concrete reasoning instead of unsupported facts
            - Use analysis, not fabricated personal experience
            - A debate question is optional
            - 180-250 characters max
            - Use no hashtag or at most 2 specific hashtags; avoid generic hashtag lists

            Format as JSON: {{"post_text": "...", "hashtags": "..."}}
            """


def _build_hot_take_fallback(selected_topic: str) -> Dict[str, str]:
    return {
        "post_text": (
            f"🔥 A contrarian view: {selected_topic}. The key trade-off is "
            "whether the benefits survive real-world constraints. #tech"
        ),
        "hashtags": "#analysis #tech #opinion",
    }


def _build_trending_prompt(
    selected_theme: str, context_posts: Sequence[str] = ()
) -> str:
    context = ""
    if context_posts:
        excerpts = "\n".join(f"            - {text}" for text in context_posts[:5])
        context = (
            "\n            What people are posting about it right now:\n"
            f"{excerpts}\n"
            "            Ground the post in this conversation; do not invent facts.\n"
        )
    return f"""
            Create ONE concise social post about the current Bluesky topic: "{selected_theme}".
            {build_authenticity_prompt()}
{context}            Tie it to tech, AI, creators, or culture without empty newsjacking.
            Return ONLY JSON with keys "post_text" and "hashtags".
            post_text: 180-230 chars, concrete angle, one clear implication.
            hashtags: empty or at most 2 specific English tags starting with #.
            """


def _build_trending_fallback(selected_theme: str) -> Dict[str, str]:
    return {
        "post_text": (
            f"Seeing a lot about {selected_theme}. The underrated angle: "
            "what it changes for builders and audiences next. What's your take?"
        ),
        "hashtags": "#discussion #tech #culture #trends",
    }


class ViralHotTakeStrategy:
    """Controversial hot-take post via ImagePostHelper + viral prompts port.

    Satisfies ``post_strategies.PostStrategy`` structurally (``async create``).
    """

    __slots__ = ("_ports", "_image")

    STRATEGY_NAME = VIRAL_HOT_TAKE_STRATEGY_NAME

    def __init__(self, ports: ViralPostsPorts) -> None:
        self._ports = ports
        self._image = ImagePostHelper(ports.image)

    async def create(self) -> Any:
        """Produce a viral hot-take post (image when generation succeeds)."""
        selected_topic = random.choice(list(HOT_TAKE_TOPICS))

        async def content_creator() -> Optional[Mapping[str, Any]]:
            # Parity with bot: call viral prompts even though the list is unused.
            self._ports.viral_prompts.generate()
            return await self._ports.content.generate(
                _build_hot_take_prompt(selected_topic),
                model_key="powerful",
            )

        async def fallback_creator() -> Dict[str, str]:
            return _build_hot_take_fallback(selected_topic)

        return await self._image.create(
            content_creator,
            f"controversial opinion about {selected_topic}",
            "viral_hot_take",
            fallback_creator,
        )


class TrendingCommentaryStrategy:
    """Trending-theme commentary post via ImagePostHelper.

    Satisfies ``post_strategies.PostStrategy`` structurally (``async create``).
    """

    __slots__ = ("_ports", "_image")

    STRATEGY_NAME = TRENDING_COMMENTARY_STRATEGY_NAME

    def __init__(self, ports: ViralPostsPorts) -> None:
        self._ports = ports
        self._image = ImagePostHelper(ports.image)

    async def create(self) -> Any:
        """Produce a trending commentary post (image when generation succeeds)."""
        selected_theme, context_posts = await _resolve_trending_context(self._ports)

        async def content_creator() -> Optional[Mapping[str, Any]]:
            return await self._ports.content.generate(
                _build_trending_prompt(selected_theme, context_posts),
                model_key="powerful",
            )

        async def fallback_creator() -> Dict[str, str]:
            return _build_trending_fallback(selected_theme)

        return await self._image.create(
            content_creator,
            f"trending news commentary about {selected_theme}",
            "trending_commentary",
            fallback_creator,
        )
