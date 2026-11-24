"""Report Antigravity CLI (agy) token usage to Hydra.

Each conversation keeps the whole trajectory in
`brain/<conversation>/.system_generated/logs/transcript.jsonl`, one step per
line with a stable `step_index`; every model call is a PLANNER_RESPONSE row
carrying its own (not cumulative) counters, with `input_tokens` excluding
`cache_read_tokens`. Rows key as `agy:<conversation>:<step_index>`, so a replay
is a no-op under the server's INSERT OR IGNORE.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from hydra_cli import api
from hydra_cli.usage import CHUNK, state_dir
from hydra_cli.usage_codex import _handshake

HARNESS = "antigravity-cli"
# One file per conversation, never a shared map: hooks of parallel sessions
# write concurrently, and a read-modify-write of one map loses entries.
_OFFSETS_DIR = "agy-sweep"
_CWD_DIR = "agy-cwd"
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_TRANSCRIPT = Path(".system_generated", "logs", "transcript.jsonl")
_SUBAGENTS = Path(".system_generated", "subagents")
_EFFORT_RE = re.compile(r"-(low|medium|high|xhigh|max)$")
# A root conversation whose transcripts (subagents' included) sat this long is
# treated as finished: its Stop may never fire (headless soft-deny exit, kill).
STALE_SECONDS = 600.0
_STALE_ENV = "HYDRA_AGY_STALE_SECONDS"


def brain_root() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "brain"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load_offsets() -> dict[str, int]:
    offsets: dict[str, int] = {}
    for path in sorted((state_dir() / _OFFSETS_DIR).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            offsets.update(
                (k, v) for k, v in data.items()
                if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
            )
    return offsets


def _save_offsets(root_id: str, offsets: dict[str, int]) -> None:
    path = state_dir() / _OFFSETS_DIR / f"{root_id}.json"
    _write_atomic(path, json.dumps(offsets, indent=2, sort_keys=True) + "\n")


def _load_cwds() -> dict[str, str]:
    cwds: dict[str, str] = {}
    for path in (state_dir() / _CWD_DIR).glob("*"):
        if path.name.startswith(".") or not _ID_RE.fullmatch(path.name):
            continue
        try:
            cwd = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if cwd:
            cwds[path.name] = cwd
    return cwds


def remember_cwd(conversation_id: Any, cwd: Any) -> None:
    """The transcript carries no cwd; the SessionStart and Stop payloads do."""
    if not (isinstance(conversation_id, str) and _ID_RE.fullmatch(conversation_id)):
        return
    if not (isinstance(cwd, str) and cwd):
        return
    path = state_dir() / _CWD_DIR / conversation_id
    try:
        if path.read_text(encoding="utf-8") == cwd:
            return
    except (OSError, UnicodeError):
        pass
    _write_atomic(path, cwd)


def _subagents(base: Path) -> dict[str, dict[str, Any]]:
    """child conversation -> {parent, type, cwd} from each parent's descriptors."""
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(base.glob(f"*/{_SUBAGENTS.as_posix()}/*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        child = data.get("conversationId")
        if not isinstance(child, str) or not child:
            continue
        descriptor = data.get("subagentDescriptor")
        kind = descriptor.get("typeName") if isinstance(descriptor, dict) else None
        uris = data.get("workspaceUris")
        # Only POSIX file URIs are decoded; agy setup here is bash/POSIX.
        cwd = None
        if isinstance(uris, list) and uris and isinstance(uris[0], str):
            uri = urlparse(uris[0])
            if uri.scheme == "file" and uri.path:
                cwd = unquote(uri.path)
        found[child] = {
            "parent": path.parents[2].name,
            "type": kind if isinstance(kind, str) else None,
            "cwd": cwd,
        }
    return found


def _root(conversation: str, subagents: dict[str, dict[str, Any]]) -> str:
    seen = {conversation}
    while conversation in subagents:
        parent = subagents[conversation]["parent"]
        if parent in seen:
            break
        seen.add(parent)
        conversation = parent
    return conversation


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def parse_file(
    path: str,
    conversation: str,
    offset: int = 0,
    *,
    cwd: str | None = None,
    is_subagent: bool = False,
    agent_type: str | None = None,
    ends: list[int] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Rows for complete lines after `offset`; a shrunken file is reread from zero.

    `ends`, when given, receives each row's line-end offset, for checkpoints
    finer than the whole file.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return [], offset
    start = 0 if size < offset else offset
    rows: list[dict[str, Any]] = []
    row_ends: list[int] = []
    pos = start
    try:
        with open(path, "rb") as handle:
            handle.seek(start)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break
                pos += len(raw)
                try:
                    rec = json.loads(raw.decode("utf-8", "replace"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict) or rec.get("type") != "PLANNER_RESPONSE":
                    continue
                step = rec.get("step_index")
                model = rec.get("model")
                ts = rec.get("created_at")
                if isinstance(step, bool) or not isinstance(step, int):
                    continue
                if not (isinstance(model, str) and model and isinstance(ts, str) and ts):
                    continue
                counts = {
                    key: _count(rec.get(key))
                    for key in ("input_tokens", "cache_read_tokens", "output_tokens")
                }
                if not any(counts.values()):
                    continue
                effort = _EFFORT_RE.search(model)
                rows.append(
                    {
                        "message_id": f"agy:{conversation}:{step}",
                        "ts": ts,
                        "model": model,
                        "harness": HARNESS,
                        "cwd": cwd,
                        "effort": effort.group(1) if effort else None,
                        "is_subagent": is_subagent,
                        "agent_type": agent_type,
                        "service_tier": None,
                        "speed": None,
                        "input_tokens": counts["input_tokens"],
                        "output_tokens": counts["output_tokens"],
                        "cache_read_tokens": counts["cache_read_tokens"],
                        "cache_write_5m_tokens": 0,
                        "cache_write_1h_tokens": 0,
                        "web_search_requests": 0,
                        "web_fetch_requests": 0,
                    }
                )
                row_ends.append(pos)
    except OSError as exc:
        print(f"hydra usage sweep [agy]: cannot read {path}: {exc}", file=sys.stderr)
        return [], offset
    if ends is not None:
        ends.extend(row_ends)
    return rows, pos


def _stale_seconds() -> float:
    try:
        return float(os.environ.get(_STALE_ENV, ""))
    except ValueError:
        return STALE_SECONDS


def _stale_roots(by_root: dict[str, list[Path]], stale_after: float) -> set[str]:
    """Roots whose newest transcript, subagents' included, is older than `stale_after`."""
    cutoff = time.time() - stale_after
    stale: set[str] = set()
    for root_id, paths in by_root.items():
        try:
            newest = max(path.stat().st_mtime for path in paths)
        except OSError:
            continue
        if newest <= cutoff:
            stale.add(root_id)
    return stale


def run_sweep(
    root: str | None = None,
    *,
    reset: bool = False,
    conversation: str | None = None,
    stale_after: float | None = None,
) -> int:
    """Sweep every transcript, or one root conversation plus finished others.

    The Stop hook passes its own conversation: another conversation's first
    turn may still be running, and sending its rows before its Stop records
    the cwd would pin them to no project for good. Other roots idle for
    `stale_after` seconds are swept after it, since their Stop may never come.
    A stale root with no recorded cwd is sent with none: nothing will record
    it later short of a resume, and an unattributed cost beats a missing one.
    Offsets are saved per root right after its post, so a hook killed at its
    deadline keeps what it already sent.
    """
    base = Path(root) if root else brain_root()
    if not base.is_dir():
        print(f"hydra usage sweep [agy]: no brain root at {base}", file=sys.stderr)
        return 1

    offsets = {} if reset else _load_offsets()
    cwds = _load_cwds()
    subagents = _subagents(base)
    by_root: dict[str, list[Path]] = {}
    for path in sorted(base.glob(f"*/{_TRANSCRIPT.as_posix()}")):
        root_id = _root(path.parents[2].name, subagents)
        if _ID_RE.fullmatch(root_id):
            by_root.setdefault(root_id, []).append(path)
    if conversation is None:
        order = sorted(by_root)
    else:
        wait = _stale_seconds() if stale_after is None else stale_after
        others = sorted(_stale_roots(by_root, wait) - {conversation})
        order = ([conversation] if conversation in by_root else []) + others

    handshake: bool | None = None
    total = scanned = 0
    for root_id in order:
        # (path, line-end offset, row), in file order; `final` is each changed
        # file's end. Offsets advance per accepted chunk, so a hook killed at
        # its deadline mid-root never resends what the server already took.
        entries: list[tuple[str, int, dict[str, Any]]] = []
        final: dict[str, int] = {}
        progress: dict[str, int] = {}
        for path in by_root[root_id]:
            path_str = str(path)
            old = offsets.get(path_str, 0)
            try:
                size = path.stat().st_size
            except OSError:
                continue
            progress[path_str] = old
            if size == old:
                continue
            owner = path.parents[2].name
            child = subagents.get(owner)
            cwd = cwds.get(owner) or (child or {}).get("cwd") or cwds.get(root_id)
            ends: list[int] = []
            found, final[path_str] = parse_file(
                path_str,
                owner,
                old,
                cwd=cwd,
                is_subagent=child is not None,
                agent_type=(child or {}).get("type"),
                ends=ends,
            )
            entries.extend((path_str, end, row) for end, row in zip(ends, found, strict=True))
            scanned += 1
        if not final:
            continue
        if entries:
            if handshake is None:
                handshake = _handshake()
            if not handshake:
                return 0
        for start in range(0, max(len(entries), 1), CHUNK):
            chunk = entries[start : start + CHUNK]
            if chunk:
                status, body = api.post(
                    "/api/usage/messages",
                    {"session_id": root_id, "messages": [row for _p, _e, row in chunk]},
                )
                if status not in (200, 204):
                    print(
                        f"hydra usage sweep [agy]: POST failed ({status}): {body}",
                        file=sys.stderr,
                    )
                    return 1
                total += len(chunk)
                for path_str, end, _row in chunk:
                    progress[path_str] = end
            rest = entries[start + CHUNK :]
            pending = rest[0][0] if rest else None
            for path_str, end in final.items():
                if path_str == pending:
                    break
                progress[path_str] = end
            try:
                _save_offsets(root_id, progress)
            except OSError as exc:
                print(f"hydra usage sweep [agy]: cannot save state: {exc}", file=sys.stderr)
                return 1
    print(
        f"hydra usage sweep [agy]: {total} rows from {scanned} changed transcripts",
        file=sys.stderr,
    )
    return 0
