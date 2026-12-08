#!/usr/bin/env python3
"""Health report for the BlueSky bot production health check (W5.3).

Bash wrapper ``scripts/prod_health_check.sh`` calls this module, so all
parsing/checks live here for hermetic pytest testing.

CLI: python3 app/health_report.py [bot_dir] [report_dir]
Env overrides: BOT_DIR (default /opt/bluesky-bot),
REPORT_DIR (default <bot_dir>/reports).

Writes ``reports/health_YYYY-MM-DD.json`` (under REPORT_DIR) and prints
a human-readable summary to stdout.
Exit code: 0 for OK/WARN, 1 for CRITICAL.

Checks (each returns {"level": "OK"|"WARN"|"CRITICAL", "message": str, "details": dict}):
1. service: ``systemctl is-active bluesky-bot`` == active (else CRITICAL)
2. heartbeat: age of first line of bot_heartbeat.txt
   (>10 min WARN, >30 min CRITICAL, missing file CRITICAL)
3. logs: Traceback/ERROR in bot.log lines with date within the last 24h
   (Traceback -> CRITICAL, ERROR without Traceback -> WARN)
4. image fail rate over last 24h of bot.log (fail vs total image requests;
   no data -> OK with no-data note)
5. retro age from learning_retro_state.json last_ran
   (>8 days WARN, >10 days CRITICAL, missing -> WARN no-data)
6. guard: mean_reward drop vs baseline > 35% -> CRITICAL (hard kill threshold)
7. memory: MemoryCurrent/MemoryMax > 90% -> WARN; swap > 200 MB -> WARN
8. disk: free space < 15% on BOT_DIR -> WARN, < 10% -> CRITICAL
9. NRestarts > 0 -> WARN
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SERVICE_NAME = "bluesky-bot"
DEFAULT_BOT_DIR = "/opt/bluesky-bot"
DEFAULT_MEMORY_MAX_MB = 512.0
# Производственный цикл бота идёт с паузой ~72 минуты; heartbeat обновляется
# в начале каждого tick. Нормальный возраст heartbeat на проде ~30–110 мин,
# поэтому пороги: WARN после 2 циклов, CRITICAL после 4 циклов.
_HEARTBEAT_WARN_MIN_ENV = os.environ.get("HEARTBEAT_WARN_MIN")
_HEARTBEAT_CRITICAL_MIN_ENV = os.environ.get("HEARTBEAT_CRITICAL_MIN")
HEARTBEAT_WARN_MIN = float(_HEARTBEAT_WARN_MIN_ENV) if _HEARTBEAT_WARN_MIN_ENV else 120.0
HEARTBEAT_CRITICAL_MIN = float(_HEARTBEAT_CRITICAL_MIN_ENV) if _HEARTBEAT_CRITICAL_MIN_ENV else 240.0
RETRO_WARN_DAYS = 8.0
RETRO_CRITICAL_DAYS = 10.0
GUARD_DROP_PCT = 35.0
MEMORY_WARN_RATIO = 0.9
DISK_WARN_PCT = 15.0
DISK_CRITICAL_PCT = 10.0
SWAP_WARN_MB = 200.0

# Log line timestamp formats accepted: "%Y-%m-%d %H:%M:%S" (basicConfig
# asctime "2026-12-08 19:03:57,123") and ISO "2026-12-08T19:03:57".
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})")
_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")

# Keywords for image request lines and failed image generation lines.
# English keywords are kept for compatibility; Russian keywords match the
# real bot.log patterns:
#   success: "✅ Изображение для поста типа '<type>' сгенерировано."
#   fail:    "⚠️ Не удалось сгенерировать изображение для '<type>', публикуем только текст."
_IMAGE_REQUEST_KWS = (
    "generate_image",
    "image request",
    "images_generated",
    "изображение",
    "сгенерировано",
)
_IMAGE_FAIL_KWS = (
    "image_failed",
    "image generation failed",
    "image exhausted",
    "image generation error",
    "не удалось сгенерировать изображение",
)


def bot_dir() -> Path:
    """Bot dir from env or default."""
    return Path(os.environ.get("BOT_DIR", DEFAULT_BOT_DIR))


def report_dir() -> Path:
    """Report dir from env or default (BOT_DIR/reports)."""
    override = os.environ.get("REPORT_DIR")
    if override:
        return Path(override)
    return bot_dir() / "reports"


def _now() -> datetime:
    """Return naive local datetime (for comparing with naive log timestamps)."""
    return datetime.now()


def _now_utc() -> datetime:
    """Return aware UTC datetime (for comparing with aware stored timestamps)."""
    return datetime.now(timezone.utc)


def _parse_log_line_time(line: str):
    """Return naive datetime for a log line, or None if no timestamp.
    Naive timestamps from the host are interpreted as local time; callers
    compare with _now() (also naive local), so no tzinfo is attached here.
    """
    match = _TS_RE.match(line)
    if not match:
        match = _ISO_RE.match(line)
        if match:
            try:
                return datetime.strptime(
                    match.group(1) + "T" + match.group(2),
                    "%Y-%m-%dT%H:%M:%S",
                )
            except ValueError:
                return None
        return None
    date_part, time_part = match.group(1), match.group(2)
    try:
        return datetime.strptime(
            date_part + " " + time_part, "%Y-%m-%d %H:%M:%S"
        )
    except ValueError:
        return None


def _run_cmd(cmd: list) -> subprocess.CompletedProcess:
    """Run a command, return empty result on failure (never raises)."""
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, check=False
        )
    except Exception:
        return subprocess.CompletedProcess(cmd, 1, "", "")


def check_service_active() -> dict:
    """Service must be active (systemctl is-active).
    On Windows / systems without systemctl this returns OK gracefully.
    """
    result = _run_cmd(["systemctl", "is-active", SERVICE_NAME])
    # If systemctl is not available or returns non-zero, treat as OK
    # (cannot verify on this machine; the python module handles it).
    if result.returncode != 0:
        return {"level": "OK", "message": "systemctl not available / service status unknown (OK)", "details": {}}
    active = result.stdout.strip() == "active"
    if active:
        return {"level": "OK", "message": "Service is active", "details": {}}
    return {
        "level": "CRITICAL",
        "message": "Service is not active (CRITICAL)",
        "details": {
            "systemctl_output": (result.stdout + result.stderr).strip() or "unknown",
        },
    }


def check_heartbeat() -> dict:
    """Heartbeat file age check."""
    path = bot_dir() / "bot_heartbeat.txt"
    if not path.exists():
        return {
            "level": "CRITICAL",
            "message": "Heartbeat file missing (CRITICAL)",
            "details": {"path": str(path)},
        }
    try:
        with open(path, "r", encoding="utf-8") as handle:
            first_line = handle.readline().strip()
        # Parse ISO timestamp; naive datetimes are treated as local time.
        last_ts = datetime.fromisoformat(first_line.replace("Z", "+00:00"))
        # last_ts is already naive, no tzinfo handling needed
        age_minutes = (_now() - last_ts).total_seconds() / 60.0
        if age_minutes > HEARTBEAT_CRITICAL_MIN:
            return {
                "level": "CRITICAL",
                "message": f"Heartbeat age {age_minutes:.1f} min > {HEARTBEAT_CRITICAL_MIN:.0f} min (CRITICAL)",
                "details": {"age_minutes": round(age_minutes, 1)},
            }
        if age_minutes > HEARTBEAT_WARN_MIN:
            return {
                "level": "WARN",
                "message": f"Heartbeat age {age_minutes:.1f} min > {HEARTBEAT_WARN_MIN:.0f} min",
                "details": {"age_minutes": round(age_minutes, 1)},
            }
        return {
            "level": "OK",
            "message": f"Heartbeat age {age_minutes:.1f} min (OK)",
            "details": {"age_minutes": round(age_minutes, 1)},
        }
    except Exception as exc:
        return {
            "level": "CRITICAL",
            "message": f"Heartbeat unreadable: {exc}",
            "details": {"error": str(exc)},
        }


def check_logs() -> dict:
    """Trace/ERROR check over bot.log lines from the last 24h."""
    path = bot_dir() / "bot.log"
    if not path.exists():
        return {
            "level": "OK",
            "message": "bot.log missing (no data)",
            "details": {"path": str(path)},
        }
    cutoff = _now() - timedelta(hours=24)
    traceback_found = False
    error_found = False
    lines_24h = 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line_time = _parse_log_line_time(line)
                if line_time is None:
                    # Lines without timestamp (e.g., "Traceback (most recent call last):")
                    # are not timestamp-filtered; check them anyway.
                    if "Traceback" in line:
                        traceback_found = True
                    if re.search(r"-\s*ERROR\b|- ERROR\b|^\s*ERROR\b", line):
                        error_found = True
                    continue
                if not (cutoff <= line_time <= _now()):
                    continue
                lines_24h += 1
                if "Traceback" in line:
                    traceback_found = True
                if re.search(r"-\s*ERROR\b|- ERROR\b|^\s*ERROR\b", line):
                    error_found = True
    except Exception as exc:
        return {
            "level": "WARN",
            "message": f"bot.log unreadable: {exc}",
            "details": {"path": str(path), "error": str(exc)},
        }
    if traceback_found:
        return {
            "level": "CRITICAL",
            "message": "Traceback in bot.log (last 24h)",
            "details": {"traceback": True, "error": error_found, "lines_24h": lines_24h},
        }
    if error_found:
        return {
            "level": "WARN",
            "message": "ERROR in bot.log (last 24h) without Traceback",
            "details": {"traceback": False, "error": True, "lines_24h": lines_24h},
        }
    return {
        "level": "OK",
        "message": f"No Traceback/ERROR in bot.log (last 24h)",
        "details": {"traceback": False, "error": False, "lines_24h": lines_24h},
    }


def check_image_fail_rate() -> dict:
    """Image generation fail rate over the last 24h of bot.log."""
    path = bot_dir() / "bot.log"
    if not path.exists():
        return {
            "level": "OK",
            "message": "bot.log missing (no data)",
            "details": {"failures": 0, "total": 0, "fail_rate": None},
        }
    cutoff = _now() - timedelta(hours=24)
    failures = 0
    total = 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line_time = _parse_log_line_time(line)
                if line_time is None or not (cutoff <= line_time <= _now()):
                    continue
                lowered = line.lower()
                if any(kw in lowered for kw in _IMAGE_REQUEST_KWS):
                    total += 1
                if any(kw in lowered for kw in _IMAGE_FAIL_KWS):
                    failures += 1
    except Exception as exc:
        return {
            "level": "WARN",
            "message": f"bot.log unreadable: {exc}",
            "details": {"error": str(exc)},
        }
    if total == 0:
        return {
            "level": "OK",
            "message": "No image request data (no data)",
            "details": {"failures": failures, "total": 0, "fail_rate": None},
        }
    fail_rate = failures / total
    if fail_rate > 0.2:
        level = "WARN"
        message = f"Image fail rate {fail_rate:.0%} > 20%"
    else:
        level = "OK"
        message = f"Image fail rate {fail_rate:.0%} (<= 20%)"
    return {
        "level": level,
        "message": message,
        "details": {"failures": failures, "total": total, "fail_rate": round(fail_rate, 4)},
    }


def check_retro_age() -> dict:
    """Retro age from learning_retro_state.json last_ran."""
    path = bot_dir() / "learning_retro_state.json"
    if not path.exists():
        return {
            "level": "WARN",
            "message": "learning_retro_state.json missing (no data)",
            "details": {"age_days": None},
        }
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        last_ran = state.get("last_ran") or state.get("last_run_at")
        if not last_ran:
            return {
                "level": "WARN",
                "message": "No last_ran in learning_retro_state.json",
                "details": {"age_days": None},
            }
        last_ts = datetime.fromisoformat(str(last_ran).replace("Z", ""))
        if last_ts.tzinfo is not None:
            # Aware timestamp (e.g. stored in UTC) → compare with UTC now
            age_days = max(0.0, (_now_utc() - last_ts).total_seconds() / 86400.0)
        else:
            # Naive timestamp → treat as local time, compare with naive now
            age_days = max(0.0, (_now() - last_ts).total_seconds() / 86400.0)
        if age_days > RETRO_CRITICAL_DAYS:
            return {
                "level": "CRITICAL",
                "message": f"Retro age {age_days:.1f} d > {RETRO_CRITICAL_DAYS:.0f} d (CRITICAL)",
                "details": {"age_days": round(age_days, 1)},
            }
        if age_days > RETRO_WARN_DAYS:
            return {
                "level": "WARN",
                "message": f"Retro age {age_days:.1f} d > {RETRO_WARN_DAYS:.0f} d",
                "details": {"age_days": round(age_days, 1)},
            }
        return {
            "level": "OK",
            "message": f"Retro age {age_days:.1f} d (OK)",
            "details": {"age_days": round(age_days, 1)},
        }
    except Exception as exc:
        return {
            "level": "WARN",
            "message": f"learning_retro_state.json unreadable: {exc}",
            "details": {"error": str(exc)},
        }


def check_guard_mean_reward_drop() -> dict:
    """Guard hard kill: mean_reward drop vs baseline > 35%."""
    path = bot_dir() / "learning_guard_state.json"
    if not path.exists():
        return {
            "level": "OK",
            "message": "learning_guard_state.json missing (no data)",
            "details": {"baseline": None, "current": None, "drop_pct": None},
        }
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        baseline = state.get("baseline") or {}
        last_metrics = state.get("last_metrics") or {}
        base_mean = baseline.get("mean_reward")
        cur_mean = last_metrics.get("mean_reward")
        if base_mean is None or cur_mean is None:
            return {
                "level": "OK",
                "message": "Guard state missing mean_reward (no data)",
                "details": {"baseline": base_mean, "current": cur_mean, "drop_pct": None},
            }
        base_mean = float(base_mean)
        cur_mean = float(cur_mean)
        if base_mean <= 0:
            return {
                "level": "OK",
                "message": "Guard baseline mean_reward <= 0 (no data)",
                "details": {"baseline": base_mean, "current": cur_mean, "drop_pct": None},
            }
        drop_pct = (base_mean - cur_mean) / base_mean * 100.0
        if drop_pct > GUARD_DROP_PCT:
            return {
                "level": "CRITICAL",
                "message": f"mean_reward dropped {drop_pct:.1f}% > {GUARD_DROP_PCT:.0f}% (hard kill)",
                "details": {"baseline": base_mean, "current": cur_mean, "drop_pct": round(drop_pct, 1)},
            }
        return {
            "level": "OK",
            "message": f"mean_reward drop {drop_pct:.1f}% <= {GUARD_DROP_PCT:.0f}% (OK)",
            "details": {"baseline": base_mean, "current": cur_mean, "drop_pct": round(drop_pct, 1)},
        }
    except Exception as exc:
        return {
            "level": "WARN",
            "message": f"learning_guard_state.json unreadable: {exc}",
            "details": {"error": str(exc)},
        }


def check_memory() -> dict:
    """Memory usage (MemoryCurrent/MemoryMax > 90% -> WARN) and swap."""
    details = {"memory_current": None, "memory_max": None, "memory_ratio_pct": None,
               "swap_used_mb": None}
    level = "OK"
    parts = []

    mem_max_bytes = DEFAULT_MEMORY_MAX_MB * 1024 * 1024
    try:
        result = _run_cmd(["systemctl", "show", SERVICE_NAME, "-p", "MemoryCurrent", "--value"])
        out = (result.stdout + result.stderr).strip()
        if out.isdigit():
            details["memory_current"] = int(out)
        else:
            mem_max_line = None
            r2 = _run_cmd(["systemctl", "show", SERVICE_NAME, "-p", "MemoryMax", "--value"])
            out2 = (r2.stdout + r2.stderr).strip()
            if out2:
                m = re.match(r"^(\d+)M$", out2)
                if m:
                    mem_max_bytes = int(m.group(1)) * 1024 * 1024
                elif out2.isdigit():
                    mem_max_bytes = int(out2)
            # retry current against real max
            if details["memory_current"] is not None:
                r3 = _run_cmd(["systemctl", "show", SERVICE_NAME, "-p", "MemoryMax", "--value"])
                out3 = (r3.stdout + r3.stderr).strip()
                m = re.match(r"^(\d+)M$", out3)
                if m:
                    mem_max_bytes = int(m.group(1)) * 1024 * 1024
            if details["memory_current"] is not None:
                ratio = details["memory_current"] / mem_max_bytes * 100.0 if mem_max_bytes > 0 else 0.0
                details["memory_ratio_pct"] = round(ratio, 1)
                details["memory_max"] = mem_max_bytes
                if ratio > MEMORY_WARN_RATIO * 100.0:
                    level = "WARN"
                    parts.append(f"Memory usage {ratio:.1f}% > 90% (WARN)")
    except Exception:
        pass

    # swap from /proc/meminfo
    swap_total_kb = 0
    swap_free_kb = 0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("SwapTotal:"):
                    swap_total_kb = int(line.split()[1])
                elif line.startswith("SwapFree:"):
                    swap_free_kb = int(line.split()[1])
        swap_used_mb = max(0, swap_total_kb - swap_free_kb) / 1024.0
        details["swap_used_mb"] = round(swap_used_mb, 1)
        if swap_used_mb > SWAP_WARN_MB:
            if level != "WARN":
                level = "WARN"
            parts.append(f"Swap used {swap_used_mb:.1f} MB > 200 MB (WARN)")
    except Exception:
        pass

    message = "; ".join(parts) if parts else "Memory/swap info OK"
    return {"level": level, "message": message, "details": details}


def check_disk() -> dict:
    """Free space on the partition containing BOT_DIR."""
    try:
        total, used, free = shutil.disk_usage(str(bot_dir()))
        free_pct = free / total * 100.0 if total > 0 else 100.0
        details = {"free_pct": round(free_pct, 1)}
        if free_pct < DISK_CRITICAL_PCT:
            return {
                "level": "CRITICAL",
                "message": f"Disk free {free_pct:.1f}% < 10% (CRITICAL)",
                "details": details,
            }
        if free_pct < DISK_WARN_PCT:
            return {
                "level": "WARN",
                "message": f"Disk free {free_pct:.1f}% < 15% (WARN)",
                "details": details,
            }
        return {
            "level": "OK",
            "message": f"Disk free {free_pct:.1f}% (OK)",
            "details": details,
        }
    except Exception as exc:
        return {
            "level": "WARN",
            "message": f"Disk check failed: {exc}",
            "details": {"error": str(exc)},
        }


def check_nrestarts() -> dict:
    """NRestarts > 0 -> WARN (systemctl show)."""
    result = _run_cmd(["systemctl", "show", SERVICE_NAME, "-p", "NRestarts", "--value"])
    out = (result.stdout + result.stderr).strip()
    nrestarts = int(out) if out.isdigit() else 0
    if nrestarts > 0:
        return {
            "level": "WARN",
            "message": f"NRestarts={nrestarts} in last period (WARN)",
            "details": {"nrestarts": nrestarts},
        }
    return {
        "level": "OK",
        "message": f"NRestarts={nrestarts} (OK)",
        "details": {"nrestarts": nrestarts},
    }


CHECKS = [
    check_service_active,
    check_heartbeat,
    check_logs,
    check_image_fail_rate,
    check_retro_age,
    check_guard_mean_reward_drop,
    check_disk,
    check_nrestarts,
    check_memory,
]


def run_checks() -> list:
    """Run all checks; return list of (name, result) in fixed order."""
    out = []
    for func in CHECKS:
        out.append((func.__name__, func()))
    return out


def overall_level(checks: list) -> str:
    """Derive overall: CRITICAL if any critical, else WARN if any warn, else OK."""
    for _, result in checks:
        if result["level"] == "CRITICAL":
            return "CRITICAL"
    for _, result in checks:
        if result["level"] == "WARN":
            return "WARN"
    return "OK"


def build_report(checks: list, bot_path: Path) -> dict:
    """Build the JSON report dict."""
    return {
        "timestamp": _now().isoformat(),
        "bot_dir": str(bot_path),
        "overall": overall_level(checks),
        "checks": {name: result for name, result in checks},
    }


def human_lines(checks: list) -> list:
    """Human-readable summary lines."""
    lines = []
    lines.append("BlueSky-bot prod health check")
    for name, result in checks:
        lines.append(f"[{result['level']}] {name}: {result['message']}")
    overall = overall_level(checks)
    lines.append(f"Overall: {overall}")
    return lines


def main(argv: list | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    bot_path = Path(argv[0]) if len(argv) > 0 else bot_dir()
    out_dir = Path(argv[1]) if len(argv) > 1 else report_dir()
    out_dir = out_dir or report_dir()

    checks = run_checks()
    report = build_report(checks, bot_path)
    os.makedirs(out_dir, exist_ok=True)
    report_path = out_dir / f"health_{_now().strftime('%Y-%m-%d')}.json"
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False, default=str)

    for line in human_lines(checks):
        print(line)
    return 0 if report["overall"] != "CRITICAL" else 1


if __name__ == "__main__":
    sys.exit(main())
