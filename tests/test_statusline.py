"""Status-line rendering: context bar, 250k split flag, prompt-cache countdown."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

# hydra_statusline.py ships beside setup.sh, not inside the hydra_cli package: it
# runs on every assistant message and must not pay the package import.
_SPEC = importlib.util.spec_from_file_location(
    "hydra_statusline",
    Path(__file__).resolve().parents[1] / "client" / "hydra_statusline.py",
)
assert _SPEC and _SPEC.loader
statusline = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(statusline)

NOW = datetime(2026, 8, 16, 12, 0, 0, tzinfo=UTC)


def _payload(**kwargs):
    base = {
        "model": {"display_name": "Opus"},
        "context_window": {"used_percentage": 32, "total_input_tokens": 64_000},
    }
    base.update(kwargs)
    return base


def _transcript(tmp_path: Path, records: list[dict]) -> str:
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return str(path)


def _turn(
    minutes_ago: float,
    *,
    ttl_1h: int = 4096,
    ttl_5m: int = 0,
    cache_read: int = 0,
    gap_s: int = 20,
):
    started = NOW - timedelta(minutes=minutes_ago)
    return [
        {"type": "user", "timestamp": started.isoformat().replace("+00:00", "Z")},
        {
            "type": "assistant",
            "timestamp": (started + timedelta(seconds=gap_s))
            .isoformat()
            .replace("+00:00", "Z"),
            "message": {
                "id": "msg_1",
                "usage": {
                    "cache_read_input_tokens": cache_read,
                    "cache_creation": {
                        "ephemeral_1h_input_tokens": ttl_1h,
                        "ephemeral_5m_input_tokens": ttl_5m,
                    },
                },
            },
        },
    ]


def test_bar_and_model_only_by_default():
    assert statusline.render(_payload(), now=NOW) == "[Opus] ▓▓▓░░░░░░░ 32%"


def test_split_flag_past_threshold():
    out = statusline.render(
        _payload(context_window={"used_percentage": 62, "total_input_tokens": 312_345}),
        now=NOW,
    )
    assert "312k SPLIT" in out
    assert statusline.RED in out


@pytest.mark.parametrize("tokens", [0, 250_000])
def test_no_split_flag_at_or_below_threshold(tokens):
    """0 is the pre-first-API-call value, not a small context."""
    payload = _payload(context_window={"used_percentage": 0, "total_input_tokens": tokens})
    assert "SPLIT" not in statusline.render(payload, now=NOW)


def test_split_threshold_env_override(monkeypatch):
    monkeypatch.setenv("HYDRA_STATUSLINE_SPLIT_TOKENS", "50000")
    assert "64k SPLIT" in statusline.render(_payload(), now=NOW)


def test_cache_countdown_anchors_on_the_request_not_the_response(tmp_path):
    """The cache is written when the request goes out, so a slow turn must not
    buy back its own duration - a 12-minute turn started 20 minutes ago leaves
    40 minutes, not 52."""
    path = _transcript(tmp_path, _turn(20, gap_s=12 * 60))
    out = statusline.render(_payload(transcript_path=path), now=NOW)
    assert "⧗ 40m" in out


def test_cache_countdown_is_amber_near_expiry(tmp_path):
    path = _transcript(tmp_path, _turn(54, gap_s=0))
    out = statusline.render(_payload(transcript_path=path), now=NOW)
    assert "⧗ 6m" in out
    assert statusline.AMBER in out


def test_cache_reads_cold_past_the_ttl(tmp_path):
    path = _transcript(tmp_path, _turn(72, gap_s=0))
    out = statusline.render(_payload(transcript_path=path), now=NOW)
    assert "⧗ cold" in out


def test_five_minute_bucket_shortens_the_window(tmp_path):
    """An overage session drops to 5m writes; counting down from 60 would show
    47 minutes on a cache that died 3 minutes ago."""
    path = _transcript(tmp_path, _turn(8, ttl_1h=0, ttl_5m=4096, gap_s=0))
    assert "⧗ cold" in statusline.render(_payload(transcript_path=path), now=NOW)


def test_a_write_less_turn_keeps_the_last_observed_bucket(tmp_path):
    """A pure cache-read writes nothing. Assuming a default there would report
    58m left on a 5m entry with ~3m to live, so the TTL comes from the newest
    turn that actually wrote one - while the anchor stays the newest request,
    because the read refreshed the entry it hit."""
    records = [
        *_turn(9, ttl_1h=0, ttl_5m=4096, gap_s=0),
        *_turn(2, ttl_1h=0, ttl_5m=0, cache_read=140_000, gap_s=0),
    ]
    path = _transcript(tmp_path, records)
    assert "⧗ 3m" in statusline.render(_payload(transcript_path=path), now=NOW)


def test_unknown_ttl_shows_no_segment(tmp_path):
    """No bucket anywhere in the tail: the TTL is unknown, and unknown is
    reported as silence rather than as a guess."""
    path = _transcript(
        tmp_path, _turn(10, ttl_1h=0, ttl_5m=0, cache_read=140_000, gap_s=0)
    )
    out = statusline.render(_payload(transcript_path=path), now=NOW)
    assert "⧗" not in out
    assert out == "[Opus] ▓▓▓░░░░░░░ 32%"


def test_trailing_metadata_records_do_not_move_the_anchor(tmp_path):
    """`mode`, `ai-title` and friends are appended with no timestamp long after
    the last request - the reason mtime is unusable here."""
    records = [
        *_turn(20, gap_s=0),
        {"type": "mode", "mode": "default"},
        {"type": "ai-title", "title": "something"},
    ]
    path = _transcript(tmp_path, records)
    assert "⧗ 40m" in statusline.render(_payload(transcript_path=path), now=NOW)


def test_newest_turn_wins(tmp_path):
    path = _transcript(tmp_path, _turn(50, gap_s=0) + _turn(10, gap_s=0))
    assert "⧗ 50m" in statusline.render(_payload(transcript_path=path), now=NOW)


def test_tail_read_drops_the_truncated_first_line(tmp_path):
    path = Path(_transcript(tmp_path, _turn(10, gap_s=0)))
    records = statusline.tail_records(str(path), limit=path.stat().st_size - 10)
    assert all(isinstance(r, dict) for r in records)
    assert records[-1]["type"] == "assistant"


def test_missing_transcript_degrades_to_no_segment(tmp_path):
    out = statusline.render(_payload(transcript_path=str(tmp_path / "gone.jsonl")), now=NOW)
    assert out == "[Opus] ▓▓▓░░░░░░░ 32%"


def test_malformed_payload_still_renders():
    assert statusline.render({}, now=NOW).startswith("[] ")
    assert statusline.render(
        {"model": "opus", "context_window": {"used_percentage": "x"}}, now=NOW
    ).endswith("0%")


# --- 5-hour usage meter (Sisyphus #472) ---

RESETS = NOW.timestamp() + 2 * 3600


def _limits(pct: float, resets: float = RESETS, week: float | None = None) -> dict:
    limits = {"five_hour": {"used_percentage": pct, "resets_at": resets}}
    if week is not None:
        limits["seven_day"] = {"used_percentage": week, "resets_at": resets + 86400}
    return {"rate_limits": limits, "session_id": "s-1"}


def test_usage_segment_below_amber_has_no_clock():
    out = statusline.render(_payload(**_limits(42.6)), now=NOW)
    assert "5h 42%" in out
    assert "↻" not in out


@pytest.mark.parametrize(("pct", "color"), [(70, "AMBER"), (89.9, "AMBER"), (90, "RED")])
def test_usage_segment_colors_and_reset_clock(pct, color):
    out = statusline.render(_payload(**_limits(pct)), now=NOW)
    clock = datetime.fromtimestamp(RESETS).strftime("%H:%M")
    assert f"5h {int(pct)}% ↻{clock}" in out
    assert getattr(statusline, color) + "5h" in out


def test_usage_segment_absent_once_the_window_has_reset():
    out = statusline.render(_payload(**_limits(95, resets=NOW.timestamp() - 1)), now=NOW)
    assert "5h" not in out


def test_render_prefers_the_merged_meter_over_the_payload():
    """An idle session's own reading is old; the file holds the freshest."""
    meter = {"five_hour": {"used_percentage": 81, "resets_at": RESETS}}
    out = statusline.render(_payload(**_limits(40)), now=NOW, meter=meter)
    assert "5h 81%" in out


