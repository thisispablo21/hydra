"""agy SessionStart adapter and the named `hydra` key in ~/.gemini/config/hooks.json."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from hydra_cli import agy as agy_mod
from hydra_cli import usage_agy


@pytest.fixture
def session_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    memory = tmp_path / "memory"
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(usage_agy, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(agy_mod, "memory_dir_for_cwd", lambda cwd: memory)
    monkeypatch.setattr(agy_mod, "run_sync", lambda cwd: calls.append(("sync", cwd)) or 0)
    monkeypatch.setattr(agy_mod, "run_pull", lambda harness: calls.append(("pull", harness)) or 0)
    monkeypatch.setattr(
        agy_mod, "run_pull_hooks", lambda harness: calls.append(("hooks", harness)) or 0
    )
    return memory, calls


# SessionStart stdin as captured from agy 1.5.16 (paths synthetic).
def start_payload(cwd: str) -> str:
    return json.dumps(
        {
            "conversationId": "11755109-a77f-438c-a786-6f967d910201",
            "cwd": cwd,
            "hookEventName": "SessionStart",
            "modelName": "gemini-3.8-flash-low",
            "workspacePaths": [cwd],
        }
    )


def test_session_start_injects_index_as_system_message(
    session_env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    memory, calls = session_env
    memory.mkdir()
    (memory / "MEMORY.md").write_text("# Index\n")
    monkeypatch.setattr(agy_mod.sys, "stdin", io.StringIO(start_payload("/project")))
    assert agy_mod.run_session_start() == 0
    assert json.loads(capsys.readouterr().out) == {
        "injectSteps": [
            {"systemMessage": {"systemMessage": f"Hydra memory index: {memory}\n\n# Index\n"}}
        ]
    }
    assert calls == [
        ("sync", "/project"),
        ("pull", "antigravity-cli"),
        ("hooks", "antigravity-cli"),
    ]


def test_session_start_survives_failures_and_empty_stdin(
    session_env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    memory, _calls = session_env

    def boom(cwd: str) -> int:
        print("noise on stdout")
        raise RuntimeError("offline")

    monkeypatch.setattr(agy_mod, "run_sync", boom)
    monkeypatch.setattr(agy_mod.sys, "stdin", io.StringIO(""))
    assert agy_mod.run_session_start() == 0
    captured = capsys.readouterr()
    reply = json.loads(captured.out)
    assert reply["injectSteps"][0]["systemMessage"]["systemMessage"] == (
        f"Hydra memory index: {memory}"
    )
    assert "memory sync failed: offline" in captured.err


@pytest.fixture
def setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    gemini = tmp_path / "gemini"
    pulls: list[str] = []
    monkeypatch.setattr(agy_mod, "gemini_dir", lambda: gemini)
    monkeypatch.setattr(agy_mod, "run_pull", lambda harness: pulls.append(harness) or 0)
    monkeypatch.setattr(
        agy_mod, "skills_state_path", lambda harness: tmp_path / "claude" / f".s-{harness}.json"
    )
    return gemini / "config" / "hooks.json", pulls


def test_agy_setup_wires_hydra_key_idempotently_and_keeps_foreign(setup_env):
    path, pulls = setup_env
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mine": {"Stop": []}, "hydra-policy-x": {"Stop": []}}))
    assert agy_mod.run_setup() == 0
    data = json.loads(path.read_text())
    assert data["mine"] == {"Stop": []} and data["hydra-policy-x"] == {"Stop": []}
    hydra = data["hydra"]
    assert set(hydra) == {"SessionStart", "PreToolUse", "Stop"}
    assert hydra["SessionStart"][0]["command"] == "python -m hydra_cli agy-session-start"
    group = hydra["PreToolUse"][0]
    assert group["matcher"] == "run_command|write_file|edit_file"
    assert group["hooks"][0]["command"].startswith(
        "python -m hydra_cli guard --harness antigravity-cli || "
    )
    assert hydra["Stop"][0]["command"] == "python -m hydra_cli agy-stop"
    first = path.read_bytes()
    assert agy_mod.run_setup() == 0
    assert path.read_bytes() == first
    assert pulls == ["antigravity-cli", "antigravity-cli"]


def test_agy_setup_rewrites_a_stale_hydra_key(setup_env):
    path, _pulls = setup_env
    path.parent.mkdir(parents=True)
    stale = {**agy_mod._HOOKS["Stop"][0], "timeout": 99}
    path.write_text(json.dumps({"hydra": {"Stop": [stale]}}))
    assert agy_mod.run_setup() == 0
    assert json.loads(path.read_text())["hydra"] == agy_mod._HOOKS


@pytest.mark.parametrize("contents", ["[]", "not json"])
def test_agy_setup_refuses_invalid_file(setup_env, contents: str):
    path, pulls = setup_env
    path.parent.mkdir(parents=True)
    path.write_text(contents)
    assert agy_mod.run_setup() == 1
    assert path.read_text() == contents
    assert pulls == []


def test_agy_setup_refuses_symlink(setup_env, tmp_path: Path):
    path, pulls = setup_env
    real = tmp_path / "real.json"
    real.write_text("{}")
    path.parent.mkdir(parents=True)
    path.symlink_to(real)
    assert agy_mod.run_setup() == 1
    assert real.read_text() == "{}"
    assert pulls == []


def test_session_start_records_the_conversation_cwd(
    session_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setattr(agy_mod.sys, "stdin", io.StringIO(start_payload("/work")))
    assert agy_mod.run_session_start() == 0
    assert usage_agy._load_cwds() == {"11755109-a77f-438c-a786-6f967d910201": "/work"}


def test_agy_setup_keeps_foreign_handlers_inside_the_hydra_key(setup_env):
    path, _pulls = setup_env
    path.parent.mkdir(parents=True)
    mine = {"type": "command", "command": "my-logger", "timeout": 5}
    sweep = {"type": "command", "timeout": 30,
             "command": "python -m hydra_cli usage sweep --harness antigravity-cli"}
    path.write_text(json.dumps({"hydra": {
        "PostToolUse": [{"matcher": "*", "hooks": [mine]}],
        "Stop": [mine, *agy_mod._HOOKS["Stop"]],
        "PreToolUse": [{"matcher": "x", "hooks": [
            mine, *agy_mod._HOOKS["PreToolUse"][0]["hooks"]]}],
        "PostInvocation": [sweep],
    }}))
    assert agy_mod.run_setup() == 0
    hydra = json.loads(path.read_text())["hydra"]
    assert hydra["PostToolUse"] == [{"matcher": "*", "hooks": [mine]}]
    assert hydra["Stop"] == [mine, *agy_mod._HOOKS["Stop"]]
    assert hydra["PreToolUse"] == [{"matcher": "x", "hooks": [mine]}, *agy_mod._HOOKS["PreToolUse"]]
    # A user's handler that calls hydra_cli is not Hydra's to replace.
    assert hydra["PostInvocation"] == [sweep]
    assert hydra["SessionStart"] == agy_mod._HOOKS["SessionStart"]
    first = path.read_bytes()
    assert agy_mod.run_setup() == 0
    assert path.read_bytes() == first


def test_agy_setup_refuses_when_the_state_dir_rejects_new_files(
    setup_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The state file itself may be writable; its atomic save needs the directory."""
    path, pulls = setup_env
    state_dir = tmp_path / "locked"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("{}")
    monkeypatch.setattr(agy_mod, "skills_state_path", lambda harness: state_dir / "state.json")
    state_dir.chmod(0o500)
    try:
        if os.access(state_dir, os.W_OK):
            pytest.skip("running as a user that ignores directory modes")
        assert agy_mod.run_setup() == 1
    finally:
        state_dir.chmod(0o700)
    assert not path.exists() and pulls == []


def test_agy_setup_refuses_before_writing_when_skills_state_is_unwritable(
    setup_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    path, pulls = setup_env
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    monkeypatch.setattr(agy_mod, "skills_state_path", lambda harness: blocker / "state.json")
    assert agy_mod.run_setup() == 1
    assert not path.exists() and pulls == []


def test_agy_setup_keeps_group_fields_like_enabled(setup_env):
    path, _pulls = setup_env
    path.parent.mkdir(parents=True)
    custom = {"type": "command", "command": "my-invocation-log", "timeout": 5}
    path.write_text(json.dumps({"hydra": {"enabled": True, "PostInvocation": [custom]}}))
    assert agy_mod.run_setup() == 0
    hydra = json.loads(path.read_text())["hydra"]
    assert hydra["enabled"] is True and hydra["PostInvocation"] == [custom]
    assert hydra["Stop"] == agy_mod._HOOKS["Stop"]
    first = path.read_bytes()
    assert agy_mod.run_setup() == 0
    assert path.read_bytes() == first


def test_agy_setup_still_refuses_a_malformed_hydra_event(setup_env):
    path, pulls = setup_env
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"hydra": {"Stop": "not a list"}}))
    assert agy_mod.run_setup() == 1 and pulls == []
