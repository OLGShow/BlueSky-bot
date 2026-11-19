#!/usr/bin/env python3
"""MediaService — image upload + rich post embeds (thin-shell extract).

Must not import ``bluesky_bot_v2``. The bot remains the composition root and
wires :class:`MediaPorts`.
"""

from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional

from PIL import Image, ImageOps

from url_safety import UnsafeURLError

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 1_000_000
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000


def optimize_image_bytes(
    image_data: bytes, *, max_bytes: int = MAX_IMAGE_BYTES
) -> bytes:
    if len(image_data) <= max_bytes:
        return image_data
    with Image.open(io.BytesIO(image_data)) as source:
        if source.width * source.height > MAX_IMAGE_PIXELS:
            raise ValueError("image has too many pixels")
        source = ImageOps.exif_transpose(source)
        if source.mode in ("RGBA", "LA") or (
            source.mode == "P" and "transparency" in source.info
        ):
            rgba = source.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        else:
            image = source.convert("RGB")
        image.load()
    image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
    working = image
    for attempt in range(8):
        output = io.BytesIO()
        working.save(
            output,
            format="JPEG",
            quality=max(35, 85 - attempt * 7),
            optimize=True,
        )
        optimized = output.getvalue()
        if len(optimized) <= max_bytes:
            return optimized
        if attempt in (1, 3, 5):
            resized = working.copy()
            resized.thumbnail(
                (
                    max(1, int(working.width * 0.85)),
                    max(1, int(working.height * 0.85)),
                ),
                Image.Resampling.LANCZOS,
            )
            working = resized
    raise ValueError(f"image cannot be optimized below {max_bytes} bytes")


async def _read_limited(response: Any) -> bytes:
    body = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        body.extend(chunk)
        if len(body) > MAX_DOWNLOAD_BYTES:
            raise ValueError("image exceeds the 20 MiB download limit")
    return bytes(body)


@dataclass
class MediaPorts:
    """Dependencies for :class:`MediaService` (pragmatic callables)."""

    ensure_http: Callable[[], Awaitable[Any]]
    get_http_session: Callable[[], Any]
    media_upload_execute: Callable[..., Awaitable[Any]]
    upload_blob: Callable[[bytes], Any]
    validate_outbound_url: Callable[[str], str]
    create_post: Callable[..., Any]
    bump_errors: Callable[[], None]


class MediaService:
    """Download/upload images and build posts with image / link-preview embeds."""

    def __init__(self, ports: MediaPorts) -> None:
        self._ports = ports

    async def upload_image_to_bluesky(self, image_url: str) -> Optional[Dict]:
        """Download image + upload_blob via ``media_upload_execute`` (RETRY-003)."""
        try:
            try:
                image_url = self._ports.validate_outbound_url(image_url)
            except UnsafeURLError as e:
                logger.warning(f"⚠️ Unsafe image URL rejected: {e}")
                return None

            logger.info(f"📸 Загружаю изображение: {image_url}")

            async def _download_and_upload_once():
                await self._ports.ensure_http()
                session = self._ports.get_http_session()
                assert session is not None
                try:
                    async with session.get(image_url, timeout=30) as response:
                        if response.status == 429:
                            raise RuntimeError(
                                f"HTTP 429 rate limit downloading {image_url}"
                            )
                        if response.status >= 500:
                            raise RuntimeError(
                                f"HTTP {response.status} downloading {image_url}"
                            )
                        if response.status != 200:
                            raise RuntimeError(
                                f"HTTP {response.status}: failed to download "
                                f"image {image_url}"
                            )

                        content_length = response.headers.get("content-length")
                        if content_length and int(content_length) > MAX_DOWNLOAD_BYTES:
                            raise ValueError("image exceeds the 20 MiB download limit")
                        content_type = response.headers.get("content-type", "")
                        if not content_type.startswith("image/"):
                            raise ValueError(f"invalid content-type {content_type}")
                        image_data = await _read_limited(response)
                except asyncio.TimeoutError as e:
                    raise TimeoutError(
                        f"Image download timed out for {image_url}"
                    ) from e

                optimized = optimize_image_bytes(image_data)
                return await self._ports.upload_blob(optimized)

            blob_response = await self._ports.media_upload_execute(
                _download_and_upload_once
            )
            logger.info(f"✅ Изображение загружено: {blob_response.blob}")
            return blob_response.blob

        except Exception as e:
            logger.error(f"❌ Ошибка загрузки изображения: {e}")
            return None

    async def upload_image_data_to_bluesky(
        self, image_data: bytes
    ) -> Optional[Dict]:
        """Upload raw image bytes via ``media_upload_execute`` (RETRY-003)."""
        if not image_data:
            logger.warning("⚠️ Попытка загрузить пустые данные изображения.")
            return None
        try:
            if len(image_data) > MAX_DOWNLOAD_BYTES:
                raise ValueError("image exceeds the 20 MiB input limit")
            optimized = optimize_image_bytes(image_data)
            response = await self._ports.media_upload_execute(
                self._ports.upload_blob, optimized
            )
            logger.info("✅ Изображение успешно загружено в BlueSky")
            return response.blob
        except Exception as e:
            logger.error(f"❌ Ошибка загрузки данных изображения в BlueSky: {e}")
            self._ports.bump_errors()
            return None

    async def create_post_with_image(
        self,
        text: str,
        image_url: str,
        alt_text: str = "Изображение к посту",
    ) -> Any:
        """Create a post with an images embed (fallback to text-only)."""
        try:
            blob = await self.upload_image_to_bluesky(image_url)
            if not blob:
                logger.warning("⚠️ Создаю пост без изображения")
                return self._ports.create_post(text, content_type="news")

            post = self._ports.create_post(text, content_type="news")
            post.embed = {
                "$type": "app.bsky.embed.images",
                "images": [{"alt": alt_text, "image": blob}],
            }
            logger.info("✅ Пост с изображением создан")
            return post

        except Exception as e:
            logger.error(f"❌ Ошибка создания поста с изображением: {e}")
            return self._ports.create_post(text, content_type="news")

    async def create_post_with_link_preview(
        self,
        text: str,
        url: str,
        title: str,
        description: str,
        image_url: str = None,
    ) -> Any:
        """Create a post with an external link card (+ optional thumb)."""
        try:
            post = self._ports.create_post(text, content_type="news")
            post.url = url
            post.image_url = image_url

            external_data = {
                "uri": url,
                "title": title[:300],
                "description": description[:1000],
            }

            if image_url:
                blob = await self.upload_image_to_bluesky(image_url)
                if blob:
                    external_data["thumb"] = blob
                    logger.info("✅ Добавлено изображение к карточке ссылки")

            post.embed = {
                "$type": "app.bsky.embed.external",
                "external": external_data,
            }
            return post

        except Exception as e:
            logger.error(f"❌ Ошибка создания поста с карточкой: {e}")
            return self._ports.create_post(text, content_type="news")
