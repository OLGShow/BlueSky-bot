#!/usr/bin/env python3
"""
OpenRouter adapter for BlueSky bot (OpenAI-compatible chat completions).
Drop-in replacement for PollinationsAI text generation.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import random
from typing import Any, Dict, Optional

import aiohttp

from http_identity import get_user_agent
from llm_spend_cap import MonthlySpendCap, UsageMeter
from prompt_fence import bind_untrusted, with_untrusted_rule
from resilience_service import RetryPolicy

logger = logging.getLogger(__name__)


class OpenRouterAI:
    """Text + image generation via OpenRouter; drop-in for PollinationsAI."""

    BASE_URL = "https://openrouter.ai/api/v1/chat/completions"
    IMAGE_URL = "https://openrouter.ai/api/v1/images"
    DEFAULT_MODEL = "openai/gpt-4o-mini"
    # google/gemini-2.5-flash-image via Images API ≈ $0.039/img (Dec 2026)
    DEFAULT_IMAGE_MODEL = "google/gemini-2.5-flash-image"

    # Role keys used by the bot → OpenRouter model ids
    MODELS = {
        "creative": "openai/gpt-4o-mini",
        "powerful": "openai/gpt-4o-mini",
        "smart": "openai/gpt-4o-mini",
        "coder": "openai/gpt-4o-mini",
        "reasoning": "openai/gpt-4o-mini",
        "fast": "openai/gpt-4o-mini",
        "search": "openai/gpt-4o-mini",
        "multilingual": "openai/gpt-4o-mini",
    }

    def __init__(
        self,
        api_key: Optional[str] = None,
        default_model: str = "creative",
        language: str = "en",
        model_id: Optional[str] = None,
        http_session: Optional[aiohttp.ClientSession] = None,
        retry_policy: Optional[RetryPolicy] = None,
        bot_config: Optional[Dict[str, Any]] = None,
        spend_cap: Optional[MonthlySpendCap] = None,
    ):
        self.api_key = (api_key or os.getenv("OPENROUTER_API_KEY") or "").strip()
        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY is required for OpenRouterAI")

        self.default_model_key = default_model
        self.language = language
        self.model_id = (model_id or os.getenv("OPENROUTER_MODEL") or self.DEFAULT_MODEL).strip()
        self.image_model_id = (
            os.getenv("OPENROUTER_IMAGE_MODEL") or self.DEFAULT_IMAGE_MODEL
        ).strip()
        self.image_quality = (os.getenv("OPENROUTER_IMAGE_QUALITY") or "low").strip().lower()
        # Optional bot config for http_identity UA; defaults if unset.
        self._bot_config: Optional[Dict[str, Any]] = bot_config
        # All bot roles use the configured OpenRouter model (default: gpt-4o-mini)
        self.MODELS = {k: self.model_id for k in type(self).MODELS}

        # Shared session: lifecycle owned by bot/http_session helpers (_owns_session=False).
        self._session: Optional[aiohttp.ClientSession] = None
        self._owns_session: bool = True
        if http_session is not None:
            self.set_http_session(http_session)
        # Outbound retries via injected RetryPolicy (RETRY-002); default if standalone.
        self._retry_policy: RetryPolicy = retry_policy or RetryPolicy(max_retries=3, retry_budget=10)
        spend_cfg = (bot_config or {}).get("openrouter_spend") if bot_config else None
        self.spend_cap: MonthlySpendCap = spend_cap or MonthlySpendCap.from_mapping(
            spend_cfg if isinstance(spend_cfg, dict) else None
        )
        self._spend_block_logged = False

        self.stats = {
            "requests_made": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "models_used": {},
            "images_generated": 0,
            "image_requests": 0,
            "image_failed": 0,
            "image_cost_usd": 0.0,
            "text_cost_usd": 0.0,
            "spend_blocked": 0,
        }

        logger.info(
            "OpenRouter adapter initialized (%s), text=%s, image=%s, quality=%s",
            language.upper(),
            self.model_id,
            self.image_model_id,
            self.image_quality,
        )

    def _get_model_name(self, model_key: str) -> str:
        return self.MODELS.get(model_key, self.model_id)

    def _auth_headers(self) -> Dict[str, str]:
        """Per-request headers (required when using injected shared session)."""
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": os.getenv(
                "OPENROUTER_HTTP_REFERER", "https://github.com/bluesky-bot"
            ),
            "X-Title": os.getenv("OPENROUTER_APP_TITLE", "BlueSky-Bot"),
            "User-Agent": get_user_agent(self._bot_config),
        }

    def set_http_session(self, session: Optional[aiohttp.ClientSession]) -> None:
        """Inject shared ClientSession; caller owns create/recreate/close.

        Pass ``None`` to detach shared session (private fallback may be created later).
        """
        if session is not None:
            self._session = session
            self._owns_session = False
        else:
            self._session = None
            self._owns_session = True

    def set_retry_policy(self, policy: Optional[RetryPolicy]) -> None:
        """Inject outbound RetryPolicy from composition root (RETRY-002)."""
        self._retry_policy = policy or RetryPolicy(max_retries=3, retry_budget=10)

    def configure_spend(self, bot_config: Optional[Dict[str, Any]]) -> None:
        """Apply ``openrouter_spend`` after bot_config.json is loaded."""
        self._bot_config = bot_config or self._bot_config
        raw = (bot_config or {}).get("openrouter_spend") if bot_config else None
        self.spend_cap = MonthlySpendCap.from_mapping(raw if isinstance(raw, dict) else None)
        self._spend_block_logged = False
        summary = self.spend_cap.summary()
        logger.info(
            "OpenRouter spend cap $%.2f/month (spent $%.4f, state=%s, fail_closed=%s)",
            summary["cap_usd"],
            summary["spent_usd"],
            self.spend_cap.path,
            summary["fail_closed"],
        )

    def _log_spend_blocked(self, kind: str) -> None:
        summary = self.spend_cap.summary()
        msg = (
            "OpenRouter monthly spend cap reached ($%.4f + inflight $%.4f / $%.2f, %s)"
            " — blocking %s"
            % (
                summary["spent_usd"],
                summary["inflight_usd"],
                summary["cap_usd"],
                summary["month"],
                kind,
            )
        )
        if summary.get("fail_closed"):
            msg = "OpenRouter spend ledger fail-closed — blocking " + kind
        if not self._spend_block_logged:
            self._spend_block_logged = True
            logger.error(msg)
        else:
            logger.warning(msg)

    async def get_session(self) -> aiohttp.ClientSession:
        if not self._owns_session:
            if self._session is None or self._session.closed:
                raise RuntimeError(
                    "Shared HTTP session is closed or unset; "
                    "lifecycle owner must inject a live ClientSession"
                )
            return self._session

        if self._session is None or self._session.closed:
            # Standalone / no injection: private session (not used when bot injects).
            timeout = aiohttp.ClientTimeout(total=120, connect=30)
            connector = aiohttp.TCPConnector(limit=10, limit_per_host=5)
            self._session = aiohttp.ClientSession(
                timeout=timeout,
                connector=connector,
                headers=self._auth_headers(),
            )
            self._owns_session = True
        return self._session

    @staticmethod
    def _aspect_ratio(width: int, height: int) -> str:
        if not width or not height:
            return "1:1"
        ratio = width / height
        if 0.9 <= ratio <= 1.1:
            return "1:1"
        if ratio >= 1.6:
            return "16:9"
        if ratio <= 0.65:
            return "9:16"
        if ratio >= 1.2:
            return "4:3"
        return "3:4"

    @staticmethod
    def _decode_image_b64(b64_value: str) -> Optional[bytes]:
        if not b64_value:
            return None
        raw = b64_value.strip()
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        try:
            return base64.b64decode(raw)
        except Exception:
            return None

    async def close_session(self) -> None:
        """Close private session only; shared sessions are owned by the injector."""
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _get_system_prompt(self, content_type: str = "general") -> str:
        if self.language == "ru":
            prompts = {
                "general": (
                    "Ты креативный помощник для социальных сетей. Пиши увлекательный, "
                    "продуманный контент на русском языке. Фокусируйся на технологиях, "
                    "инновациях и значимых дискуссиях для сообщества BlueSky."
                ),
                "comment": (
                    "Ты дружелюбный пользователь социальных сетей. Пиши короткие, "
                    "позитивные комментарии на русском языке с эмодзи. Будь искренним."
                ),
                "post": (
                    "Ты создатель контента для социальных сетей. Пиши на русском языке, "
                    "используй эмодзи, делай контент интересным для технической аудитории."
                ),
            }
        else:
            prompts = {
                "general": (
                    "You are a creative social media assistant. Write engaging, thoughtful "
                    "content in English for the BlueSky community (tech, innovation, discussion)."
                ),
                "comment": (
                    "You are a friendly social media user. Write short, positive comments "
                    "in English with emojis. Be authentic and engaging."
                ),
                "post": (
                    "You are a social media content creator. Write in English, use emojis, "
                    "make content engaging for a tech-savvy audience."
                ),
            }
        return prompts.get(content_type, prompts["general"])

    def _generate_fallback_content(self, prompt: str) -> str:
        prompt_lower = prompt.lower()
        if self.language == "ru":
            if "коммент" in prompt_lower or "ответ" in prompt_lower:
                options = ["Интересная мысль! 🤔", "Спасибо за пост! ✨", "Отличная точка зрения! 👍"]
            else:
                options = [
                    "🤖 Исследуем идеи в технологиях и инновациях! Что вас сегодня вдохновляет?",
                    "🚀 Каждый день — шанс узнать что-то новое. О чём думаете?",
                ]
        else:
            if "comment" in prompt_lower or "reply" in prompt_lower:
                options = ["Interesting point! 🤔", "Thanks for sharing! ✨", "Great insight! 👍"]
            else:
                options = [
                    "🤖 Exploring ideas in tech and innovation! What's exciting you today?",
                    "🚀 Every day is a chance to learn something new. What's on your mind?",
                ]
        return random.choice(options)

    async def generate_content(
        self,
        prompt: str,
        model_key: str = None,
        system_role: str = None,
        json_output: bool = False,
        seed: Optional[int] = None,
    ) -> str:
        model_key = model_key or self.default_model_key
        model_name = self._get_model_name(model_key)

        if not system_role:
            system_role = self._get_system_prompt("general")
        if json_output:
            system_role = (
                f"{system_role}\n\nReply with valid JSON only. "
                "No markdown fences, no commentary outside JSON."
            )

        messages = [
            {"role": "system", "content": system_role},
            {"role": "user", "content": prompt},
        ]
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": 0.7 if not json_output else 0.4,
            "max_tokens": 900 if json_output else 600,
        }
        if json_output:
            payload["response_format"] = {"type": "json_object"}
        if seed is not None:
            payload["seed"] = seed

        meter = self.spend_cap.begin("text")
        if meter is None:
            self.stats["spend_blocked"] += 1
            self._log_spend_blocked("text")
            return self._generate_fallback_content(prompt)

        self.stats["requests_made"] += 1
        try:
            logger.debug("OpenRouter request: model=%s json=%s", model_name, json_output)
            text = await self._chat_completion(payload, meter)
            if not text:
                raise RuntimeError("Empty response from OpenRouter")

            self.stats["successful_requests"] += 1
            self.stats["models_used"][model_name] = self.stats["models_used"].get(model_name, 0) + 1
            logger.info("OpenRouter OK (%s chars, model=%s)", len(text), model_name)
            return text.strip()
        except Exception as e:
            self.stats["failed_requests"] += 1
            logger.warning("OpenRouter error: %s", e)
            return self._generate_fallback_content(prompt)
        finally:
            self.stats["text_cost_usd"] += self.spend_cap.settle(meter)

    async def _chat_completion_once(
        self, payload: Dict[str, Any], meter: UsageMeter
    ) -> Optional[str]:
        """Single OpenRouter chat POST; raises on retryable / client HTTP errors."""
        session = await self.get_session()
        try:
            async with session.post(
                self.BASE_URL, json=payload, headers=self._auth_headers()
            ) as response:
                if 200 <= response.status < 300:
                    meter.note_billed()
                body = await response.text()
                if response.status == 429:
                    raise RuntimeError(f"HTTP 429 rate limit: {body[:200]}")
                if response.status >= 500:
                    raise RuntimeError(f"HTTP {response.status}: {body[:200]}")
                if response.status >= 400:
                    raise RuntimeError(f"HTTP {response.status}: {body[:200]}")

                data = await response.json(content_type=None)
                if not isinstance(data, dict):
                    logger.warning("OpenRouter chat payload is not an object")
                    return None
                meter.note_usage(data.get("usage"))
                choices = data.get("choices") or []
                if not choices:
                    logger.warning("OpenRouter empty choices: %s", body[:300])
                    return None
                message = choices[0].get("message") or {}
                content = message.get("content")
                if isinstance(content, list):
                    parts = []
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            parts.append(part.get("text") or "")
                        elif isinstance(part, str):
                            parts.append(part)
                    content = "".join(parts)
                return (content or "").strip() or None
        except asyncio.TimeoutError as e:
            raise TimeoutError("OpenRouter chat timed out") from e

    async def _chat_completion(
        self, payload: Dict[str, Any], meter: UsageMeter
    ) -> Optional[str]:
        """Chat completion with RetryPolicy (no ad-hoc sleep loops)."""
        try:
            return await self._retry_policy.execute(
                self._chat_completion_once, payload, meter
            )
        except Exception as e:
            logger.warning("OpenRouter chat exhausted / failed: %s", e)
            return None

    async def generate_comment(self, post_text: str, comment_style: str = "supportive") -> str:
        if self.language == "ru":
            style_prompts = {
                "supportive": "Напиши короткий поддерживающий комментарий к посту (макс. 80 символов).",
                "question": "Задай умный уточняющий вопрос к посту (макс. 80 символов).",
                "addition": "Дополни мысль из поста полезной информацией (макс. 80 символов).",
            }
        else:
            style_prompts = {
                "supportive": "Write a short supportive comment for this post (max 80 characters).",
                "question": "Ask a smart follow-up question about this post (max 80 characters).",
                "addition": "Add useful information to complement this post (max 80 characters).",
            }
        instruction = style_prompts.get(comment_style, style_prompts["supportive"])
        prompt = bind_untrusted(instruction, post_text, limit=200)
        return await self.generate_content(
            prompt=prompt,
            model_key="fast",
            system_role=with_untrusted_rule(self._get_system_prompt("comment")),
        )

    async def generate_post_content(self, topic: str, post_type: str = "general") -> str:
        if self.language == "ru":
            type_prompts = {
                "motivational": f"Создай мотивационный пост на тему '{topic}' (до 280 символов) с эмодзи",
                "news": f"Напиши информационный пост-новость о '{topic}' (до 280 символов)",
                "tip": f"Поделись полезным советом по теме '{topic}' (до 280 символов)",
                "question": f"Создай вопрос для обсуждения на тему '{topic}' (до 280 символов)",
                "general": f"Создай интересный пост на тему '{topic}' (до 280 символов) с эмодзи",
            }
        else:
            type_prompts = {
                "motivational": f"Create a motivational post about '{topic}' (up to 280 characters) with emojis",
                "news": f"Write an informative news post about '{topic}' (up to 280 characters)",
                "tip": f"Share a useful tip about '{topic}' (up to 280 characters)",
                "question": f"Create a discussion question about '{topic}' (up to 280 characters)",
                "general": f"Create an interesting post about '{topic}' (up to 280 characters) with emojis",
            }
        model_map = {
            "motivational": "creative",
            "news": "smart",
            "tip": "powerful",
            "question": "creative",
            "general": "creative",
        }
        return await self.generate_content(
            prompt=type_prompts.get(post_type, type_prompts["general"]),
            model_key=model_map.get(post_type, "creative"),
            system_role=self._get_system_prompt("post"),
        )

    async def generate_image_data(
        self,
        prompt: str,
        model: str = "dall-e-3",
        width: int = 1024,
        height: int = 1024,
        seed: Optional[int] = None,
    ) -> Optional[bytes]:
        """Generate image bytes via OpenRouter Image API (POST /api/v1/images)."""
        # Ignore legacy Pollinations model names like "dall-e-3"
        image_model = self.image_model_id
        if model and "/" in model and not model.startswith("dall"):
            image_model = model

        payload: Dict[str, Any] = {
            "model": image_model,
            "prompt": prompt,
            "aspect_ratio": self._aspect_ratio(width, height),
        }
        # gpt-image-* supports quality; keeps cost ~$0.002–0.009/image
        if self.image_quality and "gpt-image" in image_model:
            payload["quality"] = self.image_quality
        if seed is not None:
            payload["seed"] = seed
        # Prefer jpeg when model allows (smaller uploads to BlueSky)
        if "flux" in image_model or "riverflow" in image_model:
            payload["output_format"] = "jpeg"

        meter = self.spend_cap.begin("image")
        if meter is None:
            self.stats["spend_blocked"] += 1
            self._log_spend_blocked("image")
            return None

        self.stats["requests_made"] += 1
        self.stats["image_requests"] += 1
        try:
            logger.debug("OpenRouter image: model=%s prompt=%s...", image_model, prompt[:60])
            image_bytes = await self._generate_image(payload, meter)
            if not image_bytes:
                raise RuntimeError("Empty image payload from OpenRouter")

            self.stats["successful_requests"] += 1
            self.stats["images_generated"] += 1
            key = f"image_{image_model}"
            self.stats["models_used"][key] = self.stats["models_used"].get(key, 0) + 1
            charged = meter.charge_usd() if meter.billed_calls else None
            logger.info(
                "OpenRouter image OK (%s bytes, model=%s, cost=$%s)",
                len(image_bytes),
                image_model,
                f"{charged:.4f}" if charged is not None else "?",
            )
            return image_bytes
        except Exception as e:
            self.stats["failed_requests"] += 1
            self.stats["image_failed"] += 1
            logger.warning("OpenRouter image error: %s", e)
            return None
        finally:
            self.stats["image_cost_usd"] += self.spend_cap.settle(meter)

    async def _generate_image_once(
        self, payload: Dict[str, Any], meter: UsageMeter
    ) -> Optional[bytes]:
        """Single OpenRouter image POST; raises on retryable / client HTTP errors."""
        session = await self.get_session()
        try:
            async with session.post(
                self.IMAGE_URL, json=payload, headers=self._auth_headers()
            ) as response:
                if 200 <= response.status < 300:
                    meter.note_billed()
                body = await response.text()
                if response.status == 429:
                    raise RuntimeError(f"HTTP 429 rate limit: {body[:200]}")
                if response.status >= 500:
                    raise RuntimeError(f"HTTP {response.status}: {body[:200]}")
                if response.status >= 400:
                    raise RuntimeError(f"HTTP {response.status}: {body[:200]}")

                data = await response.json(content_type=None)
                if not isinstance(data, dict):
                    logger.warning("OpenRouter image payload is not an object")
                    return None
                meter.note_usage(data.get("usage"))
                items = data.get("data") or []
                if not items:
                    logger.warning("OpenRouter image empty data: %s", body[:300])
                    return None

                item = items[0] or {}
                b64 = item.get("b64_json") or item.get("b64") or ""
                if not b64 and item.get("url"):
                    async with session.get(item["url"]) as img_resp:
                        if img_resp.status == 200:
                            return await img_resp.read()
                        return None

                return self._decode_image_b64(b64)
        except asyncio.TimeoutError as e:
            raise TimeoutError("OpenRouter image timed out") from e

    async def _generate_image(
        self, payload: Dict[str, Any], meter: UsageMeter
    ) -> Optional[bytes]:
        """Image generation with RetryPolicy (no ad-hoc sleep loops)."""
        try:
            return await self._retry_policy.execute(self._generate_image_once, payload, meter)
        except Exception as e:
            logger.warning("OpenRouter image exhausted / failed: %s", e)
            return None

    def get_statistics(self) -> Dict[str, Any]:
        success_rate = 0.0
        if self.stats["requests_made"] > 0:
            success_rate = (self.stats["successful_requests"] / self.stats["requests_made"]) * 100
        image_requests = int(self.stats.get("image_requests", 0) or 0)
        image_failed = int(self.stats.get("image_failed", 0) or 0)
        image_fail_rate = (
            round(image_failed / image_requests, 4) if image_requests else 0.0
        )
        spend = self.spend_cap.summary()
        return {
            "requests_made": self.stats["requests_made"],
            "total_requests": self.stats["requests_made"],
            "successful_requests": self.stats["successful_requests"],
            "failed_requests": self.stats["failed_requests"],
            "success_rate": f"{success_rate:.1f}%",
            "images_generated": self.stats["images_generated"],
            "image_requests": image_requests,
            "image_failed": image_failed,
            "image_fail_rate": image_fail_rate,
            "image_cost_usd": round(self.stats.get("image_cost_usd", 0.0), 6),
            "text_cost_usd": round(self.stats.get("text_cost_usd", 0.0), 6),
            "spend_blocked": self.stats.get("spend_blocked", 0),
            "spend_usd_month": spend["spent_usd"],
            "spend_cap_usd": spend["cap_usd"],
            "spend_month": spend["month"],
            "spend_fail_closed": spend["fail_closed"],
            "models_used": self.stats["models_used"],
            "available_models": list(self.MODELS.keys()),
            "provider": "openrouter",
            "model": self.model_id,
            "image_model": self.image_model_id,
        }

    async def test_connection(self) -> bool:
        try:
            before_fail = self.stats["failed_requests"]
            text = await self.generate_content(
                prompt="Reply with exactly: pong",
                model_key="fast",
                system_role="Reply with one short token only.",
            )
            ok = bool(text) and self.stats["failed_requests"] == before_fail
            if ok:
                logger.info("OpenRouter connection OK (%r)", text[:40])
            else:
                logger.error("OpenRouter connection failed (empty or fallback)")
            return ok
        except Exception as e:
            logger.error("OpenRouter connection failed: %s", e)
            return False
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close_session()
