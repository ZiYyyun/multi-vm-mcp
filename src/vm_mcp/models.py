"""Shared data models for vm-mcp."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utc_now() -> datetime:
    return datetime.now(UTC)


class ProviderKind(str, Enum):
    VMWARE = "vmware"
    VIRTUALBOX = "virtualbox"
    ESXI = "esxi"


class PowerState(str, Enum):
    RUNNING = "running"
    STOPPED = "stopped"
    SUSPENDED = "suspended"
    PAUSED = "paused"
    UNKNOWN = "unknown"


class TaskState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class TaskKind(str, Enum):
    COMMAND = "command"
    OPERATION = "operation"


class ScreenshotCrop(BaseModel):
    """Crop rectangle in screenshot pixel coordinates."""

    model_config = ConfigDict(extra="forbid")

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class ConsoleAction(BaseModel):
    """A single mouse or keyboard action on a guest console."""

    model_config = ConfigDict(extra="forbid")

    type: Literal[
        "move",
        "click",
        "double_click",
        "right_click",
        "middle_click",
        "mouse_down",
        "mouse_up",
        "drag",
        "scroll_up",
        "scroll_down",
        "key",
        "hotkey",
        "type_text",
        "wait",
    ]
    x: int | None = None
    y: int | None = None
    to_x: int | None = None
    to_y: int | None = None
    amount: int = 3
    key: str | None = None
    keys: list[str] | None = None
    text: str | None = None
    button: Literal["left", "right", "middle"] | None = None
    hold_ms: int = 50
    interval_ms: int = 0
    duration_ms: int = 300

    @model_validator(mode="after")
    def _validate_action(self) -> ConsoleAction:
        mouse_actions = {
            "move",
            "click",
            "double_click",
            "right_click",
            "middle_click",
            "mouse_down",
            "mouse_up",
            "drag",
            "scroll_up",
            "scroll_down",
        }
        if self.type in mouse_actions and (self.x is None or self.y is None):
            raise ValueError(f"{self.type} 需要 x 和 y 坐标")
        if self.type == "drag" and (self.to_x is None or self.to_y is None):
            raise ValueError("drag 需要 to_x 和 to_y 坐标")
        if self.type == "key" and not self.key:
            raise ValueError("key 动作需要 key 参数")
        if self.type == "hotkey" and not self.keys:
            raise ValueError("hotkey 动作需要非空的 keys 参数")
        if self.type == "type_text" and self.text is None:
            raise ValueError("type_text 动作需要 text 参数")
        if self.type == "wait" and self.duration_ms <= 0:
            raise ValueError("wait 动作需要大于 0 的 duration_ms")
        if self.amount < 1:
            raise ValueError("amount 必须大于 0")
        if not 0 <= self.duration_ms <= 10000:
            raise ValueError("duration_ms 必须在 0-10000 之间")
        if not 0 <= self.hold_ms <= 5000:
            raise ValueError("hold_ms 必须在 0-5000 之间")
        if not 0 <= self.interval_ms <= 1000:
            raise ValueError("interval_ms 必须在 0-1000 之间")
        return self


@dataclass
class Frame:
    """A captured console frame."""

    data: bytes
    width: int
    height: int
    format: str = "png"
    captured_at: datetime = field(default_factory=utc_now)
    source_width: int | None = None
    source_height: int | None = None
    origin_x: int = 0
    origin_y: int = 0


@dataclass
class VMRuntimeStatus:
    name: str
    provider: str
    state: PowerState
    running: bool
    tools_state: str | None = None
    ip: str | None = None
    path: str | None = None
    uuid: str | None = None
    os_type: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "state": self.state.value,
            "running": self.running,
            "tools_state": self.tools_state,
            "ip": self.ip,
            "path": self.path,
            "uuid": self.uuid,
            "os_type": self.os_type,
        }


@dataclass
class SnapshotInfo:
    name: str
    description: str | None = None
    created_at: str | None = None
    is_current: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "is_current": self.is_current,
        }


@dataclass(frozen=True)
class Capabilities:
    console_screenshot: bool = True
    console_mouse: bool = True
    console_keyboard: bool = True
    console_absolute_mouse: bool = True
    unicode_paste: bool = True
    guest_exec: bool = True
    guest_tools: bool = True
    guest_ip: bool = True
    snapshots: bool = True
    memory_snapshots: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {
            "console_screenshot": self.console_screenshot,
            "console_mouse": self.console_mouse,
            "console_keyboard": self.console_keyboard,
            "console_absolute_mouse": self.console_absolute_mouse,
            "unicode_paste": self.unicode_paste,
            "guest_exec": self.guest_exec,
            "guest_tools": self.guest_tools,
            "guest_ip": self.guest_ip,
            "snapshots": self.snapshots,
            "memory_snapshots": self.memory_snapshots,
        }


@dataclass
class CommandSpec:
    command: str
    shell: str = "auto"
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    timeout_sec: int = 120
    os_type: str = "unknown"


@dataclass
class CommandResult:
    state: TaskState
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    truncated: bool = False
    timed_out: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "exit_code": self.exit_code,
            "truncated": self.truncated,
            "timed_out": self.timed_out,
        }


@dataclass
class GuestJobHandle:
    """Provider-specific bookkeeping needed to poll a detached guest job."""

    provider: str
    vm: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "vm": self.vm, "data": self.data}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> GuestJobHandle:
        return cls(
            provider=value["provider"],
            vm=value["vm"],
            data=value.get("data", {}),
        )


@dataclass
class TaskRecord:
    id: str
    kind: TaskKind
    vm: str
    state: TaskState
    created_at: str
    updated_at: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "vm": self.vm,
            "state": self.state.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "data": self.data,
        }
