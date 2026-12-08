"""W4 tests: coverage gap reasons, retention readiness, backward compatibility,
and follow-back by source/topic analytics.

Hermetic: uses only tmp_path and fixed datetimes — no network.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, "app")
sys.path.insert(0, "scripts")

from follower_analytics import (  # noqa: E402
    DEFAULT_MIN_COVERAGE_FOR_RETENTION,
    MIN_COHORT_MATURITY_DAYS,
    apply_snapshot,
    classify_coverage_gap,
    compute_retention_readiness,
    empty_state,
    load_state,
    normalize_state,
    serialize_state,
)
from scripts.analyze_follow_quality import (  # noqa: E402
    MIN_SAMPLE_FOR_RATE,
    follow_back_by_source_and_topic,
    load_follow_outcomes,
)

COVERAGE_GAP_REASONS = {
    "pagination",
    "blocked",
    "deleted",
    "api_limit",
    "unknown",
}


def _mature_history(days: int) -> list[dict[str, str]]:
    """History spanning ``days`` between first and last entry."""
    base = datetime(2026, 10, 1, tzinfo=timezone.utc)
    first = base.isoformat()
    last = (base + timedelta(days=days)).isoformat()
    return [{"ts": first}, {"ts": last}]


def _baseline_state(tmp_path: Path):
    """Create baseline state on disk and return (state_path, loaded_state)."""
    state_path = tmp_path / "cohort.json"
    st, _ = apply_snapshot(
        empty_state(),
        ["did:plc:alice", "did:plc:bob"],
        ts="2026-10-27T10:00:00+00:00",
        complete=True,
        profile_count=100,
    )
    from follower_analytics import save_state

    save_state(state_path, st)
    loaded = load_state(state_path)
    return state_path, loaded


# ---------------------------------------------------------------------------
# Coverage gap reasons
# ---------------------------------------------------------------------------


def test_coverage_gap_reasons_all_canonical(tmp_path):
    state_path, st2 = _baseline_state(tmp_path)

    for reason in sorted(COVERAGE_GAP_REASONS):
        new_state, report = apply_snapshot(
            st2,
            ["did:plc:alice"],
            ts="2026-10-28T10:00:00+00:00",
            complete=True,
            profile_count=100,
            coverage_gap_reason=reason,
        )
        assert report["coverage_gap_reason"] == reason
        assert "2026-10-28T10:00:00+00:00" in new_state["coverage_gap_reasons"]
        assert (
            new_state["coverage_gap_reasons"]["2026-10-28T10:00:00+00:00"] == reason
        )


def test_invalid_coverage_gap_reason_is_none(tmp_path):
    state_path, st2 = _baseline_state(tmp_path)

    new_state, report = apply_snapshot(
        st2,
        ["did:plc:alice"],
        ts="2026-10-28T10:00:00+00:00",
        complete=True,
        profile_count=100,
        coverage_gap_reason="invalid_reason",
    )
    assert report["coverage_gap_reason"] is None
    assert "2026-10-28T10:00:00+00:00" not in new_state["coverage_gap_reasons"]


# ---------------------------------------------------------------------------
# compute_retention_readiness
# ---------------------------------------------------------------------------


def test_retention_eligible():
    history = _mature_history(MIN_COHORT_MATURITY_DAYS)
    result = compute_retention_readiness(
        coverage_ratio=0.99,
        complete=True,
        history=history,
        min_coverage=DEFAULT_MIN_COVERAGE_FOR_RETENTION,
    )
    assert result["usable_for_retention"] is True
    assert result["retention_ready_reason"] is None


def test_retention_coverage_below_threshold():
    history = _mature_history(MIN_COHORT_MATURITY_DAYS)
    result = compute_retention_readiness(
        coverage_ratio=0.60,
        complete=True,
        history=history,
        min_coverage=DEFAULT_MIN_COVERAGE_FOR_RETENTION,
    )
    assert result["usable_for_retention"] is False
    assert result["retention_ready_reason"].startswith(
        "coverage_below_threshold"
    )


def test_retention_accepts_structural_coverage():
    """Observed getFollowers coverage (~0.76) must not block retention."""
    history = _mature_history(MIN_COHORT_MATURITY_DAYS)
    result = compute_retention_readiness(
        coverage_ratio=0.7592,
        complete=True,
        history=history,
        min_coverage=DEFAULT_MIN_COVERAGE_FOR_RETENTION,
    )
    assert result["usable_for_retention"] is True
    assert result["coverage_ok"] is True


def test_retention_not_mature():
    history = [{"ts": "2026-10-27T10:00:00+00:00"}]
    result = compute_retention_readiness(
        coverage_ratio=1.0,
        complete=True,
        history=history,
        min_coverage=DEFAULT_MIN_COVERAGE_FOR_RETENTION,
    )
    assert result["usable_for_retention"] is False
    assert result["retention_ready_reason"].startswith("cohort_not_mature")


def test_retention_incomplete_snapshot():
    history = _mature_history(MIN_COHORT_MATURITY_DAYS)
    result = compute_retention_readiness(
        coverage_ratio=1.0,
        complete=False,
        history=history,
        min_coverage=DEFAULT_MIN_COVERAGE_FOR_RETENTION,
    )
    assert result["usable_for_retention"] is False
    assert result["retention_ready_reason"] == "incomplete_snapshot"


# ---------------------------------------------------------------------------
# Backward compatibility
# ---------------------------------------------------------------------------

OLD_V1_STATE = {
    "version": 1,
    "mode": "full",
    "hash_hex_len": 16,
    "bucket_count": 256,
    "updated_at": None,
    "prev": [],
    "ever_seen": [],
    "churned_history": [],
    "history": [],
}


def test_backward_compatibility(tmp_path):
    # Old v1 state without the W4 fields must load with defaults.
    raw = dict(OLD_V1_STATE)
    state = normalize_state(raw)
    assert state["coverage_gap_reasons"] == {}
    assert state["min_coverage_for_retention"] == DEFAULT_MIN_COVERAGE_FOR_RETENTION

    # Serialize → normalize keeps the new fields.
    state["coverage_gap_reasons"] = {"2026-10-28T10:00:00+00:00": "blocked"}
    state["min_coverage_for_retention"] = 0.95

    serialized = serialize_state(state)
    roundtripped = normalize_state(serialized)
    assert roundtripped["coverage_gap_reasons"] == {
        "2026-10-28T10:00:00+00:00": "blocked"
    }
    assert roundtripped["min_coverage_for_retention"] == 0.95


# ---------------------------------------------------------------------------
# follow_back_by_source_and_topic
# ---------------------------------------------------------------------------


def _follow_outcome(did: str, source: str, topic: str, hours_before_now: float) -> dict:
    followed_at = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc) - timedelta(
        hours=hours_before_now
    )
    follow_back_at = followed_at + timedelta(hours=24)
    return {
        "did": did,
        "source": source,
        "topic": topic,
        "followed_at": followed_at.isoformat(),
        "follow_back_at": follow_back_at.isoformat(),
        "unfollowed_at": None,
    }


def _make_events(source: str, topic: str, count: int) -> list[dict]:
    # 72h before now -> matured for the 48h window; follow-back +24h -> within 48h.
    return [
        _follow_outcome(f"did{i}", source, topic, hours_before_now=72)
        for i in range(count)
    ]


def test_follow_back_insufficient_sample_flag():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)

    # 29 events -> below MIN_SAMPLE_FOR_RATE (30): insufficient flag true,
    # rate forced to None even though all matured/converted.
    small = _make_events("suggestions", "culture", 29)
    report = follow_back_by_source_and_topic(small, now=now)
    stats = report["suggestions"]["follow_back_48h"]
    assert stats["insufficient_sample"] is True
    assert stats["matured"] == 29
    assert stats["follow_back"] == 29
    assert stats["rate"] is None

    # 31 events -> enough samples, all matured within 48h.
    large = _make_events("timeline", "tech", 31)
    report_large = follow_back_by_source_and_topic(large, now=now)
    stats_large = report_large["timeline"]["follow_back_48h"]
    assert stats_large["insufficient_sample"] is False
    assert stats_large["matured"] == 31
    assert stats_large["follow_back"] == 31
    assert stats_large["rate"] == 1.0


def test_follow_back_rate_computation():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    events = _make_events("suggestions", "culture", 31)
    report = follow_back_by_source_and_topic(events, now=now)

    stats = report["suggestions"]["follow_back_48h"]
    assert stats["insufficient_sample"] is False
    assert stats["matured"] == 31
    assert stats["follow_back"] == 31
    assert stats["rate"] == 1.0


def test_follow_back_grouped_by_source_and_topic():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    events = (
        _make_events("suggestions", "culture", 31)
        + _make_events("timeline", "tech", 31)
    )
    report = follow_back_by_source_and_topic(events, now=now)

    assert set(report.keys()) == {"suggestions", "timeline"}
    assert report["suggestions"]["follow_back_48h"]["matured"] == 31
    assert report["timeline"]["follow_back_48h"]["matured"] == 31

    by_topic = report["suggestions"]["by_topic"]
    assert "culture" in by_topic
    assert by_topic["culture"]["follow_back_48h"]["matured"] == 31

    by_topic_timeline = report["timeline"]["by_topic"]
    assert "tech" in by_topic_timeline
    assert by_topic_timeline["tech"]["follow_back_48h"]["matured"] == 31


def test_load_follow_outcomes_reads_events(tmp_path):
    outcomes_path = tmp_path / "follow_outcomes.json"
    payload = {
        "version": 1,
        "events": [
            {
                "did": "did1",
                "source": "suggestions",
                "topic": "culture",
                "followed_at": "2026-12-05T12:00:00+00:00",
                "follow_back_at": "2026-12-06T12:00:00+00:00",
                "unfollowed_at": None,
            }
        ],
    }
    with open(outcomes_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)

    events = load_follow_outcomes(outcomes_path)
    assert len(events) == 1
    assert events[0]["source"] == "suggestions"
    assert events[0]["topic"] == "culture"


def test_classify_coverage_gap():
    assert (
        classify_coverage_gap(complete=False, observed=10, profile_count=100)
        == "pagination"
    )
    assert (
        classify_coverage_gap(complete=True, observed=76, profile_count=100)
        == "unknown"
    )
    assert classify_coverage_gap(complete=True, observed=100, profile_count=100) is None
    assert classify_coverage_gap(complete=True, observed=101, profile_count=100) is None
    assert classify_coverage_gap(complete=True, observed=76, profile_count=None) is None
    assert classify_coverage_gap(complete=True, observed=76, profile_count="bad") is None
