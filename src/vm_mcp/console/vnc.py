"""VMware VNC console transport built on vncdotool."""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path

from PIL import Image as PILImage

from ..errors import ErrorCode, VMError
from ..models import ConsoleAction, Frame

logging.getLogger("vncdotool").setLevel(logging.WARNING)
logging.getLogger("twisted").setLevel(logging.WARNING)

_KEY_ALIASES = {
    "escape": "esc",
    "backspace": "bsp",
    "back": "bsp",
    "return": "enter",
    "pageup": "pgup",
    "pagedown": "pgdn",
    "insert": "ins",
    "win": "super",
    "windows": "super",
    "command": "meta",
    "cmd": "meta",
    "option": "alt",
}


def normalize_key(key: str) -> str:
    value = key.strip()
    if len(value) == 1:
        return value
    lowered = value.lower()
    return _KEY_ALIASES.get(lowered, lowered)


class VncConsole:
    def __init__(self, host: str, port: int, password: str | None, timeout: float = 15.0) -> None:
        self.host = host
        self.port = port
        self.password = password
        self.timeout = timeout
        # 每个 VM 一个 VncConsole 实例，锁按实例隔离，避免不同 VM 互相阻塞。
        self._lock = threading.Lock()

    def _connect(self):
        from vncdotool import api

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                return api.connect(
                    f"{self.host}::{self.port}",
                    password=self.password,
                    timeout=self.timeout,
                )
            except Exception as exc:
                last_error = exc
                if attempt == 0:
                    time.sleep(0.2)
                    continue
        raise VMError(
            ErrorCode.CONSOLE_NOT_READY,
            f"无法连接 VNC 控制台 {self.host}:{self.port}: {last_error}",
            remediation=(
                "确认虚拟机已开启 VNC 控制台且端口可达；"
                "运行 vm-mcp console prepare <vm> 并检查 VNC 密码。"
            ),
        ) from last_error

    def _run(self, callback):
        with self._lock:
            client = self._connect()
            try:
                return callback(client)
            except VMError:
                raise
            except Exception as exc:
                raise VMError(
                    ErrorCode.CONSOLE_NOT_READY,
                    f"VNC 操作失败: {exc}",
                ) from exc
            finally:
                try:
                    client.disconnect()
                except Exception:
                    pass

    def _capture(self, client) -> Frame:
        with tempfile.TemporaryDirectory(prefix="vm-mcp-vnc-") as temp_dir:
            path = Path(temp_dir) / "screen.png"
            client.captureScreen(str(path))
            data = path.read_bytes()
        with PILImage.open(BytesIO(data)) as image:
            width, height = image.size
        return Frame(data=data, width=width, height=height, format="png")

    def observe(self) -> Frame:
        return self._run(self._capture)

    # ------------------------------------------------------------------ input
    @staticmethod
    def _mouse_button(action: ConsoleAction) -> int:
        return {"left": 1, "right": 3, "middle": 2}.get(action.button or "left", 1)

    def apply(self, client, action: ConsoleAction) -> None:
        if action.type == "move":
            client.mouseMove(action.x, action.y)
        elif action.type in {"click", "right_click", "middle_click"}:
            client.mouseMove(action.x, action.y)
            button = {"click": 1, "right_click": 3, "middle_click": 2}[action.type]
            client.mousePress(button)
            client.mouseRelease(button)
        elif action.type in {"mouse_down", "mouse_up"}:
            client.mouseMove(action.x, action.y)
            button = self._mouse_button(action)
            if action.type == "mouse_down":
                client.mouseDown(button)
            else:
                client.mouseUp(button)
        elif action.type == "double_click":
            client.mouseMove(action.x, action.y)
            for _ in range(2):
                client.mousePress(1)
                client.mouseRelease(1)
                time.sleep(0.08)
        elif action.type == "drag":
            client.mouseMove(action.x, action.y)
            client.mousePress(1)
            steps = 12
            dx = (action.to_x - action.x) / steps  # type: ignore[operator]
            dy = (action.to_y - action.y) / steps  # type: ignore[operator]
            for index in range(1, steps + 1):
                client.mouseMove(int(action.x + dx * index), int(action.y + dy * index))
                time.sleep(action.duration_ms / 1000 / steps)
            client.mouseRelease(1)
        elif action.type in {"scroll_up", "scroll_down"}:
            client.mouseMove(action.x, action.y)
            button = 4 if action.type == "scroll_up" else 5
            for _ in range(action.amount):
                client.mousePress(button)
                client.mouseRelease(button)
        elif action.type == "key":
            key = normalize_key(action.key or "")
            if action.hold_ms > 0:
                client.keyDown(key)
                time.sleep(action.hold_ms / 1000)
                client.keyUp(key)
            else:
                client.keyPress(key)
        elif action.type == "hotkey":
            keys = [normalize_key(key) for key in (action.keys or [])]
            keys = [key.lower() if len(key) == 1 and key.isalpha() else key for key in keys]
            client.keyPress("-".join(keys))
        elif action.type == "type_text":
            self._type_ascii(client, action.text or "", action.interval_ms)
        elif action.type == "wait":
            time.sleep(action.duration_ms / 1000)
        else:  # pragma: no cover - ConsoleAction 已做校验
            raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的动作: {action.type}")

    def input(self, action: ConsoleAction) -> None:
        def callback(client):
            self.apply(client, action)

        self._run(callback)

    def input_batch(self, actions: list[ConsoleAction], interval_ms: int = 100) -> None:
        def callback(client):
            for index, action in enumerate(actions):
                self.apply(client, action)
                if index < len(actions) - 1 and interval_ms:
                    time.sleep(interval_ms / 1000)

        self._run(callback)

    def paste(self, text: str, submit: bool = False) -> None:
        def callback(client):
            if _is_ascii_text(text):
                self._type_ascii(client, text)
            else:
                try:
                    client.paste(text)
                    client.keyPress("ctrl-v")
                except Exception as exc:
                    raise VMError(
                        ErrorCode.UNICODE_INPUT_UNSUPPORTED,
                        f"VNC 剪贴板不支持 Unicode 文本: {exc}",
                        remediation="使用 guest_command 配合 Guest 内工具粘贴，或安装 Guest Tools 后重试。",
                    ) from exc
            if submit:
                client.keyPress("enter")

        self._run(callback)

    @staticmethod
    def _type_ascii(client, text: str, interval_ms: int = 0) -> None:
        for char in text:
            if char == "\n":
                client.keyPress("enter")
            elif char == "\t":
                client.keyPress("tab")
            elif char == "\r":
                continue
            elif char.isascii():
                client.keyPress(char)
            else:
                raise VMError(
                    ErrorCode.UNICODE_INPUT_UNSUPPORTED,
                    "VNC 键盘注入只支持 ASCII 字符",
                    remediation="使用 console_paste 的剪贴板模式，或安装 Guest Tools。",
                )
            if interval_ms > 0:
                time.sleep(interval_ms / 1000)


def _is_ascii_text(text: str) -> bool:
    return all(char.isascii() for char in text)
