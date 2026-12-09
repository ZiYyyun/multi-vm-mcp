"""Provider abstraction and shared subprocess helpers."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import ServerConfig, VMConfig
from ..credentials import CredentialStore
from ..errors import ErrorCode, VMError
from ..models import (
    Capabilities,
    CommandResult,
    CommandSpec,
    ConsoleAction,
    Frame,
    GuestJobHandle,
    ProviderKind,
    SnapshotInfo,
    VMRuntimeStatus,
)

_CREATE_NO_WINDOW = 0x08000000


@dataclass
class ProcessOutput:
    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False

    @property
    def stdout_text(self) -> str:
        return decode_output(self.stdout)

    @property
    def stderr_text(self) -> str:
        return decode_output(self.stderr)

    @property
    def combined_text(self) -> str:
        return "\n".join(part for part in (self.stdout_text, self.stderr_text) if part).strip()


def decode_output(data: bytes) -> str:
    if not data:
        return ""
    for encoding in ("utf-8-sig", "utf-8", "gbk", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _decode_console(data: bytes) -> str:
    if not data:
        return ""
    preferred = sys.getfilesystemencoding() or "utf-8"
    for encoding in ("utf-8-sig", "utf-8", preferred, "gbk", "cp1252"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


async def _kill_process_tree(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    if os.name == "nt":
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(process.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
            await asyncio.wait_for(killer.wait(), timeout=5)
            return
        except Exception:
            pass
    try:
        process.kill()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(process.wait(), timeout=5)
    except TimeoutError:
        pass


async def run_process(
    args: list[str],
    *,
    timeout: float = 30.0,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    input_data: bytes | None = None,
    timeout_is_error: bool = True,
) -> ProcessOutput:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd) if cwd else None,
            env={**os.environ, **env} if env else None,
            **kwargs,
        )
    except FileNotFoundError as exc:
        raise VMError(
            ErrorCode.PROVIDER_NOT_INSTALLED,
            f"找不到可执行文件: {args[0]}",
            remediation="确认已安装对应虚拟化软件，或设置 VMRUN_PATH / VBOXMANAGE_PATH。",
        ) from exc
    except OSError as exc:
        raise VMError(
            ErrorCode.PROVIDER_ERROR,
            f"启动命令失败: {exc}",
        ) from exc

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(input_data), timeout=timeout)
    except TimeoutError:
        await _kill_process_tree(process)
        stdout, stderr = b"", b""
        if timeout_is_error:
            raise VMError(
                ErrorCode.TIMEOUT,
                f"命令执行超时（{timeout:.0f} 秒）: {Path(args[0]).name}",
                remediation="检查虚拟机状态，或提高对应的 timeout 参数。",
            ) from None
        return ProcessOutput(returncode=-1, stdout=stdout, stderr=stderr, timed_out=True)

    return ProcessOutput(returncode=process.returncode or 0, stdout=stdout, stderr=stderr)


def resolve_binary(
    env_var: str,
    candidates: list[str | Path],
    *names: str,
) -> Path | None:
    raw = os.environ.get(env_var)
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return candidate

    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found)

    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file():
            return path
    return None


@dataclass
class ProviderAvailability:
    provider: str
    installed: bool
    binary: str | None = None
    version: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "installed": self.installed,
            "binary": self.binary,
            "version": self.version,
            "error": self.error,
        }


@dataclass
class DiscoveredVM:
    name: str
    provider: str
    path: str | None = None
    uuid: str | None = None
    state: str = "unknown"
    running: bool = False
    os_type: str = "unknown"
    guest_user: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "path": self.path,
            "uuid": self.uuid,
            "state": self.state,
            "running": self.running,
            "os_type": self.os_type,
        }


@dataclass
class ProviderContext:
    vm: VMConfig
    server: ServerConfig
    credentials: CredentialStore
    state_dir: Path


class BaseProvider(ABC):
    kind: ProviderKind

    def __init__(self, context: ProviderContext) -> None:
        self.context = context
        self.vm = context.vm
        self.server = context.server
        self.credentials = context.credentials
        self.state_dir = context.state_dir

    # --------------------------------------------------------------- lifecycle
    async def close(self) -> None:
        return None

    @classmethod
    @abstractmethod
    def availability(cls) -> ProviderAvailability:
        raise NotImplementedError

    @classmethod
    @abstractmethod
    async def discover(cls, search_paths: list[str] | None = None) -> list[DiscoveredVM]:
        raise NotImplementedError

    # ------------------------------------------------------------------ status
    @abstractmethod
    async def status(self) -> VMRuntimeStatus:
        raise NotImplementedError

    @abstractmethod
    async def power(
        self,
        action: str,
        *,
        start_mode: str = "gui",
        force: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def snapshot_list(self) -> list[SnapshotInfo]:
        raise NotImplementedError

    @abstractmethod
    async def snapshot_create(
        self, name: str, description: str | None, include_memory: bool
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def snapshot_restore(self, name: str, force: bool) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def snapshot_delete(self, name: str, delete_children: bool) -> dict[str, Any]:
        raise NotImplementedError

    async def tools_status(self) -> str:
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            f"{self.kind.value} Provider 不支持 Tools 状态查询",
        )

    async def guest_ip(self, wait_sec: int = 10) -> str | None:
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            f"{self.kind.value} Provider 不支持 Guest IP 查询",
        )

    # ---------------------------------------------------------------- commands
    @abstractmethod
    async def guest_exec_start(self, job_id: str, spec: CommandSpec) -> GuestJobHandle:
        raise NotImplementedError

    @abstractmethod
    async def guest_exec_poll(self, handle: GuestJobHandle) -> CommandResult:
        raise NotImplementedError

    async def guest_exec_kill(self, handle: GuestJobHandle) -> None:
        return None

    # ------------------------------------------------------------------- files
    async def guest_os(self) -> str:
        return self.vm.os

    async def guest_file_exists(self, guest_path: str) -> bool:
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            f"{self.kind.value} Provider 不支持 Guest 文件检查",
        )

    async def guest_upload(
        self,
        local_path: Path,
        guest_path: str,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            f"{self.kind.value} Provider 不支持 Guest 文件上传",
        )

    async def guest_download(
        self,
        guest_path: str,
        local_path: Path,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        raise VMError(
            ErrorCode.CAPABILITY_UNSUPPORTED,
            f"{self.kind.value} Provider 不支持 Guest 文件下载",
        )

    # ----------------------------------------------------------------- console
    @abstractmethod
    async def console_observe(self, display: int = 0) -> Frame:
        raise NotImplementedError

    @abstractmethod
    async def console_input(self, action: ConsoleAction) -> None:
        raise NotImplementedError

    async def console_input_batch(
        self, actions: list[ConsoleAction], interval_ms: int = 100
    ) -> None:
        for index, action in enumerate(actions):
            await self.console_input(action)
            if index < len(actions) - 1 and interval_ms:
                await asyncio.sleep(interval_ms / 1000)

    @abstractmethod
    async def console_paste(self, text: str, *, submit: bool = False) -> None:
        raise NotImplementedError

    async def prepare_console(self) -> dict[str, Any]:
        return {"changed": False, "message": "该 Provider 无需准备控制台"}

    # ------------------------------------------------------------ capabilities
    @abstractmethod
    def capabilities(self) -> Capabilities:
        raise NotImplementedError

    # ---------------------------------------------------------------- helpers
    def _require_running(self, status: VMRuntimeStatus) -> None:
        if not status.running:
            raise VMError(
                ErrorCode.VM_NOT_RUNNING,
                f"虚拟机 {self.vm.name} 当前未运行",
                remediation="先执行 vm_action start 启动虚拟机。",
            )

    def _clip_output(self, value: str) -> tuple[str, bool]:
        limit = self.server.command_output_limit
        encoded = value.encode("utf-8", errors="replace")
        if len(encoded) <= limit:
            return value, False
        clipped = encoded[:limit].decode("utf-8", errors="ignore")
        return clipped + "\n...[output truncated]", True

    @staticmethod
    def _clean_error(text: str) -> str:
        # vmrun / VBoxManage 可能把凭据回显在错误里，做一次兜底脱敏。
        return re.sub(r"(?i)(password|passwd|-gp|-gp\s+)(\s*[:=]?\s*)\S+", r"\1\2***", text)


def capabilities_to_dict(capabilities: Capabilities) -> dict[str, bool]:
    return capabilities.to_dict()