def _merge(
    stored: dict,
    pct: float,
    resets: float = RESETS,
    week: float | None = None,
    observed: float | None = None,
):
    return statusline.merge_meter(stored, _limits(pct, resets, week), NOW, "s-2", observed)


def test_merge_takes_a_higher_reading_in_the_same_window():
    stored = _merge({}, 40, observed=NOW.timestamp() - 60)
    # resets_at jitter stays one window
    merged = _merge(stored, 55, resets=RESETS + 30, observed=NOW.timestamp())
    assert merged["five_hour"]["used_percentage"] == 55
    assert merged["five_hour"]["session_id"] == "s-2"
    assert merged["five_hour"]["seen_at"] == int(NOW.timestamp())


def test_merge_keeps_the_stored_value_against_a_lower_or_older_reading():
    stored = _merge({}, 60)
    assert _merge(stored, 35) == stored  # a stale idle session in the same window
    assert _merge(stored, 99, resets=RESETS - 5 * 3600) == stored  # an earlier window


def test_merge_a_new_window_replaces_even_when_lower():
    stored = _merge({}, 97, resets=NOW.timestamp() - 60)
    merged = _merge(stored, 3, resets=RESETS + 3 * 3600)
    assert merged["five_hour"]["used_percentage"] == 3


LATER = NOW + timedelta(minutes=5)


