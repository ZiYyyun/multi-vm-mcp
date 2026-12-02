import pytest

from vm_mcp.console.vnc import VncConsole
from vm_mcp.errors import ErrorCode, VMError


class _DummyClient:
    def disconnect(self) -> None:
        return None


def test_connect_retries_once(monkeypatch):
    calls = {"count": 0}

    def fake_connect(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("temporary connection failure")
        return _DummyClient()

    import vncdotool.api as api_module

    monkeypatch.setattr(api_module, "connect", fake_connect)
    console = VncConsole("127.0.0.1", 5901, None)
    client = console._connect()
    assert isinstance(client, _DummyClient)
    assert calls["count"] == 2


def test_connect_failure_is_structured(monkeypatch):
    import vncdotool.api as api_module

    monkeypatch.setattr(
        api_module,
        "connect",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("no vnc")),
    )
    console = VncConsole("127.0.0.1", 5901, None)
    with pytest.raises(VMError) as exc:
        console._connect()
    assert exc.value.code is ErrorCode.CONSOLE_NOT_READY
