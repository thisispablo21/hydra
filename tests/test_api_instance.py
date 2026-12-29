"""The CLI labels every request with a machine, falling back to the hostname."""

from __future__ import annotations

import io
import urllib.request

import pytest
from hydra_cli import api


def _sent_instance(monkeypatch: pytest.MonkeyPatch) -> str | None:
    seen: dict[str, str | None] = {}

    class _Resp(io.BytesIO):
        status = 200

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def fake_urlopen(req: urllib.request.Request) -> _Resp:
        seen["instance"] = req.get_header("X-instance-id")
        return _Resp(b"{}")

    monkeypatch.setattr(api.urllib.request, "urlopen", fake_urlopen)
    api.get("/api/health")
    return seen["instance"]


def test_env_label_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HYDRA_INSTANCE_ID", "  lnode01 ")
    monkeypatch.setattr(api.socket, "gethostname", lambda: "box")
    assert _sent_instance(monkeypatch) == "lnode01"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_hostname_when_unset(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("HYDRA_INSTANCE_ID", raising=False)
    else:
        monkeypatch.setenv("HYDRA_INSTANCE_ID", value)
    monkeypatch.setattr(api.socket, "gethostname", lambda: "workstation")
    assert _sent_instance(monkeypatch) == "workstation"