def _seen(minutes: float) -> float:
    return (NOW + timedelta(minutes=minutes)).timestamp()


def test_merge_a_lower_reading_taken_later_replaces_it():
    """#659: the weekly entry stood at 98% for two days while the account read 41%."""
    stored = statusline.merge_meter({}, _limits(60, week=98), NOW, "s-1", _seen(0))
    merged = statusline.merge_meter(stored, _limits(60, week=41), LATER, "s-3", _seen(4))
    assert merged["seven_day"]["used_percentage"] == 41
    assert merged["seven_day"]["seen_at"] == int(_seen(4))  # when taken, not when written
    assert merged["five_hour"]["seen_at"] == int(_seen(4))  # equal: re-confirmed


def test_merge_an_idle_sessions_older_reading_loses_higher_or_lower():
    """Review of #659: an open idle session holding the old 98% must not take the
    entry back from the fresh 41% at its next render."""
    stored = statusline.merge_meter({}, _limits(41), LATER, "s-1", _seen(4))
    for pct in (98, 35, 41):
        assert statusline.merge_meter(stored, _limits(pct), LATER, "s-2", _seen(-60)) == stored


def test_merge_without_an_observation_never_replaces_the_same_window():
    """Review of #659: an unobserved high reading stamped now would lock out every
    real one until a later response; it only fills an empty meter, unstamped."""
    stored = statusline.merge_meter({}, _limits(60), NOW, "s-1", _seen(0))
    for pct in (35, 98):
        assert statusline.merge_meter(stored, _limits(pct), LATER, "s-2") == stored
    unstamped = _merge({}, 98)
    assert "seen_at" not in unstamped["five_hour"]
    assert _merge(unstamped, 41, observed=_seen(0))["five_hour"]["used_percentage"] == 41


def test_merge_two_sessions_answered_in_the_same_second_do_not_take_turns():
    stored = statusline.merge_meter({}, _limits(50), LATER, "s-1", _seen(0) + 0.3)
    assert statusline.merge_meter(stored, _limits(49), LATER, "s-2", _seen(0) + 0.8) == stored


@pytest.mark.parametrize("seen", [None, "x", _seen(10) * 1000, _seen(60)])
def test_merge_a_missing_or_future_seen_at_orders_nothing(seen):
    stored = {"five_hour": {"used_percentage": 98, "resets_at": RESETS, "seen_at": seen}}
    merged = statusline.merge_meter(stored, _limits(41), LATER, "s-2", _seen(4))
    assert merged["five_hour"]["used_percentage"] == 41


