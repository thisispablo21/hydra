"""agy brain transcript usage: per-step rows, stable ids, subagent batching, sweep state."""

from __future__ import annotations

import io
import json
import os
import shutil
import time
from pathlib import Path

import pytest
from hydra_cli import agy as agy_mod
from hydra_cli import usage_agy

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "agy_brain"
MAIN = "11755109-a77f-438c-a786-6f967d910201"
CHILD = "a4d6121b-fdd2-4004-a5d2-bfbb9a5a18b0"


def transcript(root: Path, conversation: str) -> Path:
    return root / conversation / ".system_generated" / "logs" / "transcript.jsonl"


class FakeApi:
    def __init__(self) -> None:
        self.batches: list[dict] = []

    def get(self, path: str) -> tuple[int, str]:
        return 200, "{}"

    def post(self, path: str, payload: dict) -> tuple[int, str]:
        assert path == "/api/usage/messages"
        self.batches.append(payload)
        return 200, "ok"


@pytest.fixture
def sweep_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "brain"
    shutil.copytree(FIXTURE, root)
    fake = FakeApi()
    monkeypatch.setattr(usage_agy, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(usage_agy.api, "get", fake.get)
    monkeypatch.setattr(usage_agy.api, "post", fake.post)
    return root, fake


def ids(fake: FakeApi) -> list[str]:
    return [m["message_id"] for batch in fake.batches for m in batch["messages"]]


def test_parser_emits_one_row_per_planner_response():
    rows, offset = usage_agy.parse_file(str(transcript(FIXTURE, MAIN)), MAIN, cwd="/p")
    assert offset == transcript(FIXTURE, MAIN).stat().st_size
    assert [row["message_id"] for row in rows] == [f"agy:{MAIN}:1", f"agy:{MAIN}:3"]
    assert rows[1] == {
        "message_id": f"agy:{MAIN}:3",
        "ts": "2026-11-24T10:54:49Z",
        "model": "gemini-3.8-flash-low",
        "harness": "antigravity-cli",
        "cwd": "/p",
        "effort": "low",
        "is_subagent": False,
        "agent_type": None,
        "service_tier": None,
        "speed": None,
        "input_tokens": 2119,
        "output_tokens": 17,
        "cache_read_tokens": 7541,
        "cache_write_5m_tokens": 0,
        "cache_write_1h_tokens": 0,
        "web_search_requests": 0,
        "web_fetch_requests": 0,
    }


def test_sweep_batches_subagents_under_the_root_and_is_idempotent(sweep_env):
    root, fake = sweep_env
    usage_agy.remember_cwd(MAIN, "/home/user/project")
    assert usage_agy.run_sweep(str(root)) == 0
    assert [batch["session_id"] for batch in fake.batches] == [MAIN]
    messages = fake.batches[0]["messages"]
    child = [m for m in messages if m["message_id"].startswith(f"agy:{CHILD}:")]
    assert len(messages) == 4 and len(child) == 2
    assert all(m["is_subagent"] and m["agent_type"] == "research" for m in child)
    assert {m["cwd"] for m in messages} == {"/home/user/project"}

    fake.batches.clear()
    assert usage_agy.run_sweep(str(root)) == 0
    assert fake.batches == []
    # Lost state replays the same ids, which the server ignores.
    assert usage_agy.run_sweep(str(root), reset=True) == 0
    assert sorted(ids(fake)) == sorted(m["message_id"] for m in messages)


def test_partial_line_waits_and_appended_steps_send_once(sweep_env):
    root, fake = sweep_env
    path = transcript(root, MAIN)
    usage_agy.run_sweep(str(root))
    fake.batches.clear()
    step = {"step_index": 5, "type": "PLANNER_RESPONSE", "created_at": "2026-11-24T10:55:00Z",
            "model": "gemini-4-neon-high", "input_tokens": 10, "output_tokens": 2}
    line = json.dumps(step)
    with path.open("a") as handle:
        handle.write(line[:20])
    usage_agy.run_sweep(str(root))
    assert fake.batches == []
    with path.open("a") as handle:
        handle.write(line[20:] + "\n")
    usage_agy.run_sweep(str(root))
    assert ids(fake) == [f"agy:{MAIN}:5"]


def test_conversation_scope_skips_other_conversations(sweep_env):
    root, fake = sweep_env
    other = "00000000-0000-4000-8000-000000000000"
    transcript(root, other).parent.mkdir(parents=True)
    shutil.copy(transcript(root, MAIN), transcript(root, other))
    assert usage_agy.run_sweep(str(root), conversation=MAIN) == 0
    assert not any(other in message_id for message_id in ids(fake))
    fake.batches.clear()
    usage_agy.run_sweep(str(root))
    assert ids(fake) == [f"agy:{other}:1", f"agy:{other}:3"]


def _other(root: Path, conversation: str, age: float) -> None:
    path = transcript(root, conversation)
    path.parent.mkdir(parents=True)
    shutil.copy(transcript(root, MAIN), path)
    when = time.time() - age
    os.utime(path, (when, when))


def test_stop_sweep_picks_up_stale_conversations_but_not_fresh_ones(sweep_env):
    root, fake = sweep_env
    stale = "00000000-0000-4000-8000-00000000000a"
    fresh = "00000000-0000-4000-8000-00000000000b"
    orphan = "00000000-0000-4000-8000-00000000000c"
    _other(root, stale, age=900)
    _other(root, fresh, age=60)
    _other(root, orphan, age=900)
    usage_agy.remember_cwd(stale, "/stale")
    assert usage_agy.run_sweep(str(root), conversation=MAIN, stale_after=600) == 0
    batches = {b["session_id"]: b["messages"] for b in fake.batches}
    assert fresh not in batches
    assert {m["cwd"] for m in batches[stale]} == {"/stale"}
    # No Stop or SessionStart ever named its cwd; send it unattributed.
    assert {m["cwd"] for m in batches[orphan]} == {None}

    # The fresh one is swept once it has gone quiet, and nothing resends.
    fake.batches.clear()
    when = time.time() - 900
    os.utime(transcript(root, fresh), (when, when))
    assert usage_agy.run_sweep(str(root), conversation=MAIN, stale_after=600) == 0
    assert [b["session_id"] for b in fake.batches] == [fresh]


def test_stale_window_honours_the_env_override(sweep_env, monkeypatch: pytest.MonkeyPatch):
    root, fake = sweep_env
    other = "00000000-0000-4000-8000-00000000000d"
    _other(root, other, age=5)
    assert usage_agy.run_sweep(str(root), conversation=MAIN) == 0
    assert other not in {b["session_id"] for b in fake.batches}
    monkeypatch.setenv("HYDRA_AGY_STALE_SECONDS", "1")
    assert usage_agy.run_sweep(str(root), conversation=MAIN) == 0
    assert other in {b["session_id"] for b in fake.batches}


def test_parallel_sessions_keep_each_others_cwd(sweep_env):
    usage_agy.remember_cwd("conv-a", "/a")
    usage_agy.remember_cwd("conv-b", "/b")
    usage_agy.remember_cwd("../escape", "/x")
    assert usage_agy._load_cwds() == {"conv-a": "/a", "conv-b": "/b"}


def test_own_conversation_goes_first_and_each_root_saves_its_progress(
    sweep_env, monkeypatch: pytest.MonkeyPatch
):
    root, fake = sweep_env
    # Sorts before MAIN, so a path-ordered sweep would post it first.
    stale = "00000000-0000-4000-8000-00000000000e"
    _other(root, stale, age=900)
    posts: list[str] = []

    def flaky(path: str, payload: dict) -> tuple[int, str]:
        posts.append(payload["session_id"])
        if payload["session_id"] == stale:
            return 503, "slow"
        return fake.post(path, payload)

    monkeypatch.setattr(usage_agy.api, "post", flaky)
    assert usage_agy.run_sweep(str(root), conversation=MAIN, stale_after=600) == 1
    assert posts == [MAIN, stale]
    # MAIN's offsets survived the later failure, so a retry sends only the backlog.
    posts.clear()
    monkeypatch.setattr(usage_agy.api, "post", fake.post)
    assert usage_agy.run_sweep(str(root), conversation=MAIN, stale_after=600) == 0
    assert [b["session_id"] for b in fake.batches] == [MAIN, stale]
    assert len(fake.batches[0]["messages"]) == 4


def test_deadline_mid_root_resends_nothing_and_reaches_later_roots(
    sweep_env, monkeypatch: pytest.MonkeyPatch
):
    root, fake = sweep_env
    first = "00000000-0000-4000-8000-0000000000f1"
    later = "00000000-0000-4000-8000-0000000000f2"
    _other(root, first, age=900)
    _other(root, later, age=900)
    usage_agy.run_sweep(str(root), conversation=MAIN, stale_after=10**9)
    fake.batches.clear()
    monkeypatch.setattr(usage_agy, "CHUNK", 1)  # each copied transcript is two chunks

    class Deadline(Exception):
        pass

    def killed_on_chunk_two(path: str, payload: dict) -> tuple[int, str]:
        if fake.batches and payload["session_id"] == first:
            raise Deadline
        return fake.post(path, payload)

    monkeypatch.setattr(usage_agy.api, "post", killed_on_chunk_two)
    with pytest.raises(Deadline):
        usage_agy.run_sweep(str(root), conversation=MAIN, stale_after=600)
    assert ids(fake) == [f"agy:{first}:1"]

    fake.batches.clear()
    monkeypatch.setattr(usage_agy.api, "post", fake.post)
    assert usage_agy.run_sweep(str(root), conversation=MAIN, stale_after=600) == 0
    assert ids(fake) == [f"agy:{first}:3", f"agy:{later}:1", f"agy:{later}:3"]


def test_stop_hook_records_cwd_sweeps_and_prints_empty_object(
    sweep_env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    root, fake = sweep_env
    monkeypatch.setattr(usage_agy, "brain_root", lambda: root)
    payload = {"conversationId": MAIN, "cwd": "/work", "hookEventName": "Stop",
               "terminationReason": "NO_TOOL_CALL"}
    monkeypatch.setattr(agy_mod.sys, "stdin", io.StringIO(json.dumps(payload)))
    assert agy_mod.run_stop() == 0
    assert capsys.readouterr().out == "{}\n"
    cwds = {m["message_id"].split(":")[1]: m["cwd"] for m in fake.batches[0]["messages"]}
    # A subagent keeps the workspace its own descriptor names.
    assert cwds == {MAIN: "/work", CHILD: "/home/user/project"}


def test_subagent_workspace_uri_is_percent_decoded(sweep_env):
    root, fake = sweep_env
    descriptor = root / MAIN / ".system_generated" / "subagents" / f"{CHILD}.json"
    data = json.loads(descriptor.read_text())
    data["workspaceUris"] = ["file:///home/user/Project%20With%20Spaces"]
    descriptor.write_text(json.dumps(data))
    usage_agy.remember_cwd(MAIN, "/home/user/Project With Spaces")
    assert usage_agy.run_sweep(str(root)) == 0
    cwds = {m["cwd"] for m in fake.batches[0]["messages"]}
    assert cwds == {"/home/user/Project With Spaces"}


def test_stop_hook_survives_a_failing_sweep(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def boom(**_kwargs):
        raise RuntimeError("server down")

    monkeypatch.setattr(usage_agy, "run_sweep", boom)
    monkeypatch.setattr(usage_agy, "remember_cwd", lambda *_args: None)
    monkeypatch.setattr(agy_mod.sys, "stdin", io.StringIO('{"conversationId": "c"}'))
    assert agy_mod.run_stop() == 0
    captured = capsys.readouterr()
    assert captured.out == "{}\n"
    assert "server down" in captured.err
