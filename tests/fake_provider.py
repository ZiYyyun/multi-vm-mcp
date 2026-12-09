from __future__ import annotations

from io import BytesIO

from PIL import Image as PILImage

from vm_mcp.models import (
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
from vm_mcp.providers.base import BaseProvider, DiscoveredVM, ProviderAvailability, ProviderContext


def tiny_png(color: tuple[int, int, int] = (20, 40, 60)) -> bytes:
    buffer = BytesIO()
    PILImage.new("RGB", (100, 80), color=color).save(buffer, format="PNG")
    return buffer.getvalue()


class FakeProvider(BaseProvider):
    kind = ProviderKind.VMWARE

    def __init__(self, context: ProviderContext) -> None:
        super().__init__(context)
        self.actions: list[ConsoleAction] = []
        self.pasted: list[str] = []
        self.power_calls: list[tuple[str, str, bool]] = []
        self.uploads: list[tuple] = []
        self.downloads: list[tuple] = []
        self.kills: list[GuestJobHandle] = []
        self.hang = False
        self._polls: dict[str, int] = {}

    @classmethod
    def availability(cls) -> ProviderAvailability:
        return ProviderAvailability(provider=cls.kind.value, installed=True, binary="fake", version="1.0")

    @classmethod
    async def discover(cls, search_paths: list[str] | None = None) -> list[DiscoveredVM]:
        return [
            DiscoveredVM(
                name="fake-vm",
                provider=cls.kind.value,
                path="C:/fake/fake.vmx",
                state="running",
                running=True,
                os_type="linux",
            )
        ]

    async def status(self) -> VMRuntimeStatus:
        return VMRuntimeStatus(
            name=self.vm.name,
            provider=self.kind.value,
            state=PowerState.RUNNING,
            running=True,
            tools_state="guestToolsRunning",
            ip="192.0.2.10",
            path=self.vm.path,
            os_type=self.vm.os,
        )

    async def power(self, action: str, *, start_mode: str = "gui", force: bool = False) -> dict:
        self.power_calls.append((action, start_mode, force))
        return {"action": action}

    async def snapshot_list(self) -> list[SnapshotInfo]:
        return [SnapshotInfo(name="snap1", is_current=True)]

    async def snapshot_create(self, name: str, description: str | None, include_memory: bool) -> dict:
        return {"name": name, "description": description, "include_memory": include_memory}

    async def snapshot_restore(self, name: str, force: bool) -> dict:
        return {"name": name, "force": force}

    async def snapshot_delete(self, name: str, delete_children: bool) -> dict:
        return {"name": name, "delete_children": delete_children}

    async def tools_status(self) -> str:
        return "guestToolsRunning"

    async def guest_ip(self, wait_sec: int = 10) -> str | None:
        return "192.0.2.10"

    async def guest_exec_start(self, job_id: str, spec: CommandSpec) -> GuestJobHandle:
        self._polls[job_id] = 1
        return GuestJobHandle(
            provider=self.kind.value,
            vm=self.vm.name,
            data={"job_id": job_id, "polls": 1},
        )

    async def guest_exec_poll(self, handle: GuestJobHandle) -> CommandResult:
        if self.hang:
            return CommandResult(state=TaskState.RUNNING, stdout="partial\n")
        remaining = int(handle.data.get("polls", 0))
        if remaining > 0:
            handle.data["polls"] = remaining - 1
            return CommandResult(state=TaskState.RUNNING, stdout="partial\n")
        return CommandResult(state=TaskState.SUCCEEDED, stdout="hello\n", exit_code=0)

    async def guest_exec_kill(self, handle: GuestJobHandle) -> None:
        self.kills.append(handle)

    async def console_observe(self, display: int = 0) -> Frame:
        return Frame(data=tiny_png(), width=100, height=80, format="png")

    async def guest_os(self) -> str:
        return "linux"

    async def guest_file_exists(self, guest_path: str) -> bool:
        return False

    async def guest_upload(
        self,
        local_path,
        guest_path: str,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict:
        self.uploads.append((local_path, guest_path, overwrite))
        return {"bytes": local_path.stat().st_size}

    async def guest_download(
        self,
        guest_path: str,
        local_path,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict:
        self.downloads.append((guest_path, local_path, overwrite))
        local_path.write_bytes(b"downloaded")
        return {"bytes": 10}

    async def console_input(self, action: ConsoleAction) -> None:
        if action.type == "move" and action.x is not None and action.x < 0:
            from vm_mcp.errors import ErrorCode, VMError

            raise VMError(ErrorCode.INVALID_ARGUMENT, "negative x")
        self.actions.append(action)

    async def console_paste(self, text: str, *, submit: bool = False) -> None:
        self.pasted.append(text + ("\n" if submit else ""))

    def capabilities(self) -> Capabilities:
        return Capabilities()

    async def prepare_console(self) -> dict:
        return {"changed": False, "message": "fake"}