def _record(minutes: float, model: str = "claude-opus-5-5", kind: str = "assistant") -> str:
    stamp = (NOW + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
    return json.dumps({"type": kind, "timestamp": stamp, "message": {"model": model}}) + "\n"


def test_last_response_at_skips_synthetic_and_non_assistant_records():
    lines = _record(1) + _record(2, kind="user") + _record(3, model="<synthetic>")
    records = [json.loads(line) for line in lines.splitlines()] + [{"type": "ai-title"}]
    assert statusline.last_response_at(records) == _seen(1)
    assert statusline.last_response_at([{"type": "user", "timestamp": "x"}]) is None


def test_observed_at_takes_the_newest_of_lead_and_subagents(tmp_path):
    lead = tmp_path / "s-1.jsonl"
    lead.write_text(_record(1), encoding="utf-8")
    assert statusline.observed_at(str(lead)) == _seen(1)
    agents = tmp_path / "s-1" / "subagents"
    agents.mkdir(parents=True)
    (agents / "agent-a.jsonl").write_text(_record(3), encoding="utf-8")
    (agents / "agent-a.meta.json").write_text("{}", encoding="utf-8")
    assert statusline.observed_at(str(lead)) == _seen(3)
    assert statusline.observed_at(str(tmp_path / "missing.jsonl")) is None


def test_update_meter_takes_a_lower_reading_from_a_fresh_transcript(tmp_path):
    path = tmp_path / "hydra-usage.json"
    statusline.update_meter(_limits(50, week=98), NOW, str(path))
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_record(1), encoding="utf-8")
    payload = {**_limits(50, week=41), "transcript_path": str(transcript)}
    statusline.update_meter(payload, NOW + timedelta(minutes=2), str(path))
    assert json.loads(path.read_text(encoding="utf-8"))["seven_day"]["used_percentage"] == 41


def test_merge_windows_are_independent_and_absent_ones_untouched():
    stored = _merge({}, 50, week=20, observed=NOW.timestamp() - 60)
    merged = statusline.merge_meter(stored, {"rate_limits": {}}, NOW, "s-3")
    assert merged == stored
    merged = _merge(stored, 50, week=21, observed=NOW.timestamp())
    assert merged["seven_day"]["used_percentage"] == 21
    assert merged["five_hour"]["used_percentage"] == 50  # re-confirmed, same value


def test_update_meter_writes_and_survives_a_corrupt_file(tmp_path):
    path = tmp_path / "hydra-usage.json"
    path.write_text("{not json", encoding="utf-8")
    meter = statusline.update_meter(_limits(44), NOW, str(path))
    assert json.loads(path.read_text(encoding="utf-8")) == meter
    assert meter["five_hour"]["used_percentage"] == 44
    assert not list(tmp_path.glob("*.tmp"))


def test_update_meter_without_rate_limits_writes_nothing(tmp_path):
    path = tmp_path / "hydra-usage.json"
    assert statusline.update_meter(_payload(), NOW, str(path)) == {}
    assert not path.exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"used_percentage": float("nan"), "resets_at": RESETS},
        {"used_percentage": 95, "resets_at": float("inf")},
        {"used_percentage": 95, "resets_at": RESETS * 1000},  # milliseconds
        {"used_percentage": 150, "resets_at": RESETS},
        {"used_percentage": -5, "resets_at": RESETS},
        {"used_percentage": True, "resets_at": RESETS},
        {"used_percentage": "95", "resets_at": RESETS},
    ],
)
def test_implausible_readings_are_ignored_both_ways(bad):
    """A bad reading never replaces a stored one, and a bad stored one never
    blocks the next real reading nor shows in the line (#472 review)."""
    stored = _merge({}, 50)
    assert statusline.merge_meter(stored, {"rate_limits": {"five_hour": bad}}, NOW, "s") == stored
    healed = _merge({"five_hour": bad}, 12)
    assert healed["five_hour"]["used_percentage"] == 12
    assert "5h" not in statusline.render(_payload(), now=NOW, meter={"five_hour": bad})


def test_update_meter_leaves_no_tmp_file_when_the_replace_fails(tmp_path, monkeypatch):
    def refuse(*_):
        raise OSError("busy")

    monkeypatch.setattr(statusline.os, "replace", refuse)
    meter = statusline.update_meter(_limits(44), NOW, str(tmp_path / "hydra-usage.json"))
    assert meter["five_hour"]["used_percentage"] == 44
    assert not list(tmp_path.iterdir())
