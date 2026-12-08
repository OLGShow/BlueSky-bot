#!/usr/bin/env python3
"""W5.3: prod health check hermetic tests (OK, CRITICAL by heartbeat, CRITICAL by Traceback)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from health_report import (  # noqa: E402
    bot_dir,
    check_heartbeat,
    check_image_fail_rate,
    check_logs,
    check_retro_age,
    run_checks,
)


def _iso_now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S.000000")


def _log_line(ts: datetime, text: str) -> str:
    return f"{ts.strftime('%Y-%m-%d %H:%M:%S,%f')[:-3]} - bot - INFO - {text}\n"


class ProdHealthCheckTestBase(unittest.TestCase):
    """Base with a temp bot dir (BOT_DIR override) and default check fns."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.bot_dir = Path(self._tmp.name)
        os.environ["BOT_DIR"] = str(self.bot_dir)
        os.environ["REPORT_DIR"] = str(self.bot_dir / "reports")

    def tearDown(self) -> None:
        os.environ.pop("BOT_DIR", None)
        os.environ.pop("REPORT_DIR", None)
        self._tmp.cleanup()

    # --- helpers -------------------------------------------------------
    def write_heartbeat(self, minutes_ago: float) -> None:
        ts = datetime.now() - timedelta(minutes=minutes_ago)
        (self.bot_dir / "bot_heartbeat.txt").write_text(
            f"{ts.strftime('%Y-%m-%dT%H:%M:%S.000000')}\nPID: 12345\nStatus: active\n",
            encoding="utf-8",
        )

    def write_retro(self, age_days: float) -> None:
        ts = datetime.now() - timedelta(days=age_days)
        (self.bot_dir / "learning_retro_state.json").write_text(
            json.dumps({"last_ran": ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}),
            encoding="utf-8",
        )

    def write_log(self, lines: list) -> None:
        with open(self.bot_dir / "bot.log", "w", encoding="utf-8") as handle:
            handle.writelines(lines)


class TestProdHealthCheckOK(ProdHealthCheckTestBase):
    def test_ok_scenario(self) -> None:
        self.write_heartbeat(minutes_ago=1.0)
        self.write_retro(age_days=0.5)
        self.write_log([_log_line(datetime.now(), "hello")])
        checks = run_checks()
        self.assertEqual(checks[0][1]["level"], "OK")  # service (systemctl may be absent on Windows)
        hb = dict(checks)["check_heartbeat"]
        self.assertEqual(hb["level"], "OK")
        logs = dict(checks)["check_logs"]
        self.assertEqual(logs["level"], "OK")
        retro = dict(checks)["check_retro_age"]
        self.assertEqual(retro["level"], "OK")

    def test_heartbeat_warn_and_critical(self) -> None:
        self.write_heartbeat(minutes_ago=120.0)
        hb = check_heartbeat()
        self.assertEqual(hb["level"], "WARN")
        self.write_heartbeat(minutes_ago=240.0)
        hb = check_heartbeat()
        self.assertEqual(hb["level"], "CRITICAL")

    def test_traceback_is_critical(self) -> None:
        self.write_heartbeat(minutes_ago=1.0)
        self.write_log([_log_line(datetime.now(), "crash"), "Traceback (most recent call last):\n"])
        logs = check_logs()
        self.assertEqual(logs["level"], "CRITICAL")

    def test_retro_age_thresholds(self) -> None:
        self.write_retro(age_days=9.0)
        retro = check_retro_age()
        self.assertEqual(retro["level"], "WARN")
        self.write_retro(age_days=11.0)
        retro = check_retro_age()
        self.assertEqual(retro["level"], "CRITICAL")

    def test_retro_age_aware_utc(self) -> None:
        """Aware UTC timestamp 2 days back → age ≈ 2.0 days regardless of host TZ."""
        ts_utc = datetime.now(timezone.utc) - timedelta(days=2)
        (self.bot_dir / "learning_retro_state.json").write_text(
            json.dumps({"last_ran": ts_utc.isoformat()}),
            encoding="utf-8",
        )
        retro = check_retro_age()
        self.assertEqual(retro["level"], "OK")
        self.assertAlmostEqual(retro["details"]["age_days"], 2.0, delta=0.05)


class TestProdHealthCheckMissing(unittest.TestCase):
    def test_missing_heartbeat_is_critical(self) -> None:
        import importlib

        mod = importlib.import_module("health_report")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["BOT_DIR"] = tmp
            hb = mod.check_heartbeat()
            self.assertEqual(hb["level"], "CRITICAL")


class TestLocalTimeAndImagePatterns(ProdHealthCheckTestBase):
    """Defect 1: naive timestamps treated as local time.
    Defect 2: image generation success/fail pattern detection.
    """

    def test_naive_heartbeat_5min_ago_ok(self) -> None:
        """5-min-ago naive heartbeat should give age ≈ 5 min (OK), TZ independent."""
        ts = datetime.now() - timedelta(minutes=5)
        (self.bot_dir / "bot_heartbeat.txt").write_text(
            f"{ts.strftime('%Y-%m-%dT%H:%M:%S.000000')}\nPID: 12345\nStatus: active\n",
            encoding="utf-8",
        )
        hb = check_heartbeat()
        self.assertEqual(hb["level"], "OK")
        self.assertIsNotNone(hb["details"]["age_minutes"])
        self.assertAlmostEqual(hb["details"]["age_minutes"], 5.0, delta=0.5)

    def test_image_success_and_fail_lines(self) -> None:
        """Success and fail image lines are recognized; fail rate > 20% → WARN."""
        now = datetime.now()
        lines = [
            _log_line(now, "✅ Изображение для поста типа 'image' сгенерировано."),
            _log_line(now, "⚠️ Не удалось сгенерировать изображение для 'image', публикуем только текст."),
        ]
        self.write_log(lines)
        res = check_image_fail_rate()
        self.assertEqual(res["details"]["total"], 2)
        self.assertEqual(res["details"]["failures"], 1)
        # 50% > 20% → WARN
        self.assertEqual(res["level"], "WARN")

    def test_image_no_data(self) -> None:
        """No image data → OK with no-data note."""
        self.write_log([_log_line(datetime.now(), "hello")])
        res = check_image_fail_rate()
        self.assertEqual(res["level"], "OK")
        self.assertIn("no data", res["message"])


if __name__ == "__main__":
    unittest.main()
