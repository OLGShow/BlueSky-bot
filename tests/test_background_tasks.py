#!/usr/bin/env python3
"""Background tasks must log task.exception() instead of dropping it."""

from __future__ import annotations

import asyncio
import logging
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


class TestAttachLoggedTask(unittest.TestCase):
    def test_failure_is_logged_and_retrieved(self) -> None:
        from background_tasks import attach_logged_task

        async def boom():
            raise RuntimeError("heartbeat died")

        async def scenario():
            tasks = set()
            with self.assertLogs("background_tasks", level=logging.ERROR) as captured:
                task = attach_logged_task(tasks, boom())
                with self.assertRaises(RuntimeError):
                    await task
                await asyncio.sleep(0)
            self.assertEqual(len(tasks), 0)
            self.assertTrue(any("heartbeat died" in line for line in captured.output))

        asyncio.run(scenario())

    def test_success_and_cancel_do_not_log_error(self) -> None:
        from background_tasks import attach_logged_task

        async def ok():
            return 1

        async def sleeper():
            await asyncio.sleep(30)

        async def scenario():
            tasks = set()
            with self.assertNoLogs("background_tasks", level=logging.ERROR):
                task = attach_logged_task(tasks, ok())
                self.assertEqual(await task, 1)
                await asyncio.sleep(0)
                self.assertEqual(len(tasks), 0)

                pending = attach_logged_task(tasks, sleeper())
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
                await asyncio.sleep(0)
                self.assertEqual(len(tasks), 0)

        asyncio.run(scenario())

    def test_limit_closes_coroutine(self) -> None:
        from background_tasks import attach_logged_task

        async def ok():
            return 1

        async def scenario():
            tasks = set()
            blockers = [
                attach_logged_task(tasks, asyncio.sleep(30)),
                attach_logged_task(tasks, asyncio.sleep(30)),
            ]
            skipped = attach_logged_task(tasks, ok(), limit=2)
            self.assertIsNone(skipped)
            for item in blockers:
                item.cancel()
            await asyncio.gather(*blockers, return_exceptions=True)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
