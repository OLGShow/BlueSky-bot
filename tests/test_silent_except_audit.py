#!/usr/bin/env python3
"""Bare ``except Exception: pass`` must not silently eat RSS/publish failures."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

TARGETS = (
    APP_DIR / "rss_content.py",
    APP_DIR / "publish_orchestrator.py",
)


def _bare_exception_pass(path: Path) -> list[int]:
    """Return line numbers of ``except Exception:`` whose body is only ``pass``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    bad: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if node.type is None:
            continue
        is_exception = isinstance(node.type, ast.Name) and node.type.id == "Exception"
        if not is_exception:
            continue
        body = node.body
        if len(body) == 1 and isinstance(body[0], ast.Pass):
            bad.append(getattr(node, "lineno", 0))
    return bad


class TestNoSilentExceptPass(unittest.TestCase):
    def test_rss_and_publish_log_exceptions(self) -> None:
        for path in TARGETS:
            with self.subTest(file=path.name):
                bad = _bare_exception_pass(path)
                self.assertEqual(
                    bad,
                    [],
                    f"{path.name} still has bare except Exception: pass at lines {bad}",
                )


if __name__ == "__main__":
    unittest.main()
