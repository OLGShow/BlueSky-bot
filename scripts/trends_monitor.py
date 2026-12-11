#!/usr/bin/env python3
"""Monitor Bluesky «Актуальное» trends every run (standalone, stdlib only).

Fetches the official trending list, snapshots it to JSONL, diffs against the
previous snapshot (new / rising topics), pulls a few posts from each trend
feed and sends a compact Telegram digest. Runs from cron; never touches the
running bot.

Usage:
  python scripts/trends_monitor.py --dry-run
  python scripts/trends_monitor.py --always        # send even without changes

Credentials: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID, with
HEALTH_TELEGRAM_TOKEN / HEALTH_TELEGRAM_CHAT_ID as fallback.

Exit codes: 0 = ok / dry-run, 1 = Telegram send failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
for _candidate in (REPO_ROOT, REPO_ROOT / "app"):
    if _candidate.is_dir():
        sys.path.insert(0, str(_candidate))

from trends import (  # noqa: E402
    TrendsConfig,
    feed_uri_from_link,
    filter_trends,
    normalize_trend,
)

DEFAULT_BOT_DIR = Path("/opt/bluesky-bot")
PUBLIC_API = "https://public.api.bsky.app"
GET_TRENDS_PATH = "/xrpc/app.bsky.unspecced.getTrends"
GET_FEED_PATH = "/xrpc/app.bsky.feed.getFeed"
HISTORY_FILE = "trends_history.jsonl"
LATEST_FILE = "trends_latest.json"


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------


def _http_json(url: str, *, timeout: int = 20) -> Mapping[str, Any]:
    request = urllib.request.Request(
        url, headers={"User-Agent": "bluesky-trends-monitor/1.0"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return json.loads(response.read().decode("utf-8"))


def fetch_trends(limit: int = 15, base: str = PUBLIC_API) -> list[Any]:
    """Return normalized TrendItem rows from the official endpoint."""
    data = _http_json(f"{base}{GET_TRENDS_PATH}?limit={max(1, min(limit, 25))}")
    items = []
    for row in data.get("trends") or []:
        item = normalize_trend(row)
        if item is not None:
            items.append(item)
    return items


def fetch_trend_posts(link: str, *, limit: int = 3, base: str = PUBLIC_API) -> list[dict]:
    """Return compact post excerpts from a trend's feed."""
    feed_uri = feed_uri_from_link(link)
    if not feed_uri:
        return []
    url = (
        f"{base}{GET_FEED_PATH}?feed={urllib.parse.quote(feed_uri, safe='')}"
        f"&limit={max(1, min(limit, 25))}"
    )
    try:
        data = _http_json(url)
    except Exception:
        return []
    posts = []
    for entry in data.get("feed") or []:
        post = entry.get("post") or {}
        record = post.get("record") or {}
        text = " ".join(str(record.get("text") or "").split())
        if not text:
            continue
        posts.append(
            {
                "author": (post.get("author") or {}).get("handle") or "",
                "text": text[:220],
                "likes": int(post.get("likeCount") or 0),
                "reposts": int(post.get("repostCount") or 0),
                "replies": int(post.get("replyCount") or 0),
            }
        )
    return posts


