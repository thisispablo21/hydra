"""Antigravity CLI (agy) hook setup and hook entry points.

agy reads `~/.gemini/config/hooks.json`: top-level keys are named hooks, each
mapping events to handlers. PreToolUse/PostToolUse take `{matcher, hooks}`
groups; SessionStart/PreInvocation/PostInvocation/Stop take flat handler lists.
Payloads are camelCase. On PreToolUse, `{}` and a non-zero exit both deny the
tool call (agy 1.5.16), so every Hydra PreToolUse path emits an explicit
decision; `ask` defers to agy's own permission policy.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from hydra_cli.codex import _index_context, _write_hooks
from hydra_cli.hooks import run_pull as run_pull_hooks
from hydra_cli.skills import gemini_dir, run_pull
from hydra_cli.skills import state_path as skills_state_path
from hydra_cli.sync import MEMORY_INDEX, memory_dir_for_cwd, run_sync

HARNESS = "antigravity-cli"
HYDRA_KEY = "hydra"
ASK = {"decision": "ask"}
# The fallback answers when `python -m hydra_cli` itself cannot run, since a
# failed hook command is a deny on every matched tool call.
_ASK_FALLBACK = '|| echo {\\"decision\\":\\"ask\\"}'
GUARD_MATCHER = "run_command|write_file|edit_file"
_HOOKS: dict[str, Any] = {
    "SessionStart": [
        {
            "type": "command",
            "command": "python -m hydra_cli agy-session-start",
            "timeout": 20,
        }
    ],
    "PreToolUse": [
        {
            "matcher": GUARD_MATCHER,
            "hooks": [
                {
                    "type": "command",
                    "command": f"python -m hydra_cli guard --harness {HARNESS} {_ASK_FALLBACK}",
                    "timeout": 10,
                }
            ],
        }
    ],
    "Stop": [
        {
            "type": "command",
            "command": "python -m hydra_cli agy-stop",
            "timeout": 10,
        }
    ],
}


def hooks_path() -> Path:
    return gemini_dir() / "config" / "hooks.json"


def read_hooks_config() -> tuple[Path, dict[str, Any]]:
    path = hooks_path()
    if path.is_symlink():
        raise ValueError(f"refused symlink: {path}")
    if not path.exists():
        return path, {}
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("top-level value is not an object")
    return path, config


def write_hooks_config(path: Path, config: dict[str, Any]) -> None:
    _write_hooks(path, config)


def _payload() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw else {}
    except (OSError, UnicodeError, ValueError):
        payload = {}
    return payload if isinstance(payload, dict) else {}


def _cwd(payload: dict[str, Any]) -> str:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        return cwd
    paths = payload.get("workspacePaths")
    if isinstance(paths, list) and paths and isinstance(paths[0], str) and paths[0]:
        return paths[0]
    return str(Path.cwd())


def run_session_start() -> int:
    from hydra_cli.usage_agy import remember_cwd

    payload = _payload()
    cwd = _cwd(payload)
    # A Stop that never fires would otherwise leave this conversation cwd-less.
    with contextlib.suppress(Exception):
        remember_cwd(payload.get("conversationId"), cwd)
    with contextlib.redirect_stdout(sys.stderr):
        for label, action in (
            ("memory sync", lambda: run_sync(cwd)),
            ("skills pull", lambda: run_pull(HARNESS)),
            ("hooks pull", lambda: run_pull_hooks(HARNESS)),
        ):
            try:
                action()
            except Exception as exc:
                print(f"agy-session-start: {label} failed: {exc}", file=sys.stderr)

    memory_dir = memory_dir_for_cwd(cwd).absolute()
    header = f"Hydra memory index: {memory_dir}"
    context = header
    index = memory_dir / MEMORY_INDEX
    try:
        if index.is_file():
            context = _index_context(header, index)
    except (OSError, UnicodeError) as exc:
        print(f"agy-session-start: memory index read failed: {exc}", file=sys.stderr)
    step = {"systemMessage": {"systemMessage": context}}
    print(json.dumps({"injectSteps": [step]}))
    return 0


def run_stop() -> int:
    from hydra_cli.usage_agy import remember_cwd, run_sweep

    payload = _payload()
    conversation = payload.get("conversationId")
    try:
        with contextlib.redirect_stdout(sys.stderr):
            if isinstance(conversation, str) and conversation:
                remember_cwd(conversation, _cwd(payload))
                run_sweep(conversation=conversation)
    except Exception as exc:
        print(f"agy-stop: usage sweep failed: {exc}", file=sys.stderr)
    # Anything but "continue" lets agy stop; a failed hook would only add noise.
    print("{}")
    return 0


def _commands(items: list[Any]) -> list[str]:
    out: list[str] = []
    for item in items:
        out.extend(_commands(item["hooks"]) if "hooks" in item else [item["command"]])
    return out


# Commands an earlier setup wrote; add one here when a _HOOKS command changes,
# so setup replaces it instead of leaving a duplicate.
_RETIRED_COMMANDS: frozenset[str] = frozenset()
# Only exact Hydra-written commands are replaced; a user's own handler that
# happens to call hydra_cli is theirs.
_OWN_COMMANDS = frozenset(
    command for items in _HOOKS.values() for command in _commands(items)
) | _RETIRED_COMMANDS


def _own(entry: Any) -> bool:
    command = entry.get("command") if isinstance(entry, dict) else None
    return command in _OWN_COMMANDS


def _merged_hydra(current: Any) -> dict[str, Any]:
    """Hydra's handlers replace its own old ones; foreign handlers keep their place."""
    if current is None:
        current = {}
    if not isinstance(current, dict):
        raise ValueError(f"{HYDRA_KEY} is not an object")
    merged: dict[str, Any] = {}
    for event, items in current.items():
        if not isinstance(items, list):
            # Group fields such as `enabled` are agy's, not events: keep them.
            if event in _HOOKS:
                raise ValueError(f"{HYDRA_KEY}.{event} is not a list")
            merged[event] = items
            continue
        kept: list[Any] = []
        for item in items:
            hooks = item.get("hooks") if isinstance(item, dict) else None
            if isinstance(hooks, list):
                rest = [h for h in hooks if not _own(h)]
                if rest:
                    kept.append({**item, "hooks": rest})
            elif not _own(item):
                kept.append(item)
        merged[event] = kept
    for event, items in _HOOKS.items():
        merged[event] = merged.get(event, []) + json.loads(json.dumps(items))
    return {key: value for key, value in merged.items() if value != []}


