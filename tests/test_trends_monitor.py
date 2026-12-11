"""Hermetic tests for the Bluesky trends monitor (W6)."""
from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, "scripts")

import trends_monitor as tm  # noqa: E402


def _trend(name, count=100, link="/profile/did:plc:abc/feed/xyz"):
    return tm.normalize_trend(
        {"topic": name.lower().replace(" ", "-"), "displayName": name, "link": link, "postCount": count, "category": "tech"}
    )


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------


def test_fetch_trends_normalizes(monkeypatch):
    monkeypatch.setattr(
        tm,
        "_http_json",
        lambda url, timeout=20: {
            "trends": [
                {
                    "topic": "topic-1",
                    "displayName": "Topic One",
                    "category": "tech",
                    "link": "/profile/did:plc:abc/feed/xyz",
                    "postCount": 123,
                }
            ]
        },
    )

    items = tm.fetch_trends(15)

    assert len(items) == 1
    assert items[0].display_name == "Topic One"
    assert items[0].post_count == 123
    assert items[0].feed_uri == "at://did:plc:abc/app.bsky.feed.generator/xyz"


def test_fetch_trend_posts_extracts_excerpts(monkeypatch):
    captured = {}

    def fake(url, timeout=20):
        captured["url"] = url
        return {
            "feed": [
                {
                    "post": {
                        "author": {"handle": "alice.bsky.social"},
                        "record": {"text": "Hello   trending world"},
                        "likeCount": 7,
                        "repostCount": 2,
                        "replyCount": 1,
                    }
                }
            ]
        }

    monkeypatch.setattr(tm, "_http_json", fake)

    posts = tm.fetch_trend_posts("/profile/did:plc:abc/feed/xyz", limit=3)

    assert posts[0]["author"] == "alice.bsky.social"
    assert posts[0]["text"] == "Hello trending world"
    assert posts[0]["likes"] == 7
    assert "feed=at%3A%2F%2Fdid%3Aplc%3Aabc" in captured["url"]


def test_fetch_trend_posts_without_link_makes_no_request(monkeypatch):
    monkeypatch.setattr(tm, "_http_json", lambda *a, **k: pytest.fail("no request expected"))

    assert tm.fetch_trend_posts("") == []


# ---------------------------------------------------------------------------
# Diff and digest
# ---------------------------------------------------------------------------


def test_diff_topics_detects_new_dropped_and_rising():
    previous = [{"display_name": "A", "post_count": 100}, {"display_name": "B", "post_count": 50}]
    current = [{"display_name": "A", "post_count": 150}, {"display_name": "C", "post_count": 10}]

    changes = tm.diff_topics(previous, current)

    assert changes["new"] == ["C"]
    assert changes["dropped"] == ["B"]
    assert changes["rising"] == [("A", 50)]


def test_build_digest_lists_changes_and_post_snippets():
    items = [
        {
            "display_name": "Topic One",
            "post_count": 123,
            "posts": [{"text": "first excerpt"}, {"text": "second excerpt"}],
        }
    ]
    changes = {"new": ["Topic One"], "dropped": [], "rising": []}

    digest = tm.build_digest(items, changes, posts_per_topic=1)

    assert "🆕 Topic One" in digest
    assert "Topic One (123)" in digest
    assert "first excerpt" in digest
    assert "second excerpt" not in digest


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_send_telegram_payload(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["data"] = request.data
        return _FakeResponse({"ok": True, "result": {"message_id": 11}})

    monkeypatch.setattr(tm.urllib.request, "urlopen", fake_urlopen)

    assert tm.send_telegram("digest", "TOKEN", "123") == 11
    assert captured["url"] == "https://api.telegram.org/botTOKEN/sendMessage"
    payload = urllib.parse.parse_qs(captured["data"].decode("utf-8"))
    assert payload["chat_id"] == ["123"]
    assert payload["text"] == ["digest"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_main_dry_run_writes_history_and_latest(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "fetch_trends", lambda limit, base=tm.PUBLIC_API: [_trend("Topic One")])
    monkeypatch.setattr(tm, "fetch_trend_posts", lambda link, limit=3, base=tm.PUBLIC_API: [])

    rc = tm.main(["--bot-dir", str(tmp_path), "--dry-run"])

    assert rc == 0
    history = (tmp_path / "reports" / tm.HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    assert len(history) == 1
    latest = json.loads((tmp_path / "reports" / tm.LATEST_FILE).read_text(encoding="utf-8"))
    assert latest["items"][0]["display_name"] == "Topic One"


def test_main_notifies_only_on_changes(tmp_path, monkeypatch):
    state = {"items": [_trend("Topic One")]}
    monkeypatch.setattr(
        tm, "fetch_trends", lambda limit, base=tm.PUBLIC_API: list(state["items"])
    )
    monkeypatch.setattr(tm, "fetch_trend_posts", lambda link, limit=3, base=tm.PUBLIC_API: [])
    sent = []
    monkeypatch.setattr(tm, "send_telegram", lambda *a, **k: sent.append(a) or 5)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")

    assert tm.main(["--bot-dir", str(tmp_path), "--notify"]) == 0  # first snapshot: no changes
    assert sent == []

    state["items"] = [_trend("Topic One"), _trend("Topic Two")]
    assert tm.main(["--bot-dir", str(tmp_path), "--notify"]) == 0  # new topic -> notify
    assert len(sent) == 1


def test_main_send_failure_returns_one(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "fetch_trends", lambda limit, base=tm.PUBLIC_API: [_trend("Topic One")])
    monkeypatch.setattr(tm, "fetch_trend_posts", lambda link, limit=3, base=tm.PUBLIC_API: [])
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")

    def boom(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(tm, "send_telegram", boom)

    assert tm.main(["--bot-dir", str(tmp_path), "--always", "--notify"]) == 1
