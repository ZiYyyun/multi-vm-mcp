import pytest
from pydantic import ValidationError

from vm_mcp.models import ConsoleAction


def test_mouse_action_requires_coordinates():
    with pytest.raises(ValidationError):
        ConsoleAction(type="click")
    action = ConsoleAction(type="click", x=10, y=20)
    assert action.x == 10


def test_drag_requires_destination():
    with pytest.raises(ValidationError):
        ConsoleAction(type="drag", x=1, y=2)


def test_key_and_hotkey_validation():
    with pytest.raises(ValidationError):
        ConsoleAction(type="key")
    with pytest.raises(ValidationError):
        ConsoleAction(type="hotkey", keys=[])
    assert ConsoleAction(type="hotkey", keys=["ctrl", "c"]).keys == ["ctrl", "c"]


def test_type_text_validation():
    with pytest.raises(ValidationError):
        ConsoleAction(type="type_text")
    assert ConsoleAction(type="type_text", text="你好").text == "你好"


def test_amount_and_duration_bounds():
    with pytest.raises(ValidationError):
        ConsoleAction(type="scroll_up", x=1, y=1, amount=0)
    with pytest.raises(ValidationError):
        ConsoleAction(type="move", x=1, y=1, duration_ms=-1)


def test_wait_and_mouse_down_validation():
    assert ConsoleAction(type="wait", duration_ms=10).type == "wait"
    with pytest.raises(ValidationError):
        ConsoleAction(type="wait", duration_ms=0)
    with pytest.raises(ValidationError):
        ConsoleAction(type="mouse_down")
    assert ConsoleAction(type="mouse_down", x=1, y=2, button="right").button == "right"


def test_hold_and_interval_bounds():
    with pytest.raises(ValidationError):
        ConsoleAction(type="key", key="a", hold_ms=6000)
    with pytest.raises(ValidationError):
        ConsoleAction(type="type_text", text="x", interval_ms=5000)
