"""Oracle VirtualBox provider based on VBoxManage and the VirtualBox COM API."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image as PILImage

from ..console import vbox_sdk
from ..console.vbox_keys import key_combo_scancodes, key_press_parts, key_scancodes
from ..errors import ErrorCode, VMError
from ..models import (
    Capabilities,
    CommandResult,
    CommandSpec,
    ConsoleAction,
    Frame,
    GuestJobHandle,
    PowerState,
    ProviderKind,
    SnapshotInfo,
    TaskState,
    VMRuntimeStatus,
)
from .base import (
    BaseProvider,
    DiscoveredVM,
    ProcessOutput,
    ProviderAvailability,
    ProviderContext,
    decode_output,
    resolve_binary,
    run_process,
)
from .guest_scripts import build_wrapper, join_guest

_VBOXMANAGE_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    / "Oracle"
    / "VirtualBox"
    / "VBoxManage.exe",
    Path("/usr/bin/VBoxManage"),
    Path("/usr/local/bin/VBoxManage"),
    Path("/Applications/VirtualBox.app/Contents/MacOS/VBoxManage"),
]

_GUEST_DIR_PARENT_WINDOWS = r"C:\Users\Public\vm-mcp"
_GUEST_DIR_PARENT_LINUX = "/tmp/vm-mcp"

_STATE_MAP = {
    "poweroff": PowerState.STOPPED,
    "saved": PowerState.SUSPENDED,
    "running": PowerState.RUNNING,
    "paused": PowerState.PAUSED,
    "starting": PowerState.RUNNING,
    "stopping": PowerState.STOPPED,
    "saving": PowerState.RUNNING,
    "restoring": PowerState.RUNNING,
    "teleported": PowerState.RUNNING,
    "aborted": PowerState.STOPPED,
    "gurumeditation": PowerState.UNKNOWN,
    "liveSnapshotting": PowerState.RUNNING,
}

_MOUSE_ACTIONS = {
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


def _binary_path() -> Path | None:
    return resolve_binary(
        "VBOXMANAGE_PATH", _VBOXMANAGE_CANDIDATES, "VBoxManage", "VBoxManage.exe"
    )


def _parse_machinereadable(text: str) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]
        info[key.strip()] = value
    return info


def _state_from_info(info: dict[str, str]) -> PowerState:
    return _STATE_MAP.get(info.get("VMState", "").lower(), PowerState.UNKNOWN)


def _os_from_ostype(ostype: str) -> str:
    value = ostype.lower()
    if "windows" in value:
        return "windows"
    if any(token in value for token in ("linux", "ubuntu", "debian", "fedora", "centos", "oracle", "redhat")):
        return "linux"
    return "unknown"


async def _run_binary(
    binary: Path, args: list[str], *, timeout: float = 30, allow_failure: bool = False
) -> ProcessOutput:
    result = await run_process([str(binary), *args], timeout=timeout)
    text = result.stderr_text or result.stdout_text
    if result.returncode != 0 and not allow_failure:
        raise VMError(
            ErrorCode.PROVIDER_ERROR,
            text.strip() or f"VBoxManage 退出码 {result.returncode}",
            details={"command": args[0] if args else "", "returncode": result.returncode},
        )
    return result


class VirtualBoxProvider(BaseProvider):
    kind = ProviderKind.VIRTUALBOX

    def __init__(self, context: ProviderContext) -> None:
        super().__init__(context)
        self._binary = _binary_path()
        self._os_cache: str | None = None
        self._info_cache: tuple[float, dict[str, str]] | None = None

    # -------------------------------------------------------------- lifecycle
    @classmethod
    def availability(cls) -> ProviderAvailability:
        binary = _binary_path()
        if binary is None:
            return ProviderAvailability(
                provider=cls.kind.value,
                installed=False,
                error="未找到 VBoxManage；请安装 Oracle VirtualBox 或设置 VBOXMANAGE_PATH",
            )
        try:
            result = subprocess.run(
                [str(binary), "--version"],
                capture_output=True,
                timeout=15,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            version = decode_output(result.stdout + result.stderr).strip().splitlines()[0]
            return ProviderAvailability(
                provider=cls.kind.value,
                installed=True,
                binary=str(binary),
                version=version,
            )
        except Exception as exc:  # pragma: no cover - 依赖本机安装
            return ProviderAvailability(
                provider=cls.kind.value,
                installed=True,
                binary=str(binary),
                error=str(exc),
            )

    @classmethod
    async def discover(cls, search_paths: list[str] | None = None) -> list[DiscoveredVM]:
        binary = _binary_path()
        if binary is None:
            raise VMError(
                ErrorCode.PROVIDER_NOT_INSTALLED,
                "未找到 VBoxManage",
                remediation="安装 Oracle VirtualBox，或设置 VBOXMANAGE_PATH。",
            )
        listing = await _run_binary(binary, ["list", "vms"], timeout=20)
        entries: list[tuple[str, str]] = []
        for line in listing.stdout_text.splitlines():
            match = re.match(r'^"(.*)"\s+\{([0-9a-fA-F-]+)\}$', line.strip())
            if match:
                entries.append((match.group(1), match.group(2)))

        semaphore = asyncio.Semaphore(4)

        async def describe(name: str, uuid: str) -> DiscoveredVM:
            async with semaphore:
                try:
                    result = await _run_binary(
                        binary, ["showvminfo", uuid, "--machinereadable"], timeout=15
                    )
                    info = _parse_machinereadable(result.stdout_text)
                except VMError:
                    info = {}
            state = _state_from_info(info) if info else PowerState.UNKNOWN
            return DiscoveredVM(
                name=info.get("name") or name,
                provider=cls.kind.value,
                uuid=uuid,
                path=info.get("CfgFile"),
                state=state.value,
                running=state is PowerState.RUNNING,
                os_type=_os_from_ostype(info.get("ostype", "")),
            )

        discovered = await asyncio.gather(*(describe(name, uuid) for name, uuid in entries))
        return sorted(discovered, key=lambda item: item.name.lower())

    async def close(self) -> None:
        self._info_cache = None

    # ------------------------------------------------------------------ status
    async def status(self) -> VMRuntimeStatus:
        info = await self._showvminfo()
        state = _state_from_info(info)
        tools_state = None
        ip = None
        if state is PowerState.RUNNING:
            try:
                tools_state = await self.tools_status()
            except VMError:
                tools_state = None
            try:
                ip = await self.guest_ip(wait_sec=0)
            except VMError:
                ip = None
        return VMRuntimeStatus(
            name=self.vm.name,
            provider=self.kind.value,
            state=state,
            running=state is PowerState.RUNNING,
            tools_state=tools_state,
            ip=ip,
            path=info.get("CfgFile"),
            uuid=self.vm.uuid,
            os_type=self._os_cache or _os_from_ostype(info.get("ostype", "")),
        )

    async def power(
        self,
        action: str,
        *,
        start_mode: str = "gui",
        force: bool = False,
    ) -> dict[str, Any]:
        vm_id = self._vm_id()
        if action == "start":
            mode = "headless" if start_mode.lower() in {"headless", "nogui"} else "gui"
            await self._run(["startvm", vm_id, f"--type={mode}"], timeout=60)
        elif action == "shutdown":
            command = "poweroff" if force else "acpipowerbutton"
            await self._run(["controlvm", vm_id, command], timeout=60)
        elif action == "power_off":
            await self._run(["controlvm", vm_id, "poweroff"], timeout=60)
        elif action == "reboot":
            await self._run(["controlvm", vm_id, "reset"], timeout=60)
        elif action in {"suspend", "save_state"}:
            await self._run(["controlvm", vm_id, "savestate"], timeout=120)
        elif action == "pause":
            await self._run(["controlvm", vm_id, "pause"], timeout=30)
        elif action == "resume":
            await self._run(["controlvm", vm_id, "resume"], timeout=30)
        else:
            raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的电源动作: {action}")
        self._info_cache = None
        return {"action": action, "vm": self.vm.name, "message": "VBoxManage 命令已完成"}

    # ---------------------------------------------------------------- snapshot
    async def snapshot_list(self) -> list[SnapshotInfo]:
        output = await self._run(
            ["snapshot", self._vm_id(), "list", "--machinereadable"], timeout=30
        )
        raw: list[dict[str, str]] = []
        current: dict[str, str] = {}
        current_name: str | None = None

        for line in output.stdout_text.splitlines():
            line = line.strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"')
            if key == "SnapshotName":
                if current.get("SnapshotName"):
                    raw.append(current)
                current = {"SnapshotName": value}
            elif key == "CurrentSnapshotName":
                current_name = value
            elif key in {"SnapshotDescription", "SnapshotTimeStamp", "SnapshotUUID"}:
                current[key] = value
        if current.get("SnapshotName"):
            raw.append(current)

        return [
            SnapshotInfo(
                name=item["SnapshotName"],
                description=item.get("SnapshotDescription") or None,
                created_at=_format_vbox_timestamp(item.get("SnapshotTimeStamp")),
                is_current=item["SnapshotName"] == current_name,
            )
            for item in raw
        ]

    async def snapshot_create(
        self, name: str, description: str | None, include_memory: bool
    ) -> dict[str, Any]:
        self._validate_snapshot_name(name)
        args = ["snapshot", self._vm_id(), "take", name]
        if description:
            args.append(f"--description={description}")
        await self._run(args, timeout=180)
        message = "快照已创建"
        if include_memory:
            message += "；VirtualBox 对运行中的虚拟机默认包含内存状态"
        return {"name": name, "message": message}

    async def snapshot_restore(self, name: str, force: bool) -> dict[str, Any]:
        self._validate_snapshot_name(name)
        info = await self._showvminfo()
        state = _state_from_info(info)
        if state is not PowerState.STOPPED:
            if not force:
                raise VMError(
                    ErrorCode.VM_MUST_BE_OFF,
                    f"VirtualBox 快照恢复要求虚拟机关机（当前状态: {state.value}）",
                    remediation="先关机，或使用 force=true 自动关机后恢复。",
                )
            await self._force_power_off(state)
        await self._run(["snapshot", self._vm_id(), "restore", name], timeout=180)
        self._info_cache = None
        return {"name": name, "message": "已恢复到指定快照"}

    async def snapshot_delete(self, name: str, delete_children: bool) -> dict[str, Any]:
        self._validate_snapshot_name(name)
        await self._run(["snapshot", self._vm_id(), "delete", name], timeout=180)
        self._info_cache = None
        return {"name": name, "message": "快照已删除"}

    async def _force_power_off(self, state: PowerState) -> None:
        vm_id = self._vm_id()
        if state is PowerState.SUSPENDED:
            await self._run(["discardstate", vm_id], timeout=60)
        else:
            await self._run(["controlvm", vm_id, "poweroff"], timeout=60)
        await self._wait_for_state(PowerState.STOPPED, timeout=60)

    async def _wait_for_state(self, expected: PowerState, timeout: int) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            info = await self._showvminfo(refresh=True)
            if _state_from_info(info) is expected:
                return
            await asyncio.sleep(1)
        raise VMError(ErrorCode.TIMEOUT, f"等待虚拟机进入 {expected.value} 状态超时")

    # ------------------------------------------------------------------- guest
    async def tools_status(self) -> str:
        value = await self._guestproperty("/VirtualBox/GuestAdd/Version")
        return "guestToolsRunning" if value else "guestToolsNotRunning"

    async def guest_ip(self, wait_sec: int = 10) -> str | None:
        deadline = time.monotonic() + wait_sec
        while True:
            for index in range(4):
                value = await self._guestproperty(
                    f"/VirtualBox/GuestInfo/Net/{index}/V4/IP"
                )
                if value and re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", value):
                    return value
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(1)

    async def _guestproperty(self, name: str) -> str | None:
        result = await self._run(
            ["guestproperty", "get", self._vm_id(), name],
            timeout=15,
            allow_failure=True,
        )
        for line in result.stdout_text.splitlines():
            line = line.strip()
            if line.startswith("Value:"):
                value = line.split(":", 1)[1].strip()
                return value or None
        return None

    async def guest_exec_start(self, job_id: str, spec: CommandSpec) -> GuestJobHandle:
        if not self.vm.guest_user:
            raise VMError(
                ErrorCode.AUTH_FAILED,
                f"虚拟机 {self.vm.name} 未配置 guest_user",
            )
        state = await self._power_state()
        if state is not PowerState.RUNNING:
            raise VMError(
                ErrorCode.VM_NOT_RUNNING,
                f"虚拟机 {self.vm.name} 当前未运行",
                remediation="先执行 vm_action start 启动虚拟机。",
            )
        os_type = await self._detect_os()
        if os_type == "windows" and spec.shell not in {"auto", "cmd", "powershell"}:
            raise VMError(
                ErrorCode.INVALID_ARGUMENT,
                f"Windows Guest 不支持 shell={spec.shell}，请使用 cmd 或 powershell",
            )
        if os_type == "linux" and spec.shell in {"cmd", "powershell"}:
            raise VMError(
                ErrorCode.INVALID_ARGUMENT,
                f"Linux Guest 不支持 shell={spec.shell}，请使用 bash 或 sh",
            )

        parent = _GUEST_DIR_PARENT_WINDOWS if os_type == "windows" else _GUEST_DIR_PARENT_LINUX
        guest_dir = join_guest(parent, job_id, os_type)
        host_dir = self.state_dir / "jobs" / job_id
        host_dir.mkdir(parents=True, exist_ok=True)

        out_path = join_guest(guest_dir, "stdout.txt", os_type)
        err_path = join_guest(guest_dir, "stderr.txt", os_type)
        exit_path = join_guest(guest_dir, "exit.txt", os_type)
        script_name, script_bytes = build_wrapper(spec, os_type, out_path, err_path, exit_path)
        script_path = join_guest(guest_dir, script_name, os_type)
        host_script = host_dir / script_name
        host_script.write_bytes(script_bytes)

        await self._guestcontrol("mkdir", ["--parents", parent], timeout=30)
        await self._guestcontrol("mkdir", ["--parents", guest_dir], timeout=30)
        await self._guestcontrol("copyto", [str(host_script), script_path], timeout=60)

        if os_type == "windows":
            if spec.shell in {"auto", "powershell"}:
                program = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
                program_args = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path]
            else:
                program = r"C:\Windows\System32\cmd.exe"
                program_args = ["/d", "/c", script_path]
        else:
            program = "/bin/bash" if spec.shell == "bash" else "/bin/sh"
            program_args = [script_path]

        result = await self._guestcontrol(
            "start", [f"--exe={program}", "--", *program_args], timeout=60
        )
        pid_match = re.search(r"\bPID\s*[:=]?\s*(\d+)", result.stdout_text or result.stderr_text)
        deadline = time.time() + spec.timeout_sec
        return GuestJobHandle(
            provider=self.kind.value,
            vm=self.vm.name,
            data={
                "guest_dir": guest_dir,
                "host_dir": str(host_dir),
                "stdout_path": out_path,
                "stderr_path": err_path,
                "exit_path": exit_path,
                "deadline": deadline,
                "os_type": os_type,
                "shell": spec.shell,
                "pid": int(pid_match.group(1)) if pid_match else None,
            },
        )

    async def guest_exec_poll(self, handle: GuestJobHandle) -> CommandResult:
        data = handle.data
        deadline = float(data["deadline"])
        stat = await self._guestcontrol(
            "stat", [data["exit_path"]], timeout=20, allow_failure=True
        )
        finished = stat.returncode == 0

        if not finished and time.time() >= deadline:
            await self.guest_exec_kill(handle)
            stdout, stderr = await self._copy_outputs(handle)
            stdout, truncated = self._clip_output(stdout)
            stderr, _ = self._clip_output(stderr)
            return CommandResult(
                state=TaskState.TIMED_OUT,
                stdout=stdout,
                stderr=stderr,
                truncated=truncated,
                timed_out=True,
            )
        if not finished:
            stdout, stderr = await self._copy_outputs(handle)
            stdout, truncated = self._clip_output(stdout)
            stderr, _ = self._clip_output(stderr)
            return CommandResult(
                state=TaskState.RUNNING,
                stdout=stdout,
                stderr=stderr,
                truncated=truncated,
            )

        exit_code = await self._read_exit(handle)
        stdout, stderr = await self._copy_outputs(handle)
        stdout, truncated = self._clip_output(stdout)
        stderr, stderr_truncated = self._clip_output(stderr)
        await self._cleanup_guest_job(handle)
        return CommandResult(
            state=TaskState.SUCCEEDED if exit_code == 0 else TaskState.FAILED,
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            truncated=truncated or stderr_truncated,
        )

    async def guest_exec_kill(self, handle: GuestJobHandle) -> None:
        data = handle.data
        os_type = data.get("os_type", "unknown")
        job_marker = Path(data["guest_dir"]).name
        pid = data.get("pid")
        if pid:
            if os_type == "windows":
                await self._guestcontrol(
                    "run",
                    [
                        r"--exe=C:\Windows\System32\cmd.exe",
                        "--wait-stdout",
                        "--wait-stderr",
                        "--timeout=15000",
                        "--",
                        "/d",
                        "/c",
                        "taskkill",
                        "/F",
                        "/PID",
                        str(pid),
                    ],
                    timeout=30,
                    allow_failure=True,
                )
            else:
                await self._guestcontrol(
                    "run",
                    [
                        "--exe=/bin/sh",
                        "--wait-stdout",
                        "--wait-stderr",
                        "--timeout=15000",
                        "--",
                        "-c",
                        f"kill -9 {pid} 2>/dev/null || true",
                    ],
                    timeout=30,
                    allow_failure=True,
                )
        if os_type == "windows":
            command = (
                "Get-CimInstance Win32_Process | "
                f"Where-Object {{ $_.CommandLine -like '*{job_marker}*' }} | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
            )
            await self._guestcontrol(
                "run",
                [
                    r"--exe=C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                    "--wait-stdout",
                    "--wait-stderr",
                    "--timeout=20000",
                    "--",
                    "-NoProfile",
                    "-Command",
                    command,
                ],
                timeout=35,
                allow_failure=True,
            )
        else:
            await self._guestcontrol(
                "run",
                [
                    "--exe=/bin/sh",
                    "--wait-stdout",
                    "--wait-stderr",
                    "--timeout=15000",
                    "--",
                    "-c",
                    f"pkill -f {job_marker} 2>/dev/null || true",
                ],
                timeout=30,
                allow_failure=True,
            )

    async def _read_exit(self, handle: GuestJobHandle) -> int:
        text = await self._copy_from_guest(handle, handle.data["exit_path"], "exit.txt")
        match = re.search(r"-?\d+", text)
        return int(match.group(0)) if match else 1

    async def _copy_outputs(self, handle: GuestJobHandle) -> tuple[str, str]:
        stdout_text = await self._copy_from_guest(
            handle, handle.data["stdout_path"], "stdout.txt"
        )
        stderr_text = await self._copy_from_guest(
            handle, handle.data["stderr_path"], "stderr.txt"
        )
        return stdout_text, stderr_text

    async def _copy_from_guest(
        self, handle: GuestJobHandle, guest_path: str, filename: str
    ) -> str:
        host_path = Path(handle.data["host_dir"]) / filename
        host_path.parent.mkdir(parents=True, exist_ok=True)
        result = await self._guestcontrol(
            "copyfrom",
            [guest_path, str(host_path)],
            timeout=60,
            allow_failure=True,
        )
        if result.returncode != 0 or not host_path.exists():
            return ""
        return decode_output(host_path.read_bytes())

    async def _cleanup_guest_job(self, handle: GuestJobHandle) -> None:
        files = [
            handle.data.get("stdout_path"),
            handle.data.get("stderr_path"),
            handle.data.get("exit_path"),
        ]
        files = [value for value in files if value]
        if files:
            await self._guestcontrol(
                "rm", ["--force", *files], timeout=30, allow_failure=True
            )
        await self._guestcontrol(
            "rmdir",
            ["--recursive", handle.data["guest_dir"]],
            timeout=30,
            allow_failure=True,
        )

    # ------------------------------------------------------------------- files
    async def guest_os(self) -> str:
        return await self._detect_os()

    async def guest_file_exists(self, guest_path: str) -> bool:
        result = await self._guestcontrol(
            "stat", [guest_path], timeout=20, allow_failure=True
        )
        return result.returncode == 0

    async def guest_upload(
        self,
        local_path: Path,
        guest_path: str,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        if not overwrite and await self.guest_file_exists(guest_path):
            raise VMError(
                ErrorCode.FILE_ALREADY_EXISTS,
                f"Guest 文件已存在: {guest_path}",
                remediation="传入 overwrite=true 覆盖，或换一个目标路径。",
            )
        await self._guestcontrol(
            "copyto", [str(local_path), guest_path], timeout=timeout_sec
        )
        return {"bytes": local_path.stat().st_size}

    async def guest_download(
        self,
        guest_path: str,
        local_path: Path,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        if not await self.guest_file_exists(guest_path):
            raise VMError(
                ErrorCode.FILE_NOT_FOUND,
                f"Guest 文件不存在: {guest_path}",
            )
        if local_path.exists() and not overwrite:
            raise VMError(
                ErrorCode.FILE_ALREADY_EXISTS,
                f"本地文件已存在: {local_path}",
                remediation="传入 overwrite=true 覆盖。",
            )
        local_path.parent.mkdir(parents=True, exist_ok=True)
        await self._guestcontrol(
            "copyfrom", [guest_path, str(local_path)], timeout=timeout_sec
        )
        return {"bytes": local_path.stat().st_size if local_path.exists() else 0}

    # ----------------------------------------------------------------- console
    async def console_observe(self, display: int = 0) -> Frame:
        if await self._power_state() is not PowerState.RUNNING:
            raise VMError(
                ErrorCode.VM_NOT_RUNNING,
                f"虚拟机 {self.vm.name} 当前未运行",
                remediation="先执行 vm_action start 启动虚拟机。",
            )
        with tempfile.TemporaryDirectory(prefix="vm-mcp-vbox-") as temp_dir:
            path = Path(temp_dir) / "screen.png"
            await self._run(
                ["controlvm", self._vm_id(), "screenshotpng", str(path), str(display)],
                timeout=60,
            )
            if not path.exists():
                raise VMError(
                    ErrorCode.CONSOLE_NOT_READY,
                    "VirtualBox 未生成截图文件",
                    remediation="确认虚拟机正在运行，且显示输出正常。",
                )
            data = path.read_bytes()
        with PILImage.open(BytesIO(data)) as image:
            width, height = image.size
        return Frame(data=data, width=width, height=height, format="png")

    async def console_input(self, action: ConsoleAction) -> None:
        state = await self._power_state()
        if state is not PowerState.RUNNING:
            raise VMError(
                ErrorCode.VM_NOT_RUNNING,
                f"虚拟机 {self.vm.name} 当前未运行",
                remediation="先执行 vm_action start 启动虚拟机。",
            )
        if action.type in _MOUSE_ACTIONS:
            await vbox_sdk.apply_mouse_actions(self._vm_id(), [action])
        elif action.type == "key":
            if action.hold_ms > 0:
                makes, breaks = key_press_parts(action.key or "")
                await self._send_scancodes(makes)
                await asyncio.sleep(action.hold_ms / 1000)
                await self._send_scancodes(breaks)
            else:
                await self._send_key(action.key or "")
        elif action.type == "hotkey":
            await self._send_scancodes(key_combo_scancodes(action.keys or []))
        elif action.type == "type_text":
            await self._type_text(action.text or "", action.interval_ms)
        elif action.type == "wait":
            await asyncio.sleep(action.duration_ms / 1000)
        else:  # pragma: no cover
            raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的动作: {action.type}")

    async def console_input_batch(
        self, actions: list[ConsoleAction], interval_ms: int = 100
    ) -> None:
        state = await self._power_state()
        if state is not PowerState.RUNNING:
            raise VMError(
                ErrorCode.VM_NOT_RUNNING,
                f"虚拟机 {self.vm.name} 当前未运行",
                remediation="先执行 vm_action start 启动虚拟机。",
            )
        mouse_only = all(action.type in _MOUSE_ACTIONS for action in actions)
        if mouse_only:
            await vbox_sdk.apply_mouse_actions(self._vm_id(), actions, interval_ms)
            return
        for index, action in enumerate(actions):
            await self.console_input(action)
            if index < len(actions) - 1 and interval_ms:
                await asyncio.sleep(interval_ms / 1000)

    async def console_paste(self, text: str, *, submit: bool = False) -> None:
        await self._type_text(text)
        if submit:
            await self._send_key("enter")

    async def _type_text(self, text: str, interval_ms: int = 0) -> None:
        if not text:
            return
        # VirtualBox 7.x 支持 keyboardputstring，能处理 Unicode。
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for index, line in enumerate(lines):
            if line:
                for offset in range(0, len(line), 200):
                    chunk = line[offset : offset + 200]
                    try:
                        await self._run(
                            ["controlvm", self._vm_id(), "keyboardputstring", chunk],
                            timeout=30,
                        )
                    except VMError:
                        await self._type_text_scancodes(chunk)
                    if interval_ms:
                        await asyncio.sleep(interval_ms / 1000)
            if index < len(lines) - 1:
                await self._send_key("enter")
                if interval_ms:
                    await asyncio.sleep(interval_ms / 1000)

    async def _type_text_scancodes(self, text: str) -> None:
        for char in text:
            if char == "\t":
                await self._send_key("tab")
            else:
                await self._send_scancodes(key_scancodes(char))

    async def _send_key(self, key: str) -> None:
        await self._send_scancodes(key_scancodes(key))

    async def _send_scancodes(self, codes: list[str]) -> None:
        if not codes:
            return
        for offset in range(0, len(codes), 50):
            await self._run(
                [
                    "controlvm",
                    self._vm_id(),
                    "keyboardputscancode",
                    *codes[offset : offset + 50],
                ],
                timeout=30,
            )

    async def prepare_console(self) -> dict[str, Any]:
        status = await self.status()
        tools = status.tools_state or "unknown"
        return {
            "changed": False,
            "message": "VirtualBox 无需额外准备控制台；截图使用 screenshotpng，鼠标注入依赖 Guest Additions。",
            "vm_state": status.state.value,
            "tools_state": tools,
        }

    def capabilities(self) -> Capabilities:
        mouse_supported = sys.platform == "win32"
        return Capabilities(
            console_screenshot=True,
            console_mouse=mouse_supported,
            console_keyboard=True,
            console_absolute_mouse=mouse_supported,
            unicode_paste=True,
            guest_exec=True,
            guest_tools=True,
            guest_ip=True,
            snapshots=True,
            memory_snapshots=True,
        )

    # ----------------------------------------------------------------- helpers
    def _vm_id(self) -> str:
        return self.vm.uuid or self.vm.path or self.vm.name

    async def _detect_os(self) -> str:
        if self.vm.os in {"windows", "linux"}:
            return self.vm.os
        if self._os_cache:
            return self._os_cache
        info = await self._showvminfo()
        self._os_cache = _os_from_ostype(info.get("ostype", ""))
        return self._os_cache

    async def _power_state(self) -> PowerState:
        info = await self._showvminfo()
        return _state_from_info(info)

    async def _showvminfo(self, *, refresh: bool = False) -> dict[str, str]:
        now = time.monotonic()
        if not refresh and self._info_cache and now - self._info_cache[0] < 2:
            return self._info_cache[1]
        output = await self._run(
            ["showvminfo", self._vm_id(), "--machinereadable"], timeout=20
        )
        info = _parse_machinereadable(output.stdout_text)
        self._info_cache = (now, info)
        if self.vm.os == "unknown":
            self._os_cache = _os_from_ostype(info.get("ostype", ""))
        return info

    async def _run(
        self,
        args: list[str],
        *,
        timeout: float = 30,
        allow_failure: bool = False,
    ) -> ProcessOutput:
        if self._binary is None:
            raise VMError(
                ErrorCode.PROVIDER_NOT_INSTALLED,
                "未找到 VBoxManage",
                remediation="安装 Oracle VirtualBox，或设置 VBOXMANAGE_PATH。",
            )
        return await _run_binary(
            self._binary, args, timeout=timeout, allow_failure=allow_failure
        )

    @contextlib.contextmanager
    def _auth_args(self) -> Iterator[list[str]]:
        if not self.vm.guest_user:
            raise VMError(
                ErrorCode.AUTH_FAILED,
                f"虚拟机 {self.vm.name} 未配置 guest_user",
            )
        password = self.credentials.require_guest_password(self.vm)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix="vm-mcp-pass-", dir=self.state_dir)
        os.close(fd)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        Path(path).write_text(password, encoding="utf-8")
        try:
            yield [f"--username={self.vm.guest_user}", f"--passwordfile={path}"]
        finally:
            try:
                Path(path).unlink()
            except OSError:
                pass

    async def _guestcontrol(
        self,
        subcommand: str,
        args: list[str],
        *,
        timeout: float = 60,
        allow_failure: bool = False,
    ) -> ProcessOutput:
        with self._auth_args() as auth:
            command = [
                "guestcontrol",
                self._vm_id(),
                subcommand,
                *auth,
                *args,
            ]
            return await self._run(command, timeout=timeout, allow_failure=allow_failure)

    @staticmethod
    def _validate_snapshot_name(name: str) -> None:
        if not name or not name.strip():
            raise VMError(ErrorCode.INVALID_ARGUMENT, "快照名称不能为空")


def _format_vbox_timestamp(value: str | None) -> str | None:
    if not value:
        return None
    try:
        timestamp = int(value)
    except ValueError:
        return value
    if timestamp > 10_000_000_000:
        timestamp //= 1000
    return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()
