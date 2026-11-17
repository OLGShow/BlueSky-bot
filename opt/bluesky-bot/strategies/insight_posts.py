#!/usr/bin/env python3
"""Personal insight + prediction strategies — ADR-001 / STRAT-008.

Implements former ``AutonomousBlueskyBotV2._create_personal_insight`` and
``_create_prediction_post`` behind :class:`~post_strategies.PostStrategy`
using :class:`~strategies.ports.ThemePostPorts` /
:class:`~strategies.image_post.ThemePostHelper` only.

Import rules:
- Must not import ``bluesky_bot_v2``.
- Composition root builds ports and registers instances under stable
  ``STRATEGY_NAME`` keys in the hybrid registry.

Viral/trending family lives in ``viral_posts`` (STRAT-010).
"""

from __future__ import annotations

from typing import Any, Dict, Sequence

from content_authenticity import build_authenticity_prompt

from .image_post import ThemePostHelper
from .ports import ThemePostPorts

# Stable config / learning / A/B / registry keys (do not rename).
PERSONAL_INSIGHT_STRATEGY_NAME = "_create_personal_insight"
PREDICTION_STRATEGY_NAME = "_create_prediction_post"

INSIGHT_AREAS: Sequence[str] = (
    "biggest career mistake",
    "counterintuitive business lesson",
    "overlooked skill for success",
    "industry secret nobody talks about",
    "expensive lesson learned",
    "myth everyone believes",
    "pattern in successful people",
    "red flag in startups",
    "undervalued technology",
    "overrated trend",
)

PREDICTION_AREAS: Sequence[str] = (
    "AI development",
    "remote work evolution",
    "crypto market direction",
    "tech industry consolidation",
    "programming languages future",
    "startup ecosystem changes",
    "social media platform wars",
    "economic tech impact",
    "cybersecurity threats",
    "developer tools evolution",
)


def _build_insight_prompt(selected_area: str) -> str:
    return f"""
            Create an observation-led insight post about: "{selected_area}"
            {build_authenticity_prompt()}

            Requirements:
            - Offer a concrete observation without presenting it as the author's life story
            - Use a clearly labeled hypothetical example when useful
            - Provide one actionable takeaway
            - Use a direct, reflective tone
            - A question is optional, not a repeated template
            - 220-280 characters

            Format as JSON: {{"post_text": "...", "hashtags": "..."}}
            """


def _build_insight_fallback(selected_area: str) -> Dict[str, str]:
    return {
        "post_text": (
            f"💭 A useful lens on {selected_area}: notice which assumption "
            "changes the decision, then test it on one small case. #insight"
        ),
        "hashtags": "#insight #analysis #lessons",
    }


def _build_prediction_prompt(selected_area: str) -> str:
    return f"""
            Create a specific, evidence-aware prediction about: "{selected_area}"
            {build_authenticity_prompt()}

            Requirements:
            - Set a future timeline relative to the supplied current date
            - Explain the reasoning and uncertainty
            - Include one concrete consequence
            - Invite substantive counter-arguments without a canned slogan
            - 250-280 characters
            - Use a confident but calibrated analytical tone

            Format as JSON: {{"post_text": "...", "hashtags": "..."}}
            """


def _build_prediction_fallback(selected_area: str) -> Dict[str, str]:
    return {
        "post_text": (
            f"🔮 Over the next two years, {selected_area} may reward adaptable "
            "workflows more than rigid plans. Which evidence would change your mind?"
        ),
        "hashtags": "#prediction #future #tech #analysis",
    }


class PersonalInsightStrategy:
    """Theme-list personal insight post via ThemePostHelper + image path.

    Satisfies ``post_strategies.PostStrategy`` structurally (``async create``).
    """

    __slots__ = ("_theme",)

    STRATEGY_NAME = PERSONAL_INSIGHT_STRATEGY_NAME

    def __init__(self, ports: ThemePostPorts) -> None:
        self._theme = ThemePostHelper(ports)

    async def create(self) -> Any:
        """Produce a personal-insight post (image when generation succeeds)."""
        return await self._theme.create(
            INSIGHT_AREAS,
            build_prompt=_build_insight_prompt,
            content_type="personal_insight",
            model_key="creative",
            build_fallback=_build_insight_fallback,
            image_topic=lambda area: f"personal insight about {area}",
        )


class PredictionStrategy:
    """Theme-list prediction post via ThemePostHelper + image path.

    Satisfies ``post_strategies.PostStrategy`` structurally (``async create``).
    """

    __slots__ = ("_theme",)

    STRATEGY_NAME = PREDICTION_STRATEGY_NAME

    def __init__(self, ports: ThemePostPorts) -> None:
        self._theme = ThemePostHelper(ports)

    async def create(self) -> Any:
        """Produce a bold prediction post (image when generation succeeds)."""
        return await self._theme.create(
            PREDICTION_AREAS,
            build_prompt=_build_prediction_prompt,
            content_type="prediction",
            model_key="powerful",
            build_fallback=_build_prediction_fallback,
            image_topic=lambda area: f"future prediction about {area}",
        )
