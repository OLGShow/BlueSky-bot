#!/usr/bin/env python3
import ast
from pathlib import Path

root = Path(__file__).resolve().parent
for name in ("rss_content.py", "publish_orchestrator.py"):
    path = root / name
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if isinstance(node.type, ast.Name) and node.type.id == "Exception":
            body = node.body
            if len(body) == 1 and isinstance(body[0], ast.Pass):
                raise SystemExit(f"bare pass still in {name}:{node.lineno}")
    src = path.read_text(encoding="utf-8")
    if name == "rss_content.py":
        assert "record_fetch(success) failed" in src
    if name == "publish_orchestrator.py":
        assert "Trend Radar topic_of_day failed" in src
print("SMOKE_OK")