def _skills_state_writable() -> str | None:
    """Setup writes agy files first; refuse up front if the pull state cannot follow.

    Saving the state creates a sibling temp file and renames it, so the probe
    does the same in that directory rather than trusting os.access on the file.
    """
    state = skills_state_path(HARNESS)
    probe = state.with_name(f".{state.name}.{os.getpid()}.probe")
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"")
        os.replace(probe, probe)
    except OSError as exc:
        return str(exc)
    finally:
        with contextlib.suppress(OSError):
            probe.unlink()
    return None


def run_setup() -> int:
    problem = _skills_state_writable()
    if problem is not None:
        print(f"agy-setup refused: skills state {problem}", file=sys.stderr)
        return 1
    try:
        path, config = read_hooks_config()
        merged = _merged_hydra(config.get(HYDRA_KEY))
        if config.get(HYDRA_KEY) == merged:
            action = "already wired"
        else:
            action = "rewritten" if HYDRA_KEY in config else "wired"
            config[HYDRA_KEY] = merged
            write_hooks_config(path, config)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"agy-setup refused hooks file: {hooks_path()}: {exc}", file=sys.stderr)
        return 1
    print(f"  agy-setup: {action}: {path}")
    if merged.get("enabled") is False:
        print(f"  agy-setup: {HYDRA_KEY}.enabled is false; its hooks will not run", file=sys.stderr)
    return run_pull(HARNESS)
