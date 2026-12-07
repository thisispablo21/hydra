"""Hydra status line: model, context bar, split warning, prompt-cache countdown,
5-hour usage meter.

Reads Claude Code's status-line payload on stdin. Stdlib only and imported from
nothing - it runs on every assistant message, so `python -m hydra_cli` (95ms of
package import here, against 29ms for bare python) is too heavy a front door.

Two segments beyond the context bar:

  * `312k SPLIT` past 250k input tokens. Cost is the integral of a growing
    context over turns, so splitting the session beats any per-read saving.
  * `⧗ 47m` until the prompt cache expires. Nothing in the status-line payload
    exposes the cache TTL, so it comes from the transcript: the last API
    response's `message.usage.cache_creation` says which bucket was written
    (1h or 5m), and the request that wrote it is the anchor.
  * `5h 42%` of the claude.ai 5-hour usage limit, from `rate_limits`, with the
    reset clock from 70%. Every run also writes the meter to `USAGE_FILE`, the
    only place a hook or a session can read it (Sisyphus #472).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import sys
from datetime import UTC, datetime
from typing import Any

# Flag at an absolute token count, not a fraction: the evidence is absolute
# (sessions past 250k peak carry 89.2% of all cache-read tokens) and the
# fraction moves with the model's window. Only ever fires on a 1M-context
# model - a 200k window auto-compacts long before this.
SPLIT_TOKENS = 250_000
AMBER_MINUTES = 10
TAIL_BYTES = 256 * 1024
USAGE_FILE = os.path.join(os.path.expanduser("~"), ".claude", "hydra-usage.json")
USAGE_WINDOWS = ("five_hour", "seven_day")
USAGE_AMBER = 70
USAGE_RED = 90  # the line usage-guard (agent-config) refuses new agents at
# Readings whose resets_at lie closer than this belong to the same window.
SAME_WINDOW_S = 600
# A reset further ahead than this is not a reading of that window (a millisecond
# or infinite resets_at would otherwise freeze the meter for good).
USAGE_HORIZON_S = {"five_hour": 6 * 3600, "seven_day": 8 * 86400}

RESET = "\033[0m"
RED = "\033[1;31m"
AMBER = "\033[33m"
DIM = "\033[2m"


def _split_threshold() -> int:
    try:
        return int(os.environ.get("HYDRA_STATUSLINE_SPLIT_TOKENS") or SPLIT_TOKENS)
    except ValueError:
        return SPLIT_TOKENS


def _parse_ts(value: Any) -> datetime | None:
    """Transcript timestamps are ISO-8601 UTC with a `Z` suffix."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def tail_records(path: str, limit: int = TAIL_BYTES) -> list[dict[str, Any]]:
    """Parse the last `limit` bytes of a transcript. Transcripts reach tens of
    MB, and only the newest turn is wanted, so this never reads the whole file."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            chunk = fh.read()
    except OSError:
        return []
    if size > limit:
        _, _, chunk = chunk.partition(b"\n")  # drop the truncated first line
    records = []
    for line in chunk.splitlines():
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _ttl_of(usage: dict[str, Any]) -> int | None:
    """TTL minutes implied by the bucket this turn wrote, or None if it wrote none."""
    creation = usage.get("cache_creation")
    if not isinstance(creation, dict):
        return None
    if int(creation.get("ephemeral_1h_input_tokens") or 0) > 0:
        return 60
    if int(creation.get("ephemeral_5m_input_tokens") or 0) > 0:
        return 5
    return None


def cache_state(records: list[dict[str, Any]]) -> tuple[datetime, int] | None:
    """Return (request start, TTL minutes) for the newest API response, or None.

    Anchored on the *request*, not the response: the cache is written when the
    request goes out, so anchoring on the assistant record would over-report the
    remaining time by the whole turn duration (median 19s but minutes on a
    subagent-heavy turn). The user record that triggered the request is the
    closest available proxy for that moment.

    Deliberately not `stat`: metadata-only records (`mode`, `ai-title`,
    `bridge-session`, ...) carry no timestamp and are appended long after the
    last request, so mtime runs days ahead of the transcript's own clock.

    The TTL comes from the newest turn that actually WROTE a bucket, which is
    not always the newest turn: a pure cache-read writes nothing, and assuming
    a default there would report 58m left on a 5m entry with 3m to live. The
    anchor still comes from the newest request, because a read refreshes the
    entry it hit. No write anywhere in the tail means the TTL is unknown, and
    an unknown TTL is reported as no segment rather than as a guess.
    """
    anchor = None
    for index in range(len(records) - 1, -1, -1):
        record = records[index]
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            continue
        usage = message.get("usage")
        started = _parse_ts(record.get("timestamp"))
        if not isinstance(usage, dict) or started is None:
            continue
        if anchor is None:
            for prior in range(index - 1, -1, -1):
                if records[prior].get("type") == "user":
                    triggered = _parse_ts(records[prior].get("timestamp"))
                    if triggered is not None:
                        started = triggered
                    break
            anchor = started
        ttl = _ttl_of(usage)
        if ttl is not None:
            return anchor, ttl
    return None


def _cache_segment(payload: dict[str, Any], now: datetime) -> str | None:
    transcript = payload.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return None
    state = cache_state(tail_records(transcript))
    if state is None:
        return None
    started, ttl = state
    remaining = ttl * 60 - (now - started).total_seconds()
    if remaining <= 0:
        return f"{DIM}⧗ cold{RESET}"
    if remaining < 60:
        return f"{AMBER}⧗ <1m{RESET}"
    minutes = int(remaining // 60)  # floor: under-report rather than over-promise
    color = AMBER if minutes < AMBER_MINUTES else DIM
    return f"{color}⧗ {minutes}m{RESET}"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _reading(entry: Any, window: str, now: datetime) -> dict[str, float] | None:
    """A plausible reading or None: a finite percentage from 0 to 100 and a reset
    no further ahead than the window can lie."""
    if not isinstance(entry, dict):
        return None
    pct = _number(entry.get("used_percentage"))
    resets = _number(entry.get("resets_at"))
    if pct is None or resets is None or not 0 <= pct <= 100:
        return None
    if resets > now.timestamp() + USAGE_HORIZON_S[window]:
        return None
    return {"used_percentage": pct, "resets_at": resets}


def last_response_at(records: list[dict[str, Any]]) -> float | None:
    """When this transcript last got an API response: the newest assistant record's
    timestamp (Unix seconds), or None. Not `stat`, for the reason in `cache_state`;
    `<synthetic>` records (Claude Code's own, e.g. after a failed request) are no
    response."""
    for record in reversed(records):
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            continue
        if message.get("model") == "<synthetic>":
            continue
        started = _parse_ts(record.get("timestamp"))
        if started is not None:
            return started.timestamp()
    return None


def observed_at(transcript: str) -> float | None:
    """When this session's rate_limits last moved: its newest API response, the
    lead's or a subagent's. The store is process-wide, so a background fan-out
    moves the reading while the lead transcript stands still (#472)."""
    times = [last_response_at(tail_records(transcript))]
    subagents = os.path.join(os.path.splitext(transcript)[0], "subagents")
    with contextlib.suppress(OSError):
        files = [e for e in os.scandir(subagents) if e.name.endswith(".jsonl")]
        if files:
            newest = max(files, key=lambda e: e.stat().st_mtime)
            times.append(last_response_at(tail_records(newest.path)))
    known = [t for t in times if t is not None]
    return max(known) if known else None


def merge_meter(
    stored: dict[str, Any],
    payload: dict[str, Any],
    now: datetime,
    session_id: str,
    observed: float | None = None,
) -> dict[str, Any]:
    """Fold this session's reading into the stored meter, per window.

    Every open session re-renders every `refreshInterval` with its OWN last
    reading, so an idle session would overwrite a fresh value with an old one.
    `seen_at` is when a reading was taken (`observed`, the session's newest API
    response), and in the same window only a reading taken later replaces the
    stored one, higher or lower: the percentage can fall inside a window (#659:
    the weekly entry stood at 98% for two days while the account read 41%), and
    the old highest-wins rule let an idle session's old high reading back in.
    An earlier window never replaces what is stored. Without `observed` (no
    transcript, or no real response in its tail) a reading only fills an empty
    meter or opens a newer window, and carries no `seen_at`, since when it was
    taken is unknown; any observed reading replaces it. Seconds are whole on both
    sides, so two sessions answered in the same second do not take turns.
    """
    limits = payload.get("rate_limits")
    limits = limits if isinstance(limits, dict) else {}
    taken = int(observed) if observed is not None else None
    merged = dict(stored)
    for window in USAGE_WINDOWS:
        new = _reading(limits.get(window), window, now)
        if new is None:
            continue
        old = _reading(stored.get(window), window, now)
        if old is not None:
            if new["resets_at"] < old["resets_at"] - SAME_WINDOW_S:
                continue  # an earlier window
            if new["resets_at"] <= old["resets_at"] + SAME_WINDOW_S:  # the same window
                seen = _number(stored[window].get("seen_at"))
                if seen is not None and seen > now.timestamp():
                    seen = None  # a future or millisecond stamp orders nothing
                if taken is None or (seen is not None and taken <= seen):
                    continue
        entry: dict[str, Any] = {**new, "session_id": session_id}
        if taken is not None:
            entry["seen_at"] = taken
        merged[window] = entry
    return merged


def update_meter(payload: dict[str, Any], now: datetime, path: str = USAGE_FILE) -> dict[str, Any]:
    """Merge into `path` and write it atomically when it changed; return the meter."""
    try:
        with open(path, encoding="utf-8") as fh:
            stored = json.load(fh)
    except (OSError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    session_id = payload.get("session_id")
    transcript = payload.get("transcript_path")
    observed = observed_at(transcript) if isinstance(transcript, str) and transcript else None
    merged = merge_meter(
        stored, payload, now, session_id if isinstance(session_id, str) else "", observed
    )
    if merged != stored:
        tmp = f"{path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(merged, fh, indent=2)
            os.replace(tmp, path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    return merged


def _usage_segment(meter: dict[str, Any], now: datetime) -> str | None:
    reading = _reading(meter.get("five_hour"), "five_hour", now)
    if reading is None or reading["resets_at"] <= now.timestamp():
        return None
    pct = int(reading["used_percentage"])
    if pct < USAGE_AMBER:
        return f"{DIM}5h {pct}%{RESET}"
    reset = datetime.fromtimestamp(reading["resets_at"]).strftime("%H:%M")
    color = RED if pct >= USAGE_RED else AMBER
    return f"{color}5h {pct}% ↻{reset}{RESET}"


def render(
    payload: dict[str, Any],
    now: datetime | None = None,
    meter: dict[str, Any] | None = None,
) -> str:
    now = now or datetime.now(UTC)
    model, pct, tokens = "", 0, 0
    entry = payload.get("model")
    if isinstance(entry, dict):
        model = entry.get("display_name") or ""
    window = payload.get("context_window")
    if isinstance(window, dict):
        try:
            pct = int(float(window.get("used_percentage") or 0))
        except (TypeError, ValueError):
            pct = 0
        try:
            tokens = int(window.get("total_input_tokens") or 0)
        except (TypeError, ValueError):
            tokens = 0

    pct = max(0, min(100, pct))
    filled = pct * 10 // 100
    bar = "▓" * filled + "░" * (10 - filled)
    parts = [f"[{model}] {bar} {pct}%"]
    if tokens > _split_threshold():
        parts.append(f"{RED}{tokens // 1000}k SPLIT{RESET}")
    try:
        cache = _cache_segment(payload, now)
    except Exception:
        cache = None
    if cache:
        parts.append(cache)
    try:
        shown = meter if meter is not None else payload.get("rate_limits") or {}
        usage = _usage_segment(shown, now)
    except Exception:
        usage = None
    if usage:
        parts.append(usage)
    return "  ".join(parts)


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    now = datetime.now(UTC)
    try:
        meter = update_meter(payload, now)
    except Exception:
        meter = None
    try:
        print(render(payload, now, meter))
    except Exception:
        print("[statusline]")


if __name__ == "__main__":
    main()
