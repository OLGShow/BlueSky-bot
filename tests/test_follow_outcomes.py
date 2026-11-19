from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from follow_outcomes import FollowOutcomeTracker  # noqa: E402


class FollowOutcomeTrackerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "outcomes.json")
        self.now = datetime(2026, 11, 17, 12, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_records_and_reconciles_follow_back(self) -> None:
        tracker = FollowOutcomeTracker(self.path)
        tracker.record("did:a", source="search", reason="relevant", topic="ai")
        counts = tracker.reconcile(["did:a"], now=self.now)
        self.assertEqual(1, counts["follow_back_new"])
        self.assertEqual(self.now.isoformat(), tracker.events[0]["follow_back_at"])
        loaded = FollowOutcomeTracker(self.path)
        self.assertEqual("ai", loaded.events[0]["topic"])

    def test_incomplete_snapshot_does_not_change_outcomes(self) -> None:
        tracker = FollowOutcomeTracker(self.path)
        tracker.record("did:a", source="search", reason="relevant")
        tracker.reconcile(["did:a"], now=self.now)
        counts = tracker.reconcile([], now=self.now + timedelta(days=1), complete=False)
        self.assertEqual(0, counts["unfollow_new"])
        self.assertIsNone(tracker.events[0]["unfollowed_at"])

    def test_unfollow_and_return_are_tracked(self) -> None:
        tracker = FollowOutcomeTracker(self.path)
        tracker.record("did:a", source="search", reason="relevant")
        tracker.reconcile(["did:a"], now=self.now)
        counts = tracker.reconcile([], now=self.now + timedelta(days=1))
        self.assertEqual(0, counts["unfollow_new"])
        self.assertIsNone(tracker.events[0]["unfollowed_at"])
        counts = tracker.reconcile([], now=self.now + timedelta(days=2))
        self.assertEqual(1, counts["unfollow_new"])
        self.assertIsNotNone(tracker.events[0]["unfollowed_at"])
        counts = tracker.reconcile(["did:a"], now=self.now + timedelta(days=3))
        self.assertEqual(1, counts["returned"])
        self.assertIsNone(tracker.events[0]["unfollowed_at"])

    def test_48h_report_uses_only_mature_events(self) -> None:
        tracker = FollowOutcomeTracker(self.path)
        tracker.record(
            "did:old-hit",
            source="search",
            reason="relevant",
            followed_at=(self.now - timedelta(days=3)).isoformat(),
        )
        tracker.record(
            "did:old-miss",
            source="suggestions",
            reason="quality_ok",
            followed_at=(self.now - timedelta(days=3)).isoformat(),
        )
        tracker.record("did:new", source="search", reason="relevant")
        tracker.events[0]["follow_back_at"] = (self.now - timedelta(days=2)).isoformat()
        report = tracker.report(now=self.now)
        self.assertEqual(3, report["events_total"])
        self.assertEqual(2, report["follow_back_48h"]["matured"])
        self.assertEqual(0.5, report["follow_back_48h"]["rate"])
        self.assertEqual(1, report["by_source"]["search"]["follow_back_48h"]["matured"])

    def test_30d_retention_excludes_unconverted_and_immature_events(self) -> None:
        tracker = FollowOutcomeTracker(self.path)
        for did in ("retained", "churned", "immature", "not-converted"):
            tracker.record(
                f"did:{did}",
                source="search",
                reason="relevant",
                followed_at=(self.now - timedelta(days=60)).isoformat(),
            )
        tracker.events[0]["follow_back_at"] = (self.now - timedelta(days=40)).isoformat()
        tracker.events[1]["follow_back_at"] = (self.now - timedelta(days=40)).isoformat()
        tracker.events[1]["unfollowed_at"] = (self.now - timedelta(days=30)).isoformat()
        tracker.events[2]["follow_back_at"] = (self.now - timedelta(days=10)).isoformat()

        report = tracker.report(now=self.now)

        self.assertEqual(2, report["retained_30d"]["matured"])
        self.assertEqual(1, report["retained_30d"]["retained"])
        self.assertEqual(0.5, report["retained_30d"]["rate"])
        self.assertEqual(1, report["by_source"]["search"]["retained_30d"]["retained"])

    def test_daily_report_is_valid_json(self) -> None:
        tracker = FollowOutcomeTracker(self.path)
        tracker.record("did:a", source="search", reason="relevant")
        path = tracker.write_daily_report(self.tmp.name, now=self.now)
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("2026-11-17", payload["date"])
        self.assertIn("by_topic", payload)


if __name__ == "__main__":
    unittest.main()
