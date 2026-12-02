from vm_mcp.console.vnc import VncConsole
from vm_mcp.models import ConsoleAction


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def mouseMove(self, x, y):
        self.calls.append(("move", x, y))

    def mouseDown(self, button):
        self.calls.append(("down", button))

    def mouseUp(self, button):
        self.calls.append(("up", button))

    def mousePress(self, button):
        self.calls.append(("press", button))

    def mouseRelease(self, button):
        self.calls.append(("release", button))

    def keyDown(self, key):
        self.calls.append(("keydown", key))

    def keyUp(self, key):
        self.calls.append(("keyup", key))

    def keyPress(self, key):
        self.calls.append(("keypress", key))


def test_mouse_down_and_up():
    client = _FakeClient()
    console = VncConsole("127.0.0.1", 5901, None)
    console.apply(
        client,
        ConsoleAction(type="mouse_down", x=5, y=6, button="right"),
    )
    console.apply(
        client,
        ConsoleAction(type="mouse_up", x=5, y=6, button="right"),
    )
    assert client.calls == [
        ("move", 5, 6),
        ("down", 3),
        ("move", 5, 6),
        ("up", 3),
    ]


def test_key_hold_and_wait():
    client = _FakeClient()
    console = VncConsole("127.0.0.1", 5901, None)
    console.apply(client, ConsoleAction(type="key", key="a", hold_ms=10))
    console.apply(client, ConsoleAction(type="wait", duration_ms=10))
    assert client.calls == [("keydown", "a"), ("keyup", "a")]
