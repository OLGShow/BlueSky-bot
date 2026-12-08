"""Follower cohort / returners analytics (Wave 1.1 / W1-005).

Pure set-diff math + durable state for ``learning_followers_cohort.json``.
Does **not** import ``bluesky_bot_v2``.

Rate-limit design
-----------------
Two representation modes for the stored ID sets:

* ``full`` — store raw DIDs (``did:plc:…``). Accurate; state grows with
  follower count.
* ``hash_bucket`` — store a compact hex digest per DID (truncated SHA-256).
  Same set algebra for new/returned/churned, smaller on disk, no PII-ish
  DID strings in state. Optional ``bucket_count`` documents a future
  sampling strategy (track only ``hash(did) % N == k``); W1-005 stores the
  full compact set when a snapshot is supplied.

Fetch / pagination / backoff live on the bot (W1-006): hard page limit,
``_atproto_execute`` retries, rare cadence via ``follower_analytics.every_n_cycles``.
This module stays pure math + state + daily report write helper.

W4 additions
------------
* Coverage-gap diagnostics: every missed follower is classified into a
  ``coverage_gap_reason`` (one of ``pagination`` / ``blocked`` /
  ``deleted`` / ``api_limit`` / ``unknown``).
* Retention gating: ``usable_for_retention`` is ``true`` only when the
  coverage ratio is >= ``min_coverage_for_retention`` (default 0.70) and
  the cohort is mature (history span >= 30 days). Otherwise it is
  ``false`` with a machine-readable reason in ``retention_ready_reason``.
  The coverage gate is a regression guard, not a representativeness
  target: ``followersCount`` includes accounts the public ``getFollowers``
  view never returns (blocked/deleted/deactivated), so ~0.76 is the
  structural ceiling observed on this account.
* Old state files (schema v1 without the new fields) still load.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

# ---------------------------------------------------------------------------
# Constants / schema
# ---------------------------------------------------------------------------

DEFAULT_STATE_PATH = "learning_followers_cohort.json"
DEFAULT_REPORTS_DIR = "reports"
STATE_VERSION = 1

MODE_FULL = "full"
MODE_HASH_BUCKET = "hash_bucket"
VALID_MODES = frozenset({MODE_FULL, MODE_HASH_BUCKET})

# Compact ID length for hash_bucket (hex chars of SHA-256).
DEFAULT_HASH_HEX_LEN = 16
# Documented sampling modulus (not applied unless caller filters DIDs first).
DEFAULT_BUCKET_COUNT = 256

MAX_HISTORY = 90
DEFAULT_SAMPLE_SIZE = 20
MAX_EVER_SEEN = 100_000

# Config defaults for bot wiring (W1-006).
DEFAULT_EVERY_N_CYCLES = 50
DEFAULT_MAX_PAGES = 8
DEFAULT_PAGE_SIZE = 100

# Coverage-gap reasons (W4)
COVERAGE_GAP_REASONS = frozenset({
    "pagination",
    "blocked",
    "deleted",
    "api_limit",
    "unknown",
})
# Regression guard, not a representativeness target: profile followersCount
# includes accounts getFollowers never returns, so observed coverage is ~0.76.
# A drop below 0.70 means the visible cohort itself is shrinking unexpectedly.
DEFAULT_MIN_COVERAGE_FOR_RETENTION = 0.70
MIN_COHORT_MATURITY_DAYS = 30

IdSet = set[str]
StateDict = dict[str, Any]
ReportDict = dict[str, Any]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_json_write(path: str, data: Mapping[str, Any]) -> None:
    dir_name = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(dir_name, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dir_name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False, default=str)
        shutil.move(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def hash_did(did: str, *, hex_len: int = DEFAULT_HASH_HEX_LEN) -> str:
    """Compact stable id for ``hash_bucket`` mode (truncated SHA-256 hex)."""
    digest = hashlib.sha256(str(did).encode("utf-8")).hexdigest()
    n = max(8, min(int(hex_len), 64))
    return digest[:n]


def bucket_index(did: str, bucket_count: int = DEFAULT_BUCKET_COUNT) -> int:
    """Which sampling bucket a DID falls into (for rate-limit paging later)."""
    n = max(1, int(bucket_count))
    digest = hashlib.sha256(str(did).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % n


def normalize_id(
    did: str,
    mode: str = MODE_FULL,
    *,
    hash_hex_len: int = DEFAULT_HASH_HEX_LEN,
) -> str:
    """Map a raw DID to the storage id for the given representation mode."""
    raw = str(did).strip()
    if not raw:
        return ""
    if mode == MODE_HASH_BUCKET:
        return hash_did(raw, hex_len=hash_hex_len)
    return raw


def to_id_set(
    dids: Iterable[str],
    mode: str = MODE_FULL,
    *,
    hash_hex_len: int = DEFAULT_HASH_HEX_LEN,
) -> IdSet:
    """Normalize an iterable of DIDs into a set of storage ids."""
    out: IdSet = set()
    for did in dids:
        nid = normalize_id(did, mode, hash_hex_len=hash_hex_len)
        if nid:
            out.add(nid)
    return out


def empty_state(
    mode: str = MODE_FULL,
    *,
    hash_hex_len: int = DEFAULT_HASH_HEX_LEN,
    bucket_count: int = DEFAULT_BUCKET_COUNT,
) -> StateDict:
    """Return a fresh cohort state document (schema v1)."""
    if mode not in VALID_MODES:
        raise ValueError(f"unsupported cohort mode: {mode!r}")
    return {
        "version": STATE_VERSION,
        "mode": mode,
        "hash_hex_len": int(hash_hex_len),
        "bucket_count": int(bucket_count),
        "updated_at": None,
        # Previous snapshot membership (storage ids).
        "prev": [],
        # Union of all ids ever observed (for returner detection).
        "ever_seen": [],
        # Optional explicit churned pool (mirrors ever_seen ∩ historically removed).
        "churned_history": [],
        # Rolling classification history (daily-ish reports).
        "history": [],
        # Coverage gap tracking (W4)
        "coverage_gap_reasons": {},
        # Retention threshold configuration (W4)
        "min_coverage_for_retention": DEFAULT_MIN_COVERAGE_FOR_RETENTION,
    }


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if item is None:
            continue
        s = str(item).strip()
        if s:
            out.append(s)
    return out


def normalize_state(raw: Optional[Mapping[str, Any]] = None) -> StateDict:
    """Coerce arbitrary JSON into a valid state dict (tolerant load)."""
    if not isinstance(raw, Mapping):
        return empty_state()
    mode = str(raw.get("mode") or MODE_FULL)
    if mode not in VALID_MODES:
        mode = MODE_FULL
    try:
        hex_len = int(raw.get("hash_hex_len") or DEFAULT_HASH_HEX_LEN)
    except (TypeError, ValueError):
        hex_len = DEFAULT_HASH_HEX_LEN
    try:
        bucket_count = int(raw.get("bucket_count") or DEFAULT_BUCKET_COUNT)
    except (TypeError, ValueError):
        bucket_count = DEFAULT_BUCKET_COUNT

    state = empty_state(mode, hash_hex_len=hex_len, bucket_count=bucket_count)
    state["version"] = int(raw.get("version") or STATE_VERSION)
    state["updated_at"] = raw.get("updated_at")
    state["prev"] = _as_str_list(raw.get("prev"))
    state["ever_seen"] = _as_str_list(raw.get("ever_seen"))
    state["churned_history"] = _as_str_list(raw.get("churned_history"))
    history = raw.get("history")
    if isinstance(history, list):
        cleaned: list[dict[str, Any]] = []
        for item in history:
            if isinstance(item, dict):
                cleaned.append(dict(item))
        state["history"] = cleaned[-MAX_HISTORY:]
    # Backward compatibility: load new W4 fields if present
    if isinstance(raw.get("coverage_gap_reasons"), Mapping):
        state["coverage_gap_reasons"] = dict(raw["coverage_gap_reasons"])
    try:
        state["min_coverage_for_retention"] = float(
            raw.get("min_coverage_for_retention", DEFAULT_MIN_COVERAGE_FOR_RETENTION)
        )
    except (TypeError, ValueError):
        state["min_coverage_for_retention"] = DEFAULT_MIN_COVERAGE_FOR_RETENTION
    return state


def load_state(path: Union[str, Path] = DEFAULT_STATE_PATH) -> StateDict:
    """Load cohort state from disk; missing/corrupt → empty state."""
    state_path = Path(path)
    if not state_path.is_file():
        return empty_state()
    try:
        with open(state_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return empty_state()
    return normalize_state(data if isinstance(data, dict) else None)


def save_state(path: Union[str, Path], state: Mapping[str, Any]) -> None:
    """Persist cohort state atomically."""
    normalized = normalize_state(state)
    _atomic_json_write(str(path), normalized)


def serialize_state(state: Mapping[str, Any]) -> StateDict:
    """Stable JSON-ready copy (lists sorted for deterministic dumps)."""
    normalized = normalize_state(state)
    return {
        "version": normalized["version"],
        "mode": normalized["mode"],
        "hash_hex_len": normalized["hash_hex_len"],
        "bucket_count": normalized["bucket_count"],
        "updated_at": normalized.get("updated_at"),
        "prev": sorted(normalized["prev"]),
        "ever_seen": sorted(normalized["ever_seen"]),
        "churned_history": sorted(normalized["churned_history"]),
        "history": list(normalized.get("history") or []),
        "coverage_gap_reasons": dict(sorted(normalized.get("coverage_gap_reasons", {}).items())),
        "min_coverage_for_retention": normalized.get("min_coverage_for_retention", DEFAULT_MIN_COVERAGE_FOR_RETENTION),
    }


# ---------------------------------------------------------------------------
# Cohort math
# ---------------------------------------------------------------------------


def diff_cohorts(
    prev: set[str],
    curr: set[str],
    *,
    ever_seen: Optional[set[str]] = None,
) -> dict[str, set[str]]:
    """Classify membership change between two snapshots.

    Definitions (storage ids — DIDs or hashes):

    * **churned** — in ``prev``, not in ``curr``
    * **new** — in ``curr``, not in ``prev``, never seen before
    * **returned** — in ``curr``, not in ``prev``, but present in
      ``ever_seen`` (was observed in an earlier snapshot, then left)

    ``ever_seen`` should be the historical union of prior memberships
    (typically ``state["ever_seen"]`` before applying ``curr``). If omitted
    or empty, every addition is classified as ``new`` (no returners).

    Returns dict with keys ``new``, ``returned``, ``churned`` (each a set).
    """
    prev_s = set(prev) if prev else set()
    curr_s = set(curr) if curr else set()
    seen = set(ever_seen) if ever_seen else set()

    added = curr_s - prev_s
    churned = prev_s - curr_s
    returned = added & seen
    new = added - seen
    return {
        "new": new,
        "returned": returned,
        "churned": churned,
    }


def _sample(ids: Iterable[str], limit: int) -> list[str]:
    if limit <= 0:
        return []
    return sorted(ids)[: int(limit)]


def _trim_ever_seen(ever: IdSet, curr: IdSet, churned_hist: IdSet) -> IdSet:
    """Bound ``ever_seen`` growth while preferring current + churned_history."""
    if len(ever) <= MAX_EVER_SEEN:
        return ever
    keep = set(curr) | set(churned_hist)
    # Fill remaining slots from the rest of ever_seen (stable order).
    remaining = sorted(ever - keep)
    room = max(0, MAX_EVER_SEEN - len(keep))
    keep.update(remaining[:room])
    return keep


# ---------------------------------------------------------------------------
# W4 retention readiness helpers
# ---------------------------------------------------------------------------


def _history_span_days(history: list[Any]) -> float:
    """Days between first and last timestamped history rows."""
    stamps: list[datetime] = []
    for item in history:
        if not isinstance(item, Mapping):
            continue
        try:
            dt = datetime.fromisoformat(
                str(item.get("ts", "")).replace("Z", "+00:00")
            )
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            stamps.append(dt)
        except (TypeError, ValueError):
            continue
    if len(stamps) < 2:
        return 0.0
    stamps.sort()
    return max(0.0, (stamps[-1] - stamps[0]).total_seconds() / 86400.0)


def is_cohort_mature(
    history: list[Any], *, min_days: int = MIN_COHORT_MATURITY_DAYS
) -> bool:
    """Check if cohort has at least ``min_days`` of continuous history."""
    if not isinstance(history, list):
        return False
    return _history_span_days(history) >= min_days


def compute_retention_readiness(
    coverage_ratio: Optional[float],
    *,
    complete: bool,
    history: list[Any],
    min_coverage: float = DEFAULT_MIN_COVERAGE_FOR_RETENTION,
) -> dict[str, Any]:
    """Compute retention readiness (W4) from coverage ratio and history.

    ``usable_for_retention`` is ``True`` only when the coverage ratio is
    >= ``min_coverage`` AND the cohort history span is >=
    ``MIN_COHORT_MATURITY_DAYS``. Otherwise ``False`` with a reason.
    """
    min_coverage = float(min_coverage)

    if not complete:
        return {
            "usable_for_retention": False,
            "retention_ready_reason": "incomplete_snapshot",
            "coverage_ok": None,
            "mature": is_cohort_mature(history),
        }

    coverage_ok: bool
    if coverage_ratio is None:
        # No profile count supplied; assume full coverage.
        coverage_ok = True
    else:
        coverage_ok = bool(coverage_ratio >= min_coverage)

    mature = is_cohort_mature(history)

    usable_for_retention = bool(coverage_ok and mature)
    if not usable_for_retention:
        if not coverage_ok:
            retention_reason = (
                f"coverage_below_threshold ({coverage_ratio:.4f} < {min_coverage})"
            )
        elif not mature:
            retention_reason = (
                f"cohort_not_mature ({_history_span_days(history):.1f}d < {MIN_COHORT_MATURITY_DAYS}d)"
            )
        else:
            retention_reason = "unknown"

    return {
        "usable_for_retention": bool(usable_for_retention),
        "retention_ready_reason": (
            None if usable_for_retention else retention_reason
        ),
        "coverage_ok": bool(coverage_ok),
        "mature": bool(mature),
    }


# ---------------------------------------------------------------------------
# Snapshot application
# ---------------------------------------------------------------------------


def classify_coverage_gap(
    *,
    complete: bool,
    observed: int,
    profile_count: Optional[int],
) -> Optional[str]:
    """Pick a canonical coverage-gap reason for a follower snapshot.

    ``pagination`` means the fetch stopped before exhausting the cursor.
    A complete pass that still returned fewer ids than the profile count
    cannot tell blocked/deleted/deactivated accounts apart from the public
    API surface, so it reports ``unknown``. Returns ``None`` when there is
    no known gap.
    """
    if not complete:
        return "pagination"
    if profile_count is None:
        return None
    try:
        expected = int(profile_count)
        seen = int(observed)
    except (TypeError, ValueError):
        return None
    return "unknown" if expected > seen else None


def apply_snapshot(
    state: Optional[Mapping[str, Any]],
    current_dids: Iterable[str],
    ts: Optional[str] = None,
    *,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    complete: bool = True,
    profile_count: Optional[int] = None,
    coverage_gap_reason: Optional[str] = None,
) -> tuple[StateDict, ReportDict]:
    """Apply a complete follower snapshot; skip classification when partial.

    Parameters
    ----------
    state:
        Prior cohort state (or None / empty → first snapshot).
    current_dids:
        Iterable of raw DIDs for the *current* snapshot. Representation is
        chosen from ``state["mode"]`` (full vs hash_bucket).
    ts:
        ISO timestamp for the report row; defaults to UTC now.
    sample_size:
        Max ids to include per class in ``*_sample`` report fields.
    complete:
        Whether the snapshot represents a complete pagination pass.
    profile_count:
        The total follower count from the profile API (for coverage
        calculation). If None, coverage ratio is unknown (assumed full).
    coverage_gap_reason:
        Reason for the coverage gap when ``profile_count`` exceeds
        ``len(current_dids)``: one of ``pagination`` / ``blocked`` /
        ``deleted`` / ``api_limit`` / ``unknown``.

    Returns
    -------
    (state, report_dict)
        ``report_dict`` includes counts ``new`` / ``returned`` / ``churned``,
        sizes, optional samples, and ``ts`` — suitable for
        ``reports/followers_daily_YYYY-MM-DD.json`` (written by W1-006).
    """
    st = normalize_state(state)
    mode = st["mode"]
    hex_len = int(st["hash_hex_len"])
    stamp = ts if ts is not None else _utc_now_iso()

    curr = to_id_set(current_dids, mode, hash_hex_len=hex_len)
    prev = set(st["prev"])
    if not complete:
        return st, {
            "ts": stamp,
            "mode": mode,
            "complete": False,
            "skipped": True,
            "baseline": False,
            "new": 0,
            "returned": 0,
            "churned": 0,
            "curr_size": len(curr),
            "prev_size": len(prev),
            "net": 0,
            "new_sample": [],
            "returned_sample": [],
            "churned_sample": [],
            "profile_count": profile_count,
            "coverage_ratio": None,
            "coverage_gap_reason": coverage_gap_reason,
            "usable_for_retention": False,
            "retention_ready_reason": "incomplete_snapshot",
        }
    ever_seen = set(st["ever_seen"])
    churned_hist = set(st["churned_history"])

    # First snapshot: establish baseline without classifying everyone as new.
    if not prev and not ever_seen:
        st["prev"] = sorted(curr)
        st["ever_seen"] = sorted(curr)
        st["churned_history"] = []
        st["updated_at"] = stamp
        report: ReportDict = {
            "ts": stamp,
            "mode": mode,
            "complete": True,
            "skipped": False,
            "baseline": True,
            "new": 0,
            "returned": 0,
            "churned": 0,
            "curr_size": len(curr),
            "prev_size": 0,
            "net": len(curr),
            "new_sample": [],
            "returned_sample": [],
            "churned_sample": [],
            "profile_count": profile_count,
            "coverage_ratio": (
                None if profile_count is None else (len(curr) / profile_count if profile_count > 0 else 1.0)
            ),
            "coverage_gap_reason": None,
            "usable_for_retention": False,
            "retention_ready_reason": "baseline",
        }
        history = list(st.get("history") or [])
        history.append(
            {
                "ts": stamp,
                "new": 0,
                "returned": 0,
                "churned": 0,
                "curr_size": len(curr),
                "complete": True,
                "baseline": True,
            }
        )
        st["history"] = history[-MAX_HISTORY:]
        return st, report

    classes = diff_cohorts(prev, curr, ever_seen=ever_seen)
    new_ids = classes["new"]
    returned_ids = classes["returned"]
    churned_ids = classes["churned"]

    ever_seen |= curr
    churned_hist |= churned_ids
    # Drop from churned_history anyone who returned / is currently following.
    churned_hist -= curr
    ever_seen = _trim_ever_seen(ever_seen, curr, churned_hist)
    if len(churned_hist) > MAX_EVER_SEEN:
        churned_hist = set(sorted(churned_hist)[:MAX_EVER_SEEN])

    st["prev"] = sorted(curr)
    st["ever_seen"] = sorted(ever_seen)
    st["churned_history"] = sorted(churned_hist)
    st["updated_at"] = stamp

    # Track coverage gap reason (W4): each missed follower (when we know
    # the total via ``profile_count``) maps to a canonical reason.
    if coverage_gap_reason and coverage_gap_reason in COVERAGE_GAP_REASONS:
        st["coverage_gap_reasons"][stamp] = coverage_gap_reason
        if len(st["coverage_gap_reasons"]) > MAX_HISTORY:
            sorted_items = sorted(st["coverage_gap_reasons"].items())
            st["coverage_gap_reasons"] = dict(sorted_items[-MAX_HISTORY:])

    # Calculate coverage ratio (W4)
    coverage_ratio: Optional[float]
    if profile_count is not None:
        if profile_count > 0:
            coverage_ratio = len(curr) / profile_count
        else:
            coverage_ratio = 1.0
    else:
        # Unknown expected count; assume full coverage.
        coverage_ratio = None

    min_coverage = float(
        st.get("min_coverage_for_retention", DEFAULT_MIN_COVERAGE_FOR_RETENTION)
    )

    # Validate coverage_gap_reason for report (only canonical reasons).
    report_gap_reason = (
        coverage_gap_reason if coverage_gap_reason in COVERAGE_GAP_REASONS else None
    )

    report: ReportDict = {
        "ts": stamp,
        "mode": mode,
        "complete": True,
        "skipped": False,
        "baseline": False,
        "new": len(new_ids),
        "returned": len(returned_ids),
        "churned": len(churned_ids),
        "curr_size": len(curr),
        "prev_size": len(prev),
        "net": len(curr) - len(prev),
        "new_sample": _sample(new_ids, sample_size),
        "returned_sample": _sample(returned_ids, sample_size),
        "churned_sample": _sample(churned_ids, sample_size),
        "profile_count": profile_count,
        "coverage_ratio": coverage_ratio,
        "coverage_gap_reason": report_gap_reason,
        "usable_for_retention": False,
        "retention_ready_reason": None,
    }

    # Compute retention readiness using W4 rules.
    readiness = compute_retention_readiness(
        coverage_ratio,
        complete=True,
        history=st.get("history") or [],
        min_coverage=min_coverage,
    )
    report["usable_for_retention"] = readiness["usable_for_retention"]
    report["retention_ready_reason"] = readiness["retention_ready_reason"]

    history = list(st.get("history") or [])
    history.append(
        {
            "ts": stamp,
            "new": report["new"],
            "returned": report["returned"],
            "churned": report["churned"],
            "curr_size": report["curr_size"],
            "complete": True,
            "net": report["net"],
            "new_sample": report["new_sample"],
            "returned_sample": report["returned_sample"],
            "churned_sample": report["churned_sample"],
        }
    )
    st["history"] = history[-MAX_HISTORY:]
    return st, report


def followers_daily_report_path(
    ts: Optional[str] = None,
    *,
    out_dir: Union[str, Path] = DEFAULT_REPORTS_DIR,
) -> Path:
    """Path for ``reports/followers_daily_YYYY-MM-DD.json`` (UTC day)."""
    if ts:
        try:
            day = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if day.tzinfo is None:
                day = day.replace(tzinfo=timezone.utc)
            day_s = day.astimezone(timezone.utc).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            day_s = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    else:
        day_s = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return Path(out_dir) / f"followers_daily_{day_s}.json"


def write_followers_daily_report(
    report: Mapping[str, Any],
    *,
    out_dir: Union[str, Path] = DEFAULT_REPORTS_DIR,
) -> Path:
    """Persist cohort ``apply_snapshot`` report as followers_daily_*.json."""
    path = followers_daily_report_path(
        report.get("ts") if isinstance(report, Mapping) else None,
        out_dir=out_dir,
    )
    payload = dict(report) if isinstance(report, Mapping) else {"report": report}
    payload.setdefault("date", path.stem.replace("followers_daily_", "", 1))
    _atomic_json_write(str(path), payload)
    return path


def parse_follower_analytics_config(
    raw: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Normalize ``bot_config.follower_analytics`` knobs."""
    cfg = raw if isinstance(raw, Mapping) else {}
    mode = str(cfg.get("mode") or MODE_FULL).strip() or MODE_FULL
    if mode not in VALID_MODES:
        mode = MODE_FULL
    try:
        every_n = max(1, int(cfg.get("every_n_cycles", DEFAULT_EVERY_N_CYCLES)))
    except (TypeError, ValueError):
        every_n = DEFAULT_EVERY_N_CYCLES
    try:
        max_pages = max(1, min(100, int(cfg.get("max_pages", DEFAULT_MAX_PAGES))))
    except (TypeError, ValueError):
        max_pages = DEFAULT_MAX_PAGES
    try:
        page_size = max(1, min(100, int(cfg.get("page_size", DEFAULT_PAGE_SIZE))))
    except (TypeError, ValueError):
        page_size = DEFAULT_PAGE_SIZE
    state_path = str(cfg.get("state_path") or DEFAULT_STATE_PATH).strip()
    reports_dir = str(cfg.get("reports_dir") or DEFAULT_REPORTS_DIR).strip()
    # W4: min_coverage_for_retention config
    try:
        min_coverage = float(
            cfg.get("min_coverage_for_retention", DEFAULT_MIN_COVERAGE_FOR_RETENTION)
        )
        min_coverage = max(0.0, min(1.0, min_coverage))
    except (TypeError, ValueError):
        min_coverage = DEFAULT_MIN_COVERAGE_FOR_RETENTION
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "every_n_cycles": every_n,
        "max_pages": max_pages,
        "page_size": page_size,
        "mode": mode,
        "state_path": state_path or DEFAULT_STATE_PATH,
        "reports_dir": reports_dir or DEFAULT_REPORTS_DIR,
        "min_coverage_for_retention": min_coverage,
    }