def load_bot_trends_config(bot_dir: Path) -> TrendsConfig:
    try:
        config = json.loads((bot_dir / "bot_config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    return TrendsConfig.from_mapping((config or {}).get("trends"))


# ---------------------------------------------------------------------------
# Snapshots and diffs
# ---------------------------------------------------------------------------


def previous_snapshot(history_path: Path) -> Optional[dict]:
    last = None
    try:
        handle = open(history_path, encoding="utf-8")
    except OSError:
        return None
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                last = json.loads(line)
            except ValueError:
                continue
    return last


def diff_topics(previous: Sequence[Mapping[str, Any]], current: Sequence[Mapping[str, Any]]) -> dict:
    old = {str(item.get("display_name")): item for item in previous}
    new = {str(item.get("display_name")): item for item in current}
    rising = []
    for name, item in new.items():
        before = old.get(name)
        if before is None:
            continue
        delta = int(item.get("post_count") or 0) - int(before.get("post_count") or 0)
        if delta > 0:
            rising.append((name, delta))
    rising.sort(key=lambda pair: -pair[1])
    return {
        "new": [name for name in new if name not in old],
        "dropped": [name for name in old if name not in new],
        "rising": rising[:5],
    }


def build_digest(
    items: Sequence[Mapping[str, Any]],
    changes: Mapping[str, Any],
    *,
    posts_per_topic: int = 2,
    now: Optional[datetime] = None,
) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%d.%m %H:%M UTC")
    lines = [f"🔥 Актуальное Bluesky · {stamp}"]
    if changes.get("new"):
        lines.append("🆕 " + ", ".join(list(changes["new"])[:5]))
    if changes.get("rising"):
        lines.append(
            "📈 " + ", ".join(f"{name} +{delta}" for name, delta in list(changes["rising"])[:3])
        )
    for item in list(items)[:5]:
        lines.append(f"• {item.get('display_name')} ({item.get('post_count')})")
        for post in (item.get("posts") or [])[:posts_per_topic]:
            lines.append(f"   – {post.get('text', '')[:140]}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


def send_telegram(text: str, token: str, chat_id: str, *, timeout: int = 20) -> Optional[int]:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    ).encode("utf-8")
    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(str(body.get("description") or "telegram error"))
    result = body.get("result") or {}
    return int(result["message_id"]) if result.get("message_id") is not None else None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Monitor Bluesky trending topics.")
    parser.add_argument("--bot-dir", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--posts-topics", type=int, default=5, help="trends to pull posts for")
    parser.add_argument("--posts-per-topic", type=int, default=2)
    parser.add_argument("--chat-id", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--notify",
        action="store_true",
        help="send a Telegram digest (default: silent, history only)",
    )
    parser.add_argument("--always", action="store_true", help="notify even without changes")
    args = parser.parse_args(argv)

    bot_dir = Path(args.bot_dir or os.environ.get("BOT_DIR") or DEFAULT_BOT_DIR)
    out_dir = Path(args.out_dir) if args.out_dir else bot_dir / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)

    cfg = load_bot_trends_config(bot_dir)
    raw_items = fetch_trends(args.limit, base=cfg.public_api_base)
    items = filter_trends(raw_items, cfg)
    rows = [item.as_legacy_dict() for item in items]
    for row in rows[: max(0, args.posts_topics)]:
        row["posts"] = fetch_trend_posts(
            str(row.get("link") or ""),
            limit=args.posts_per_topic,
            base=cfg.public_api_base,
        )

    history_path = out_dir / HISTORY_FILE
    previous = previous_snapshot(history_path)
    if previous is None:
        changes = {"new": [], "dropped": [], "rising": []}  # first run = baseline
    else:
        changes = diff_topics(previous.get("items") or [], rows)
    stamp = datetime.now(timezone.utc).isoformat()

    snapshot = {
        "ts": stamp,
        "source": "public_api",
        "items": [
            {key: value for key, value in row.items() if key != "posts"} for row in rows
        ],
    }
    with open(history_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(snapshot, ensure_ascii=False) + "\n")
    latest = {"ts": stamp, "changes": changes, "items": rows}
    (out_dir / LATEST_FILE).write_text(
        json.dumps(latest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    digest = build_digest(rows, changes)
    print(digest)

    if args.dry_run:
        return 0
    if not args.notify:
        return 0
    if not (args.always or changes["new"] or changes["rising"]):
        print("no changes; not notifying")
        return 0

    token = os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("HEALTH_TELEGRAM_TOKEN")
    chat_id = (
        args.chat_id
        or os.environ.get("TELEGRAM_CHAT_ID")
        or os.environ.get("HEALTH_TELEGRAM_CHAT_ID")
    )
    if not token or not chat_id:
        print("ERROR: TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set", file=sys.stderr)
        return 1
    try:
        message_id = send_telegram(digest, token, str(chat_id))
    except Exception as exc:
        print(f"ERROR: telegram send failed: {exc}", file=sys.stderr)
        return 1
    print(f"sent message_id={message_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
