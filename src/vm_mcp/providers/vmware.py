"""VMware Workstation / Player provider based on vmrun and VNC."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from ..console.vnc import VncConsole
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

_VMRUN_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    / "VMware"
    / "VMware Workstation"
    / "vmrun.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    / "VMware"
    / "VMware Workstation"
    / "vmrun.exe",
    Path("/usr/bin/vmrun"),
    Path("/Applications/VMware Fusion.app/Contents/Library/vmrun"),
]

_DEFAULT_SEARCH_DIRS = [
    Path.home() / "Documents" / "Virtual Machines",
    Path.home() / "Virtual Machines",
]


def _host_type() -> str:
    return "fusion" if sys.platform == "darwin" else "ws"


def _norm_path(value: str) -> str:
    return os.path.normcase(os.path.normpath(value.strip()))


def _strip_hints(text: str) -> str:
    lines = [
        line
        for line in text.splitlines()
        if not line.startswith("Hint: If the tool supports running outside the sandbox")
    ]
    return "\n".join(lines).strip()


class VMwareProvider(BaseProvider):
    kind = ProviderKind.VMWARE

    def __init__(self, context: ProviderContext) -> None:
        super().__init__(context)
        self._binary = resolve_binary(
            "VMRUN_PATH", _VMRUN_CANDIDATES, "vmrun", "vmrun.exe"
        )
        self._vnc: VncConsole | None = None

    # -------------------------------------------------------------- lifecycle
    @classmethod
    def availability(cls) -> ProviderAvailability:
        binary = resolve_binary("VMRUN_PATH", _VMRUN_CANDIDATES, "vmrun", "vmrun.exe")
        if binary is None:
            return ProviderAvailability(
                provider=cls.kind.value,
                installed=False,
                error="未找到 vmrun；请安装 VMware Workstation/Player 或设置 VMRUN_PATH",
            )
        try:
            result = subprocess.run(
                [str(binary)],
                capture_output=True,
                timeout=15,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            text = decode_output(result.stdout + result.stderr)
            match = re.search(r"vmrun version\s+([^\s]+)", text, re.IGNORECASE)
            version = match.group(1) if match else None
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
        binary = resolve_binary("VMRUN_PATH", _VMRUN_CANDIDATES, "vmrun", "vmrun.exe")
        if binary is None:
            raise VMError(
                ErrorCode.PROVIDER_NOT_INSTALLED,
                "未找到 vmrun",
                remediation="安装 VMware Workstation/Player，或设置 VMRUN_PATH。",
            )

        running_result = await run_process([str(binary), "-T", _host_type(), "list"], timeout=20)
        running = {
            _norm_path(line.strip())
            for line in _strip_hints(running_result.stdout_text).splitlines()
            if line.strip().lower().endswith(".vmx")
        }

        roots = [Path(path).expanduser() for path in (search_paths or [])]
        roots.extend(_DEFAULT_SEARCH_DIRS)
        vmx_files = await asyncio.to_thread(_scan_vmx_files, roots)

        discovered: list[DiscoveredVM] = []
        for path in vmx_files:
            info = _read_vmx_info(path)
            discovered.append(
                DiscoveredVM(
                    name=info["name"] or path.stem,
                    provider=cls.kind.value,
                    path=str(path),
                    state="running" if _norm_path(str(path)) in running else "stopped",
                    running=_norm_path(str(path)) in running,
                    os_type=info["os_type"],
                )
            )

        known = {_norm_path(item.path or "") for item in discovered}
        for path_text in running:
            if path_text in known:
                continue
            path = Path(path_text)
            info = _read_vmx_info(path)
            discovered.append(
                DiscoveredVM(
                    name=info["name"] or path.stem,
                    provider=cls.kind.value,
                    path=str(path),
                    state="running",
                    running=True,
                    os_type=info["os_type"],
                )
            )
        return sorted(discovered, key=lambda item: item.name.lower())

    async def close(self) -> None:
        self._vnc = None

    # ------------------------------------------------------------------ status
    async def status(self) -> VMRuntimeStatus:
        state = await self._power_state()
        tools_state = None
        ip = None
        if state is PowerState.RUNNING:
            try:
                tools_state = await self.tools_status()
            except VMError:
                tools_state = None
            if tools_state and "running" in tools_state.lower() and self.vm.guest_user:
                try:
                    ip = await asyncio.wait_for(self.guest_ip(wait_sec=2), timeout=6)
                except (TimeoutError, VMError):
                    ip = None
        return VMRuntimeStatus(
            name=self.vm.name,
            provider=self.kind.value,
            state=state,
            running=state is PowerState.RUNNING,
            tools_state=tools_state,
            ip=ip,
            path=self.vm.path,
            os_type=self.vm.os,
        )

    async def _power_state(self) -> PowerState:
        running = await self._list_running()
        if self.vm.path and _norm_path(self.vm.path) in running:
            return PowerState.RUNNING
        if self.vm.path:
            vmx = Path(self.vm.path)
            if vmx.with_suffix(".vmss").exists():
                return PowerState.SUSPENDED
        return PowerState.STOPPED

    async def _list_running(self) -> set[str]:
        output = await self._run(["list"], timeout=20)
        return {
            _norm_path(line.strip())
            for line in _strip_hints(output.stdout_text).splitlines()
            if line.strip().lower().endswith(".vmx")
        }

    async def power(
        self,
        action: str,
        *,
        start_mode: str = "gui",
        force: bool = False,
    ) -> dict[str, Any]:
        vmx = self._require_path()
        if action == "start":
            mode = "nogui" if start_mode.lower() in {"headless", "nogui"} else "gui"
            await self._run(["start", vmx, mode], timeout=60)
        elif action == "shutdown":
            await self._run(["stop", vmx, "hard" if force else "soft"], timeout=120)
        elif action == "power_off":
            await self._run(["stop", vmx, "hard"], timeout=60)
        elif action == "reboot":
            await self._run(["reset", vmx, "hard" if force else "soft"], timeout=120)
        elif action in {"suspend", "save_state"}:
            await self._run(["suspend", vmx, "hard" if force else "soft"], timeout=120)
        elif action == "pause":
            await self._run(["pause", vmx], timeout=30)
        elif action == "resume":
            await self._run(["unpause", vmx], timeout=30)
        else:
            raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的电源动作: {action}")
        return {"action": action, "vm": self.vm.name, "message": "vmrun 命令已完成"}

    # ---------------------------------------------------------------- snapshot
    async def snapshot_list(self) -> list[SnapshotInfo]:
        output = await self._run(["listSnapshots", self._require_path()], timeout=30)
        snapshots: list[SnapshotInfo] = []
        for line in _strip_hints(output.stdout_text).splitlines():
            line = line.strip()
            if not line or line.lower().startswith("total snapshots"):
                continue
            snapshots.append(SnapshotInfo(name=line))
        return snapshots

    async def snapshot_create(
        self, name: str, description: str | None, include_memory: bool
    ) -> dict[str, Any]:
        self._validate_snapshot_name(name)
        await self._run(["snapshot", self._require_path(), name], timeout=180)
        message = "快照已创建"
        if description:
            message += "；vmrun 不支持快照描述，描述未写入"
        message += "；内存状态由 VMware 默认策略决定"
        return {"name": name, "message": message}

    async def snapshot_restore(self, name: str, force: bool) -> dict[str, Any]:
        self._validate_snapshot_name(name)
        state = await self._power_state()
        if state is PowerState.RUNNING:
            if not force:
                raise VMError(
                    ErrorCode.VM_MUST_BE_OFF,
                    "VMware 快照恢复要求虚拟机处于关机或挂起状态",
                    remediation="先执行 vm_action shutdown，或使用 force=true 自动强制关机。",
                )
            await self._run(["stop", self._require_path(), "hard"], timeout=60)
            await self._wait_for_state(PowerState.STOPPED, timeout=60)
        await self._run(["revertToSnapshot", self._require_path(), name], timeout=180)
        return {"name": name, "message": "已恢复到指定快照"}

    async def snapshot_delete(self, name: str, delete_children: bool) -> dict[str, Any]:
        self._validate_snapshot_name(name)
        args = ["deleteSnapshot", self._require_path(), name]
        if delete_children:
            args.append("andDeleteChildren")
        await self._run(args, timeout=180)
        return {"name": name, "message": "快照已删除"}

    async def _wait_for_state(self, expected: PowerState, timeout: int) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if await self._power_state() is expected:
                return
            await asyncio.sleep(1)
        raise VMError(
            ErrorCode.TIMEOUT,
            f"等待虚拟机进入 {expected.value} 状态超时",
        )

    # ------------------------------------------------------------------- guest
    async def tools_status(self) -> str:
        output = await self._run(["checkToolsState", self._require_path()], timeout=20)
        text = _strip_hints(output.stdout_text).strip()
        return text.splitlines()[0].strip() if text else "unknown"

    async def guest_ip(self, wait_sec: int = 10) -> str | None:
        args = ["getGuestIPAddress", self._require_path()]
        if wait_sec > 0:
            args.append("-wait")
        try:
            output = await self._run(args, timeout=max(10, wait_sec + 5))
        except VMError:
            self._guest_auth()
            output = await self._run(
                ["getGuestIPAddress", self._require_path(), "-wait"],
                guest=True,
                timeout=max(10, wait_sec + 5),
            )
        for line in reversed(_strip_hints(output.stdout_text).splitlines()):
            candidate = line.strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", candidate):
                return candidate
        return None

    async def guest_exec_start(self, job_id: str, spec: CommandSpec) -> GuestJobHandle:
        vmx = self._require_path()
        self._guest_auth()
        os_type = self._detect_os()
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
        guest_dir = self._guest_job_dir(job_id, os_type)
        parent = str(Path(guest_dir).parent) if os_type == "windows" else "/tmp/vm-mcp"

        await self._ensure_guest_dir(parent, ignore_errors=True)
        await self._ensure_guest_dir(guest_dir)

        host_dir = self.state_dir / "jobs" / job_id
        host_dir.mkdir(parents=True, exist_ok=True)

        out_path = join_guest(guest_dir, "stdout.txt", os_type)
        err_path = join_guest(guest_dir, "stderr.txt", os_type)
        exit_path = join_guest(guest_dir, "exit.txt", os_type)

        script_name, script_bytes = build_wrapper(spec, os_type, out_path, err_path, exit_path)
        script_path = join_guest(guest_dir, script_name, os_type)
        host_script = host_dir / script_name
        host_script.write_bytes(script_bytes)
        await self._copy_to_guest(host_script, script_path)

        if os_type == "windows":
            if spec.shell in {"auto", "powershell"}:
                program = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
                args = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path]
            else:
                program = r"C:\Windows\System32\cmd.exe"
                args = ["/d", "/c", script_path]
        else:
            program = "/bin/bash" if spec.shell == "bash" else "/bin/sh"
            args = [script_path]

        await self._run(
            ["runProgramInGuest", vmx, "-noWait", program, *args],
            guest=True,
            timeout=60,
        )
        pid = await self._find_guest_pid(job_id)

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
                "pid": pid,
            },
        )

    async def _find_guest_pid(self, marker: str) -> int | None:
        try:
            output = await self._run(
                ["listProcessesInGuest", self._require_path()],
                guest=True,
                timeout=30,
            )
        except VMError:
            return None
        for line in output.stdout_text.splitlines():
            if marker not in line:
                continue
            match = re.search(r"\bPID\s*[:=]?\s*(\d+)\b", line, re.IGNORECASE)
            if not match:
                match = re.match(r"\s*(\d{2,})\b", line)
            if match:
                return int(match.group(1))
        return None

    async def guest_exec_poll(self, handle: GuestJobHandle) -> CommandResult:
        data = handle.data
        deadline = float(data["deadline"])
        if not await self._guest_file_exists(data["exit_path"]):
            if time.time() >= deadline:
                await self.guest_exec_kill(handle)
                stdout, stderr = await self._read_guest_outputs(handle)
                stdout, truncated = self._clip_output(stdout)
                stderr, _ = self._clip_output(stderr)
                return CommandResult(
                    state=TaskState.TIMED_OUT,
                    stdout=stdout,
                    stderr=stderr,
                    truncated=truncated,
                    timed_out=True,
                )
            stdout, stderr = await self._read_guest_outputs(handle)
            stdout, truncated = self._clip_output(stdout)
            stderr, _ = self._clip_output(stderr)
            return CommandResult(
                state=TaskState.RUNNING,
                stdout=stdout,
                stderr=stderr,
                truncated=truncated,
            )

        exit_code = await self._read_guest_exit(handle)
        stdout, stderr = await self._read_guest_outputs(handle)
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
        pid = handle.data.get("pid")
        if pid:
            try:
                await self._run(
                    ["killProcessInGuest", self._require_path(), str(pid)],
                    guest=True,
                    timeout=30,
                )
                return
            except VMError:
                pass

        try:
            output = await self._run(
                ["listProcessesInGuest", self._require_path()],
                guest=True,
                timeout=30,
            )
        except VMError:
            return
        job_marker = Path(handle.data["guest_dir"]).name
        for line in output.stdout_text.splitlines():
            if job_marker not in line:
                continue
            match = re.search(r"\bPID\s*[:=]\s*(\d+)", line, re.IGNORECASE)
            if match:
                try:
                    await self._run(
                        ["killProcessInGuest", self._require_path(), match.group(1)],
                        guest=True,
                        timeout=30,
                    )
                except VMError:
                    continue

    async def _read_guest_exit(self, handle: GuestJobHandle) -> int:
        text = await self._copy_from_guest_text(handle.data["exit_path"], Path(handle.data["host_dir"]) / "exit.txt")
        match = re.search(r"-?\d+", text)
        return int(match.group(0)) if match else 1

    async def _read_guest_outputs(self, handle: GuestJobHandle) -> tuple[str, str]:
        host_dir = Path(handle.data["host_dir"])
        stdout_text = await self._copy_from_guest_text(
            handle.data["stdout_path"], host_dir / "stdout.txt", best_effort=True
        )
        stderr_text = await self._copy_from_guest_text(
            handle.data["stderr_path"], host_dir / "stderr.txt", best_effort=True
        )
        return stdout_text, stderr_text

    async def _copy_from_guest_text(
        self, guest_path: str, host_path: Path, *, best_effort: bool = False
    ) -> str:
        host_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if not await self._guest_file_exists(guest_path):
                return ""
            await self._run(
                ["CopyFileFromGuestToHost", self._require_path(), guest_path, str(host_path)],
                guest=True,
                timeout=60,
            )
        except VMError:
            if best_effort:
                return ""
            raise
        if not host_path.exists():
            return ""
        return decode_output(host_path.read_bytes())

    async def _cleanup_guest_job(self, handle: GuestJobHandle) -> None:
        for key in ("stdout_path", "stderr_path", "exit_path"):
            guest_path = handle.data.get(key)
            if guest_path:
                try:
                    await self._run(
                        ["deleteFileInGuest", self._require_path(), guest_path],
                        guest=True,
                        timeout=20,
                    )
                except VMError:
                    pass
        try:
            await self._run(
                ["deleteDirectoryInGuest", self._require_path(), handle.data["guest_dir"]],
                guest=True,
                timeout=20,
            )
        except VMError:
            pass

    # ------------------------------------------------------------------- files
    async def guest_os(self) -> str:
        return self._detect_os()

    async def guest_file_exists(self, guest_path: str) -> bool:
        return await self._guest_file_exists(guest_path)

    async def guest_upload(
        self,
        local_path: Path,
        guest_path: str,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        self._guest_auth()
        if not overwrite and await self._guest_file_exists(guest_path):
            raise VMError(
                ErrorCode.FILE_ALREADY_EXISTS,
                f"Guest 文件已存在: {guest_path}",
                remediation="传入 overwrite=true 覆盖，或换一个目标路径。",
            )
        await self._run(
            ["CopyFileFromHostToGuest", self._require_path(), str(local_path), guest_path],
            guest=True,
            timeout=timeout_sec,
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
        self._guest_auth()
        if not await self._guest_file_exists(guest_path):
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
        await self._run(
            ["CopyFileFromGuestToHost", self._require_path(), guest_path, str(local_path)],
            guest=True,
            timeout=timeout_sec,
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
        vnc = self._vnc_console(required=False)
        if vnc is not None:
            try:
                return await asyncio.to_thread(vnc.observe)
            except VMError:
                # VNC 凭据错误或未就绪时，截图仍可通过 vmrun 只读降级。
                return await self._capture_screen_fallback()
        return await self._capture_screen_fallback()

    async def _capture_screen_fallback(self) -> Frame:
        with tempfile.TemporaryDirectory(prefix="vm-mcp-screen-") as temp_dir:
            path = Path(temp_dir) / "screen.png"
            await self._run(
                ["captureScreen", self._require_path(), str(path)],
                timeout=60,
            )
            if not path.exists():
                raise VMError(
                    ErrorCode.CONSOLE_NOT_READY,
                    "vmrun 未生成截图文件",
                    remediation="确认虚拟机正在运行，并开启 VNC 控制台。",
                )
            data = path.read_bytes()
        from io import BytesIO

        from PIL import Image as PILImage

        with PILImage.open(BytesIO(data)) as image:
            width, height = image.size
        return Frame(data=data, width=width, height=height, format="png")

    async def console_input(self, action: ConsoleAction) -> None:
        vnc = self._vnc_console(required=True)
        await asyncio.to_thread(vnc.input, action)

    async def console_input_batch(
        self, actions: list[ConsoleAction], interval_ms: int = 100
    ) -> None:
        vnc = self._vnc_console(required=True)
        await asyncio.to_thread(vnc.input_batch, actions, interval_ms)

    async def console_paste(self, text: str, *, submit: bool = False) -> None:
        vnc = self._vnc_console(required=True)
        if all(char.isascii() for char in text):
            await asyncio.to_thread(vnc.paste, text, submit)
            return

        # VMware VNC 的 client cut text 支持并不稳定，优先使用 Guest 剪贴板助手。
        await self._set_guest_clipboard(text)
        await asyncio.to_thread(vnc.input, ConsoleAction(type="hotkey", keys=["ctrl", "v"]))
        if submit:
            await asyncio.to_thread(vnc.input, ConsoleAction(type="key", key="enter"))

    async def _set_guest_clipboard(self, text: str) -> None:
        self._guest_auth()
        os_type = self._detect_os()
        token = secrets.token_hex(4)
        with tempfile.TemporaryDirectory(prefix="vm-mcp-paste-") as temp_dir:
            host_dir = Path(temp_dir)
            host_text = host_dir / "clipboard.txt"
            host_text.write_bytes(text.encode("utf-8"))

            if os_type == "windows":
                guest_text = rf"C:\Users\Public\vm-mcp\clipboard-{token}.txt"
                guest_script = rf"C:\Users\Public\vm-mcp\set-clipboard-{token}.ps1"
                host_script = host_dir / "set-clipboard.ps1"
                script = (
                    "$ErrorActionPreference = 'Stop'\r\n"
                    f"$text = Get-Content -Raw -Encoding UTF8 '{guest_text}'\r\n"
                    "Set-Clipboard -Value $text\r\n"
                )
                host_script.write_text("\ufeff" + script, encoding="utf-8")
            else:
                guest_text = f"/tmp/vm-mcp/clipboard-{token}.txt"
                guest_script = f"/tmp/vm-mcp/set-clipboard-{token}.sh"
                host_script = host_dir / "set-clipboard.sh"
                script = (
                    "#!/bin/sh\n"
                    f"if command -v xclip >/dev/null 2>&1; then\n"
                    f"  xclip -selection clipboard < '{guest_text}'\n"
                    f"elif command -v xsel >/dev/null 2>&1; then\n"
                    f"  xsel --clipboard --input < '{guest_text}'\n"
                    "else\n"
                    "  exit 3\n"
                    "fi\n"
                )
                host_script.write_text(script, encoding="utf-8")

            await self._ensure_guest_dir(
                r"C:\Users\Public\vm-mcp" if os_type == "windows" else "/tmp/vm-mcp",
                ignore_errors=True,
            )
            await self._copy_to_guest(host_text, guest_text)
            await self._copy_to_guest(host_script, guest_script)
            if os_type == "windows":
                await self._run(
                    [
                        "runProgramInGuest",
                        self._require_path(),
                        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        guest_script,
                    ],
                    guest=True,
                    timeout=30,
                )
            else:
                await self._run(
                    ["runProgramInGuest", self._require_path(), "/bin/sh", guest_script],
                    guest=True,
                    timeout=30,
                )
            for guest_file in (guest_text, guest_script):
                try:
                    await self._run(
                        ["deleteFileInGuest", self._require_path(), guest_file],
                        guest=True,
                        timeout=20,
                    )
                except VMError:
                    pass

    async def prepare_console(self) -> dict[str, Any]:
        state = await self._power_state()
        if state is PowerState.RUNNING:
            raise VMError(
                ErrorCode.VM_MUST_BE_OFF,
                "开启 VMware VNC 前需要先关闭虚拟机",
                remediation="先关机，再运行 vm-mcp console prepare。",
            )

        vmx = self._require_path()
        port = self.vm.console.vnc_port or find_free_port(5901)
        password = self.credentials.get_vnc_password(self.vm)
        generated = False
        if not password:
            password = secrets.token_urlsafe(6)[:8]
            generated = True
            self.credentials.set_vnc_password(self.vm.keyring_account, password)

        values = {
            "RemoteDisplay.vnc.enabled": "TRUE",
            "RemoteDisplay.vnc.port": str(port),
            "RemoteDisplay.vnc.address": self.vm.console.vnc_address,
            "RemoteDisplay.vnc.password": password,
        }
        backup = _set_vmx_values(Path(vmx), values)
        self._vnc = None
        return {
            "changed": True,
            "port": port,
            "vnc_address": self.vm.console.vnc_address,
            "password_saved": True,
            "password_generated": generated,
            "backup": str(backup) if backup else None,
            "restart_required": True,
            "message": "VNC 配置已写入 VMX；启动虚拟机后控制台即可使用。",
        }

    def capabilities(self) -> Capabilities:
        return Capabilities(
            console_screenshot=True,
            console_mouse=True,
            console_keyboard=True,
            console_absolute_mouse=True,
            unicode_paste=True,
            guest_exec=True,
            guest_tools=True,
            guest_ip=True,
            snapshots=True,
            memory_snapshots=False,
        )

    # ----------------------------------------------------------------- helpers
    def _require_path(self) -> str:
        if not self.vm.path:
            raise VMError(ErrorCode.CONFIG_ERROR, f"虚拟机 {self.vm.name} 缺少 path")
        return self.vm.path

    def _guest_auth(self) -> tuple[str, str]:
        if not self.vm.guest_user:
            raise VMError(
                ErrorCode.AUTH_FAILED,
                f"虚拟机 {self.vm.name} 未配置 guest_user",
                remediation="在配置文件中填写 guest_user，并保存对应密码。",
            )
        return self.vm.guest_user, self.credentials.require_guest_password(self.vm)

    def _detect_os(self) -> str:
        if self.vm.os in {"windows", "linux"}:
            return self.vm.os
        path = Path(self._require_path())
        if not path.exists():
            return "unknown"
        text = path.read_text(encoding="utf-8", errors="replace")
        match = re.search(r'^guestOS\s*=\s*"([^"]+)"', text, re.MULTILINE)
        guest_os = (match.group(1) if match else "").lower()
        if "windows" in guest_os or "win" in guest_os:
            return "windows"
        if any(token in guest_os for token in ("linux", "ubuntu", "centos", "debian", "fedora")):
            return "linux"
        return "unknown"

    @staticmethod
    def _guest_job_dir(job_id: str, os_type: str) -> str:
        if os_type == "windows":
            return rf"C:\Users\Public\vm-mcp\{job_id}"
        return f"/tmp/vm-mcp/{job_id}"

    async def _ensure_guest_dir(self, path: str, *, ignore_errors: bool = False) -> None:
        try:
            await self._run(
                ["createDirectoryInGuest", self._require_path(), path],
                guest=True,
                timeout=30,
            )
        except VMError:
            if ignore_errors:
                return
            exists = await self._run(
                ["directoryExistsInGuest", self._require_path(), path],
                guest=True,
                timeout=20,
                allow_failure=True,
            )
            if exists.returncode != 0:
                raise

    async def _copy_to_guest(self, host_path: Path, guest_path: str) -> None:
        await self._run(
            ["CopyFileFromHostToGuest", self._require_path(), str(host_path), guest_path],
            guest=True,
            timeout=60,
        )

    async def _guest_file_exists(self, guest_path: str) -> bool:
        result = await self._run(
            ["fileExistsInGuest", self._require_path(), guest_path],
            guest=True,
            timeout=20,
            allow_failure=True,
        )
        return result.returncode == 0

    def _vnc_console(self, *, required: bool) -> VncConsole | None:
        if self._vnc is not None:
            return self._vnc
        vmx = Path(self._require_path())
        enabled = _read_vmx_value(vmx, "RemoteDisplay.vnc.enabled", "").upper()
        raw_port = self.vm.console.vnc_port or _read_vmx_value(
            vmx, "RemoteDisplay.vnc.port", ""
        )
        if enabled != "TRUE" or not raw_port:
            if required:
                raise VMError(
                    ErrorCode.CONSOLE_NOT_READY,
                    "VMware VNC 控制台未启用",
                    remediation="先关机并运行 vm-mcp console prepare <vm>，再启动虚拟机。",
                )
            return None
        try:
            port = int(raw_port)
        except ValueError:
            return None
        host = self.vm.console.vnc_address
        connect_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
        password = self.credentials.get_vnc_password(self.vm) or _read_vmx_value(
            vmx, "RemoteDisplay.vnc.password", ""
        )
        self._vnc = VncConsole(
            connect_host,
            port,
            password or None,
        )
        return self._vnc

    async def _run(
        self,
        args: list[str],
        *,
        guest: bool = False,
        timeout: float = 30,
        allow_failure: bool = False,
    ) -> ProcessOutput:
        if self._binary is None:
            raise VMError(
                ErrorCode.PROVIDER_NOT_INSTALLED,
                "未找到 vmrun",
                remediation="安装 VMware Workstation/Player，或设置 VMRUN_PATH。",
            )
        command = [str(self._binary), "-T", _host_type()]
        if guest:
            user, password = self._guest_auth()
            command.extend(["-gu", user, "-gp", password])
        command.extend(args)
        result = await run_process(command, timeout=timeout)
        text = _strip_hints(result.stderr_text or result.stdout_text)
        if result.returncode != 0 and not allow_failure:
            raise VMError(
                ErrorCode.PROVIDER_ERROR,
                self._clean_error(text) or f"vmrun 退出码 {result.returncode}",
                details={"command": Path(args[0]).name, "returncode": result.returncode},
            )
        return result

    @staticmethod
    def _validate_snapshot_name(name: str) -> None:
        if not name or not name.strip():
            raise VMError(ErrorCode.INVALID_ARGUMENT, "快照名称不能为空")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _scan_vmx_files(roots: list[Path]) -> list[Path]:
    found: dict[str, Path] = {}
    for root in roots:
        if not root.exists():
            continue
        base_depth = len(root.parts)
        for directory, dirnames, filenames in os.walk(root):
            depth = len(Path(directory).parts) - base_depth
            if depth >= 6:
                dirnames[:] = []
            dirnames[:] = [
                name
                for name in dirnames
                if not name.startswith(".") and not name.endswith(".lck")
            ]
            for filename in filenames:
                if filename.lower().endswith(".vmx"):
                    path = Path(directory) / filename
                    found[_norm_path(str(path))] = path
            if len(found) >= 5000:
                return list(found.values())
    return list(found.values())


def _read_vmx_info(path: Path) -> dict[str, str]:
    name = ""
    os_type = "unknown"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"name": path.stem, "os_type": os_type}
    name_match = re.search(r'^displayName\s*=\s*"([^"]*)"', text, re.MULTILINE)
    if name_match:
        name = name_match.group(1).strip()
    guest_match = re.search(r'^guestOS\s*=\s*"([^"]*)"', text, re.MULTILINE)
    guest_os = (guest_match.group(1) if guest_match else "").lower()
    if "windows" in guest_os or "win" in guest_os:
        os_type = "windows"
    elif any(token in guest_os for token in ("linux", "ubuntu", "centos", "debian", "fedora")):
        os_type = "linux"
    return {"name": name, "os_type": os_type}


def _read_vmx_value(path: Path, key: str, default: str) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default
    match = re.search(rf'^\s*{re.escape(key)}\s*=\s*"([^"]*)"', text, re.MULTILINE)
    return match.group(1) if match else default


def _set_vmx_values(path: Path, values: dict[str, str]) -> Path | None:
    if not path.exists():
        raise VMError(ErrorCode.CONFIG_ERROR, f"VMX 文件不存在: {path}")
    backup = path.with_name(path.name + ".bak-vm-mcp")
    original = path.read_text(encoding="utf-8", errors="replace")
    if not backup.exists():
        backup.write_text(original, encoding="utf-8")

    lines = original.splitlines()
    remaining = dict(values)
    for index, line in enumerate(lines):
        match = re.match(r"^\s*([\w.]+)\s*=", line)
        if match and match.group(1) in remaining:
            key = match.group(1)
            lines[index] = f'{key} = "{remaining.pop(key)}"'
    for key, value in remaining.items():
        lines.append(f'{key} = "{value}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return backup


def find_free_port(start: int = 5901, end: int = 5999) -> int:
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise VMError(ErrorCode.CONFIG_ERROR, "没有可用的 VNC 端口 (5901-5999)")