class FollowerCohortTracker:
    """Thin persistence wrapper around :func:`apply_snapshot`.

    Network fetch lives on the bot (W1-006). Call :meth:`apply` with an
    already-collected id iterable.
    """

    def __init__(
        self,
        path: str = DEFAULT_STATE_PATH,
        *,
        mode: str = MODE_FULL,
        hash_hex_len: int = DEFAULT_HASH_HEX_LEN,
        bucket_count: int = DEFAULT_BUCKET_COUNT,
    ):
        self.path = str(path)
        self._default_mode = mode
        self._hash_hex_len = hash_hex_len
        self._bucket_count = bucket_count
        self.state: StateDict = empty_state(
            mode,
            hash_hex_len=hash_hex_len,
            bucket_count=bucket_count,
        )
        self.load()

    def load(self) -> None:
        loaded = load_state(self.path)
        if not Path(self.path).is_file():
            self.state = empty_state(
                self._default_mode,
                hash_hex_len=self._hash_hex_len,
                bucket_count=self._bucket_count,
            )
        else:
            self.state = loaded

    def save(self) -> None:
        save_state(self.path, self.state)

    def ensure_representation(self) -> Optional[Path]:
        """Archive and reset state when the configured ID representation changes."""
        current_mode = str(self.state.get("mode") or MODE_FULL)
        if current_mode == self._default_mode:
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        archive = Path(f"{self.path}.{current_mode}.{stamp}.bak")
        _atomic_json_write(str(archive), serialize_state(self.state))
        self.state = empty_state(
            self._default_mode,
            hash_hex_len=self._hash_hex_len,
            bucket_count=self._bucket_count,
        )
        self.save()
        return archive

    def apply(
        self,
        current_dids: Iterable[str],
        ts: Optional[str] = None,
        *,
        sample_size: int = DEFAULT_SAMPLE_SIZE,
        complete: bool = True,
        persist: bool = True,
        profile_count: Optional[int] = None,
        coverage_gap_reason: Optional[str] = None,
    ) -> ReportDict:
        """Apply snapshot, update in-memory state, optionally persist."""
        self.state, report = apply_snapshot(
            self.state,
            current_dids,
            ts,
            sample_size=sample_size,
            complete=complete,
            profile_count=profile_count,
            coverage_gap_reason=coverage_gap_reason,
        )
        if persist:
            self.save()
        return report
