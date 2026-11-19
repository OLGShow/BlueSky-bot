#!/usr/bin/env python3
"""Hermetic tests for MediaService (health/media/auth thin-shell extract)."""

from __future__ import annotations

import ast
import asyncio
import io
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from media_service import (  # noqa: E402
    MAX_DOWNLOAD_BYTES,
    MAX_IMAGE_BYTES,
    MediaPorts,
    MediaService,
)
from url_safety import UnsafeURLError  # noqa: E402


@dataclass
class _BlobResp:
    blob: Dict[str, Any] = field(default_factory=lambda: {"ref": "blob-1"})


@dataclass
class _Post:
    text: str
    content_type: str = "news"
    embed: Any = None
    url: Any = None
    image_url: Any = None


class _ChunkedContent:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def iter_chunked(self, chunk_size: int):
        for offset in range(0, len(self.data), chunk_size):
            yield self.data[offset : offset + chunk_size]


def _large_png() -> bytes:
    output = io.BytesIO()
    Image.effect_noise((2400, 1600), 100).convert("RGB").save(
        output, format="PNG", compress_level=0
    )
    data = output.getvalue()
    assert MAX_IMAGE_BYTES < len(data) <= MAX_DOWNLOAD_BYTES
    return data


class FakeMedia:
    def __init__(
        self,
        *,
        unsafe_url: bool = False,
        upload_ok: bool = True,
        empty_data_path: bool = False,
        download_data: bytes = b"PNGFAKEBYTES",
        declared_length: Optional[str] = None,
    ) -> None:
        self.unsafe_url = unsafe_url
        self.upload_ok = upload_ok
        self.empty_data_path = empty_data_path
        self.download_data = download_data
        self.declared_length = declared_length
        self.calls: List[str] = []
        self.uploaded: List[bytes] = []
        self.errors = 0
        self._session = MagicMock()

    def as_ports(self) -> MediaPorts:
        fake = self

        async def ensure_http():
            fake.calls.append("ensure_http")

        def validate(url: str) -> str:
            fake.calls.append(f"validate:{url}")
            if fake.unsafe_url:
                raise UnsafeURLError("blocked")
            return url

        async def upload_blob(data: bytes):
            fake.calls.append(f"upload_blob:{len(data)}")
            fake.uploaded.append(data)
            if not fake.upload_ok:
                raise RuntimeError("upload failed")
            return _BlobResp()

        async def media_upload_execute(fn, *args, **kwargs):
            fake.calls.append("media_upload_execute")
            if asyncio.iscoroutinefunction(fn):
                return await fn(*args, **kwargs)
            result = fn(*args, **kwargs)
            if asyncio.iscoroutine(result):
                return await result
            return result

        resp = AsyncMock()
        resp.status = 200
        resp.headers = {
            "content-type": "image/png",
            "content-length": fake.declared_length or str(len(fake.download_data)),
        }
        resp.content = _ChunkedContent(fake.download_data)
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=False)
        fake._session.get = MagicMock(return_value=resp)

        return MediaPorts(
            ensure_http=ensure_http,
            get_http_session=lambda: fake._session,
            media_upload_execute=media_upload_execute,
            upload_blob=upload_blob,
            validate_outbound_url=validate,
            create_post=lambda text, content_type="news": _Post(
                text=text, content_type=content_type
            ),
            bump_errors=lambda: setattr(fake, "errors", fake.errors + 1)
            or fake.calls.append("bump_errors"),
        )


class TestMediaServiceNoBotImport(unittest.TestCase):
    def test_module_has_no_bluesky_bot_v2_import(self) -> None:
        path = APP_DIR / "media_service.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("bluesky_bot_v2", alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertNotIn("bluesky_bot_v2", node.module or "")


class TestMediaServiceGates(unittest.TestCase):
    def test_unsafe_url_returns_none(self) -> None:
        fake = FakeMedia(unsafe_url=True)
        svc = MediaService(fake.as_ports())
        blob = asyncio.run(svc.upload_image_to_bluesky("http://evil.local/x.png"))
        self.assertIsNone(blob)
        self.assertNotIn("media_upload_execute", fake.calls)

    def test_empty_image_data_returns_none(self) -> None:
        fake = FakeMedia()
        svc = MediaService(fake.as_ports())
        blob = asyncio.run(svc.upload_image_data_to_bluesky(b""))
        self.assertIsNone(blob)
        self.assertNotIn("media_upload_execute", fake.calls)

    def test_declared_download_limit_rejects_without_upload(self) -> None:
        fake = FakeMedia(declared_length=str(MAX_DOWNLOAD_BYTES + 1))
        svc = MediaService(fake.as_ports())
        blob = asyncio.run(
            svc.upload_image_to_bluesky("https://cdn.example/too-large.png")
        )
        self.assertIsNone(blob)
        self.assertEqual(fake.uploaded, [])

    def test_streamed_download_limit_rejects_without_upload(self) -> None:
        fake = FakeMedia(
            download_data=b"x" * (MAX_DOWNLOAD_BYTES + 1), declared_length="1"
        )
        svc = MediaService(fake.as_ports())
        blob = asyncio.run(
            svc.upload_image_to_bluesky("https://cdn.example/too-large.png")
        )
        self.assertIsNone(blob)
        self.assertEqual(fake.uploaded, [])


class TestMediaServiceHappyPath(unittest.TestCase):
    def test_upload_image_data_happy(self) -> None:
        fake = FakeMedia()
        svc = MediaService(fake.as_ports())
        blob = asyncio.run(svc.upload_image_data_to_bluesky(b"raw-bytes"))
        self.assertEqual(blob, {"ref": "blob-1"})
        self.assertIn("media_upload_execute", fake.calls)
        self.assertIn("upload_blob:9", fake.calls)

    def test_create_post_with_image_happy(self) -> None:
        fake = FakeMedia()
        svc = MediaService(fake.as_ports())
        post = asyncio.run(
            svc.create_post_with_image("hello", "https://cdn.example/a.png")
        )
        self.assertIsNotNone(post)
        self.assertEqual(post.embed["$type"], "app.bsky.embed.images")
        self.assertEqual(post.embed["images"][0]["image"], {"ref": "blob-1"})

    def test_large_url_image_is_optimized_before_upload(self) -> None:
        fake = FakeMedia(download_data=_large_png())
        svc = MediaService(fake.as_ports())
        blob = asyncio.run(
            svc.upload_image_to_bluesky("https://cdn.example/large.png")
        )
        self.assertEqual(blob, {"ref": "blob-1"})
        self.assertEqual(len(fake.uploaded), 1)
        self.assertLessEqual(len(fake.uploaded[0]), MAX_IMAGE_BYTES)
        self.assertTrue(fake.uploaded[0].startswith(b"\xff\xd8"))

    def test_large_raw_image_is_optimized_before_upload(self) -> None:
        fake = FakeMedia()
        svc = MediaService(fake.as_ports())
        blob = asyncio.run(svc.upload_image_data_to_bluesky(_large_png()))
        self.assertEqual(blob, {"ref": "blob-1"})
        self.assertEqual(len(fake.uploaded), 1)
        self.assertLessEqual(len(fake.uploaded[0]), MAX_IMAGE_BYTES)
        self.assertTrue(fake.uploaded[0].startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()
