#!/usr/bin/env python3
"""W2: OpenRouter Images API parsing and default model."""

from __future__ import annotations

import base64
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from llm_spend_cap import UsageMeter  # noqa: E402
from openrouter_adapter import OpenRouterAI  # noqa: E402


class _FakeResponse:
    def __init__(self, status: int = 200, body: str = "", payload: dict | None = None):
        self.status = status
        self._body = body
        self._payload = payload

    async def text(self) -> str:
        return self._body

    async def json(self, content_type: str | None = None) -> dict:
        return self._payload if self._payload is not None else {}

    async def read(self) -> bytes:
        return self._body.encode()

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _FakeSession:
    def __init__(self, post: _FakeResponse, get: _FakeResponse | None = None):
        self._post = post
        self._get = get
        self.closed = False
        self.post_calls: list[dict] = []
        self.get_calls: list[str] = []

    def post(self, url, json=None, headers=None):  # noqa: A002 - aiohttp signature
        self.post_calls.append({"url": url, "json": json, "headers": headers})
        return self._post

    def get(self, url):
        self.get_calls.append(url)
        return self._get or _FakeResponse(404)


def _adapter(session: _FakeSession) -> OpenRouterAI:
    adapter = OpenRouterAI(api_key="test-key")
    adapter._owns_session = False
    adapter._session = session
    return adapter


class TestDefaultImageModel(unittest.TestCase):
    def test_default_is_images_api_compatible(self) -> None:
        self.assertEqual(
            OpenRouterAI.DEFAULT_IMAGE_MODEL, "google/gemini-2.5-flash-image"
        )

    def test_env_override_and_empty_falls_back(self) -> None:
        with mock.patch.dict(
            os.environ, {"OPENROUTER_API_KEY": "x", "OPENROUTER_IMAGE_MODEL": ""}
        ):
            adapter = OpenRouterAI(api_key="test-key")
            self.assertEqual(
                adapter.image_model_id, OpenRouterAI.DEFAULT_IMAGE_MODEL
            )
        with mock.patch.dict(
            os.environ,
            {"OPENROUTER_API_KEY": "x", "OPENROUTER_IMAGE_MODEL": "custom/model"},
        ):
            adapter = OpenRouterAI(api_key="test-key")
            self.assertEqual(adapter.image_model_id, "custom/model")


class TestImageResponseParsing(unittest.TestCase):
    def test_b64_json_success(self) -> None:
        encoded = base64.b64encode(b"PNG-BYTES").decode()
        response = _FakeResponse(
            200,
            body=json.dumps({"data": [{"b64_json": encoded}]}),
            payload={"data": [{"b64_json": encoded}]},
        )
        adapter = _adapter(_FakeSession(response))
        meter = UsageMeter(estimate=0.04)

        import asyncio

        result = asyncio.run(
            adapter._generate_image_once({"model": "m", "prompt": "p"}, meter)
        )

        self.assertEqual(result, b"PNG-BYTES")
        self.assertEqual(meter.billed_calls, 1)

    def test_url_download_success(self) -> None:
        response = _FakeResponse(
            200,
            body=json.dumps({"data": [{"url": "https://img.example/x.png"}]}),
            payload={"data": [{"url": "https://img.example/x.png"}]},
        )
        image = _FakeResponse(200, body="IMG-BYTES")
        session = _FakeSession(response, get=image)
        adapter = _adapter(session)

        import asyncio

        result = asyncio.run(
            adapter._generate_image_once(
                {"model": "m", "prompt": "p"}, UsageMeter(estimate=0.04)
            )
        )

        self.assertEqual(result, b"IMG-BYTES")
        self.assertEqual(session.get_calls, ["https://img.example/x.png"])

    def test_404_raises_with_model_error(self) -> None:
        response = _FakeResponse(
            404,
            body='{"error":{"message":"No endpoint found for model \\"x\\""}}',
        )
        adapter = _adapter(_FakeSession(response))

        import asyncio

        with self.assertRaises(RuntimeError) as ctx:
            asyncio.run(
                adapter._generate_image_once(
                    {"model": "x", "prompt": "p"}, UsageMeter(estimate=0.04)
                )
            )
        self.assertIn("HTTP 404", str(ctx.exception))
        self.assertIn("No endpoint found", str(ctx.exception))

    def test_empty_data_returns_none(self) -> None:
        response = _FakeResponse(200, body='{"data":[]}', payload={"data": []})
        adapter = _adapter(_FakeSession(response))

        import asyncio

        result = asyncio.run(
            adapter._generate_image_once(
                {"model": "m", "prompt": "p"}, UsageMeter(estimate=0.04)
            )
        )
        self.assertIsNone(result)

    def test_failed_image_download_returns_none(self) -> None:
        response = _FakeResponse(
            200,
            body=json.dumps({"data": [{"url": "https://img.example/x.png"}]}),
            payload={"data": [{"url": "https://img.example/x.png"}]},
        )
        adapter = _adapter(_FakeSession(response, get=_FakeResponse(403)))

        import asyncio

        result = asyncio.run(
            adapter._generate_image_once(
                {"model": "m", "prompt": "p"}, UsageMeter(estimate=0.04)
            )
        )
        self.assertIsNone(result)


class TestAspectRatio(unittest.TestCase):
    def test_common_ratios(self) -> None:
        self.assertEqual(OpenRouterAI._aspect_ratio(1024, 1024), "1:1")
        self.assertEqual(OpenRouterAI._aspect_ratio(1920, 1080), "16:9")
        self.assertEqual(OpenRouterAI._aspect_ratio(1080, 1920), "9:16")
        self.assertEqual(OpenRouterAI._aspect_ratio(1200, 900), "4:3")
        self.assertEqual(OpenRouterAI._aspect_ratio(900, 1200), "3:4")


class TestImageStats(unittest.TestCase):
    def test_image_fail_rate(self) -> None:
        adapter = OpenRouterAI(api_key="test-key")
        adapter.stats["image_requests"] = 4
        adapter.stats["image_failed"] = 1
        stats = adapter.get_statistics()
        self.assertEqual(stats["image_requests"], 4)
        self.assertEqual(stats["image_failed"], 1)
        self.assertAlmostEqual(stats["image_fail_rate"], 0.25)

    def test_no_image_requests_is_zero(self) -> None:
        adapter = OpenRouterAI(api_key="test-key")
        stats = adapter.get_statistics()
        self.assertEqual(stats["image_requests"], 0)
        self.assertEqual(stats["image_fail_rate"], 0.0)



if __name__ == "__main__":
    unittest.main()
