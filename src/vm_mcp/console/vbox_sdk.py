"""VirtualBox SDK (COM) mouse injection.

VBoxManage does not expose mouse input.  On Windows the VirtualBox COM API
does, so this module is intentionally small and Windows-only.  Keyboard input
still goes through VBoxManage, which is more robust and version-independent.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from ..errors import ErrorCode, VMError
from ..models import ConsoleAction

_LEFT_BUTTON = 0x01
_RIGHT_BUTTON = 0x02
_MIDDLE_BUTTON = 0x04


def _dispatch(prog_id: str):
    try:
        import win32com.client  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - Windows only
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            "VirtualBox 鼠标注入需要 pywin32，当前环境未安装",
            remediation="安装 pywin32 后重试：pip install pywin32",
        ) from exc
    try:
        return win32com.client.Dispatch(prog_id)
    except Exception as exc:
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            f"无法连接 VirtualBox COM 接口: {exc}",
            remediation="确认 VirtualBox 正在运行，且当前用户有权限访问 VirtualBox COM 服务。",
        ) from exc


@contextmanager
def _console_session(machine_id: str) -> Iterator[Any]:
    try:
        import pythoncom  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover
        raise VMError(ErrorCode.CAPABILITY_UNSUPPORTED, "缺少 pythoncom") from exc

    pythoncom.CoInitialize()
    session = None
    try:
        vbox = _dispatch("VirtualBox.VirtualBox")
        machine = vbox.FindMachine(machine_id)
        session = _dispatch("VirtualBox.Session")
        machine.LockMachine(session, 1)  # LockType_Shared
        yield session.Console
    except VMError:
        raise
    except Exception as exc:
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            f"VirtualBox 控制台不可用: {exc}",
            remediation="确认虚拟机正在运行，且没有以独占方式被其他会话锁定。",
        ) from exc
    finally:
        if session is not None:
            try:
                session.UnlockMachine()
            except Exception:
                pass
        pythoncom.CoUninitialize()


def _apply_mouse(console: Any, action: ConsoleAction) -> None:
    mouse = console.Mouse
    if action.type == "move":
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
    elif action.type in {"click", "right_click", "middle_click"}:
        button = {
            "click": _LEFT_BUTTON,
            "right_click": _RIGHT_BUTTON,
            "middle_click": _MIDDLE_BUTTON,
        }[action.type]
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, button)
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
    elif action.type in {"mouse_down", "mouse_up"}:
        button = {
            "left": _LEFT_BUTTON,
            "right": _RIGHT_BUTTON,
            "middle": _MIDDLE_BUTTON,
        }.get(action.button or "left", _LEFT_BUTTON)
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
        mouse.PutMouseEventAbsolute(
            action.x, action.y, 0, 0, button if action.type == "mouse_down" else 0
        )
    elif action.type == "double_click":
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
        for _ in range(2):
            mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, _LEFT_BUTTON)
            mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
            time.sleep(0.08)
    elif action.type == "drag":
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, _LEFT_BUTTON)
        steps = 12
        start_x, start_y = action.x, action.y
        end_x, end_y = action.to_x, action.to_y
        for index in range(1, steps + 1):
            x = int(start_x + (end_x - start_x) * index / steps)
            y = int(start_y + (end_y - start_y) * index / steps)
            mouse.PutMouseEventAbsolute(x, y, 0, 0, _LEFT_BUTTON)
            time.sleep(action.duration_ms / 1000 / steps)
        mouse.PutMouseEventAbsolute(end_x, end_y, 0, 0, 0)
    elif action.type in {"scroll_up", "scroll_down"}:
        mouse.PutMouseEventAbsolute(action.x, action.y, 0, 0, 0)
        delta = action.amount if action.type == "scroll_up" else -action.amount
        mouse.PutMouseEvent(0, 0, delta, 0, 0)
    else:  # pragma: no cover - ConsoleAction 已校验
        raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的动作: {action.type}")


def _apply_actions(machine_id: str, actions: list[ConsoleAction], interval_ms: int) -> None:
    with _console_session(machine_id) as console:
        for index, action in enumerate(actions):
            _apply_mouse(console, action)
            if index < len(actions) - 1 and interval_ms:
                time.sleep(interval_ms / 1000)


async def apply_mouse_actions(
    machine_id: str, actions: list[ConsoleAction], interval_ms: int = 100
) -> None:
    await asyncio.to_thread(_apply_actions, machine_id, actions, interval_ms)
