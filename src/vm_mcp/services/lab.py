"""High-level orchestration shared by MCP tools and the CLI."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import socket
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import keyring
from PIL import Image as PILImage

from ..audit import AuditLog
from ..config import (
    AppConfig,
    VMConfig,
    append_vms_to_config,
    ensure_state_dir,
    load_config,
    resolve_config_path,
)
from ..credentials import CredentialStore
from ..errors import ErrorCode, VMError
from ..jobs import TaskStore
from ..models import (
    ConsoleAction,
    Frame,
    GuestJobHandle,
    ProviderKind,
    ScreenshotCrop,
    TaskKind,
    TaskRecord,
    TaskState,
    utc_now,
)
from ..providers import create_provider, discover_all, provider_availability
from ..providers.base import BaseProvider, ProviderContext

logger = logging.getLogger("vm_mcp.lab")

ProgressCallback = Callable[[float, float | None, str | None], Awaitable[None]]

_READ_ONLY_ACTIONS = {"status", "tools_status", "ip", "snapshot_list"}
_POWER_ACTIONS = {
    "start",
    "shutdown",
    "power_off",
    "reboot",
    "pause",
    "resume",
    "suspend",
    "save_state",
}
_SNAPSHOT_ACTIONS = {"snapshot_create", "snapshot_restore", "snapshot_delete"}
_DESTRUCTIVE_ACTIONS = {"power_off", "snapshot_restore", "snapshot_delete"}


@dataclass
class Observation:
    id: str
    vm: str
    frame: Frame
    created_at: float
    mode: str = "console"
    sha256: str = ""
    previous_id: str | None = None
    changed: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def meta(self) -> dict[str, Any]:
        source_width = self.frame.source_width or self.frame.width
        source_height = self.frame.source_height or self.frame.height
        payload = {
            "ok": True,
            "vm": self.vm,
            "observation_id": self.id,
            "previous_observation_id": self.previous_id,
            "changed_from_previous": self.changed,
            "sha256": self.sha256,
            "width": self.frame.width,
            "height": self.frame.height,
            "source_width": source_width,
            "source_height": source_height,
            "origin_x": self.frame.origin_x,
            "origin_y": self.frame.origin_y,
            "scale_x": round(source_width / self.frame.width, 4) if self.frame.width else 1.0,
            "scale_y": round(source_height / self.frame.height, 4) if self.frame.height else 1.0,
            "format": self.frame.format,
            "image_bytes": len(self.frame.data),
            "captured_at": self.frame.captured_at.isoformat(),
        }
        payload.update(self.extra)
        return payload


class LabService:
    def __init__(self, config_path: str | Path | None = None) -> None:
        self.config_path = resolve_config_path(config_path)
        self.config: AppConfig = load_config(self.config_path)
        self.state_dir = ensure_state_dir(self.config.server.resolved_state_dir())
        self.credentials = CredentialStore()
        self.audit = AuditLog(self.state_dir)
        self.tasks = TaskStore(self.state_dir)
        self.tasks.mark_incomplete_operations_unknown()
        self.tasks.cleanup()

        self._providers: dict[str, BaseProvider] = {}
        self._provider_lock = threading.Lock()
        self._locks: dict[str, asyncio.Lock] = {}
        self._observations: dict[str, Observation] = {}
        self._background: set[asyncio.Task[Any]] = set()
        self._command_workers: dict[str, asyncio.Task[Any]] = {}

    # --------------------------------------------------------------- lifecycle
    async def reload(self) -> dict[str, Any]:
        old_count = len(self.config.vms)
        await self.close_providers()
        self.config = load_config(self.config_path)
        new_state_dir = ensure_state_dir(self.config.server.resolved_state_dir())
        if new_state_dir != self.state_dir:
            self.tasks.close()
            self.state_dir = new_state_dir
            self.audit = AuditLog(self.state_dir)
            self.tasks = TaskStore(self.state_dir)
        self._locks.clear()
        self._observations.clear()
        return {
            "ok": True,
            "config_path": str(self.config_path),
            "state_dir": str(self.state_dir),
            "vms_before": old_count,
            "vms_after": len(self.config.vms),
            "message": "配置与凭据已重新加载，控制台观察编号已失效。",
        }

    async def close_providers(self) -> None:
        providers = list(self._providers.values())
        self._providers.clear()
        for provider in providers:
            try:
                await provider.close()
            except Exception:
                logger.debug("关闭 Provider 失败", exc_info=True)

    async def aclose(self) -> None:
        for task in list(self._background):
            task.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)
        await self.close_providers()
        self.tasks.close()

    # ----------------------------------------------------------------- helpers
    def vm(self, name: str) -> VMConfig:
        return self.config.vm(name)

    def provider(self, name: str) -> BaseProvider:
        vm = self.vm(name)
        key = vm.name.lower()
        provider = self._providers.get(key)
        if provider is not None:
            return provider
        with self._provider_lock:
            provider = self._providers.get(key)
            if provider is None:
                context = ProviderContext(
                    vm=vm,
                    server=self.config.server,
                    credentials=self.credentials,
                    state_dir=self.state_dir,
                )
                provider = create_provider(context)
                self._providers[key] = provider
        return provider

    def _lock(self, vm_name: str) -> asyncio.Lock:
        key = vm_name.lower()
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _track(self, coroutine) -> asyncio.Task[Any]:
        task = asyncio.create_task(coroutine)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    def _invalidate_observation(self, vm_name: str) -> None:
        self._observations.pop(vm_name.lower(), None)

    def _set_observation(
        self,
        vm_name: str,
        frame: Frame,
        mode: str = "console",
        *,
        changed: bool | None = None,
        baseline_id: str | None = None,
    ) -> Observation:
        key = vm_name.lower()
        previous = self._observations.get(key)
        sha256 = hashlib.sha256(frame.data).hexdigest()
        observation = Observation(
            id=uuid.uuid4().hex,
            vm=vm_name,
            frame=frame,
            created_at=time.time(),
            mode=mode,
            sha256=sha256,
            previous_id=previous.id if previous else None,
            changed=(previous is None or previous.sha256 != sha256)
            if changed is None
            else changed,
        )
        if baseline_id:
            observation.extra["baseline_observation_id"] = baseline_id
        self._observations[key] = observation
        return observation

    def _validate_observation(self, vm_name: str, observation_id: str) -> Observation:
        current = self._observations.get(vm_name.lower())
        if current is None or current.id != observation_id:
            raise VMError(
                ErrorCode.STALE_OBSERVATION,
                "观察编号已过期或不属于该虚拟机",
                remediation="重新调用 console_observe，获取最新的 observation_id。",
            )
        return current

    @staticmethod
    def _validate_action_bounds(action: ConsoleAction, width: int, height: int) -> None:
        points = []
        if action.x is not None and action.y is not None:
            points.append((action.x, action.y))
        if action.to_x is not None and action.to_y is not None:
            points.append((action.to_x, action.to_y))
        for x, y in points:
            if not (0 <= x < width and 0 <= y < height):
                raise VMError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"坐标 ({x}, {y}) 超出截图范围 {width}x{height}",
                    remediation="重新 console_observe，按当前画面尺寸计算坐标。",
                )

    @staticmethod
    def _map_action_coordinates(action: ConsoleAction, frame: Frame) -> ConsoleAction:
        """Map coordinates from a cropped/scaled screenshot back to guest pixels."""

        if frame.source_width is None or frame.source_height is None:
            return action
        if (
            frame.source_width == frame.width
            and frame.source_height == frame.height
            and frame.origin_x == 0
            and frame.origin_y == 0
        ):
            return action

        scale_x = frame.source_width / frame.width
        scale_y = frame.source_height / frame.height
        update: dict[str, int] = {}
        if action.x is not None and action.y is not None:
            update["x"] = round(frame.origin_x + action.x * scale_x)
            update["y"] = round(frame.origin_y + action.y * scale_y)
        if action.to_x is not None and action.to_y is not None:
            update["to_x"] = round(frame.origin_x + action.to_x * scale_x)
            update["to_y"] = round(frame.origin_y + action.to_y * scale_y)
        return action.model_copy(update=update) if update else action

    @staticmethod
    def _encode_frame(
        frame: Frame,
        fmt: str,
        max_width: int | None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
    ) -> Frame:
        fmt = (fmt or "png").lower()
        if fmt not in {"png", "jpeg", "jpg"}:
            raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的截图格式: {fmt}")
        if max_width is not None and not 64 <= max_width <= 4096:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "max_width 必须在 64-4096 之间")
        if not 1 <= quality <= 100:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "quality 必须在 1-100 之间")
        if crop is not None and (
            crop.x + crop.width > frame.width or crop.y + crop.height > frame.height
        ):
            raise VMError(
                ErrorCode.INVALID_ARGUMENT,
                f"裁剪区域超出截图范围 {frame.width}x{frame.height}",
            )

        source_width = crop.width if crop else frame.width
        source_height = crop.height if crop else frame.height
        origin_x = crop.x if crop else 0
        origin_y = crop.y if crop else 0
        needs_resize = max_width is not None and source_width > max_width
        if fmt == "png" and not needs_resize and crop is None:
            return frame

        with PILImage.open(BytesIO(frame.data)) as source:
            image = source.convert("RGB")
            try:
                if crop is not None:
                    image = image.crop(
                        (crop.x, crop.y, crop.x + crop.width, crop.y + crop.height)
                    )
                if needs_resize:
                    ratio = max_width / image.width
                    image = image.resize((max_width, int(image.height * ratio)))
                output = BytesIO()
                if fmt == "png":
                    image.save(output, format="PNG")
                    actual_format = "png"
                else:
                    image.save(output, format="JPEG", quality=quality)
                    actual_format = "jpeg"
                data = output.getvalue()
                width, height = image.size
            finally:
                image.close()
        return Frame(
            data=data,
            width=width,
            height=height,
            format=actual_format,
            source_width=source_width,
            source_height=source_height,
            origin_x=origin_x,
            origin_y=origin_y,
        )

    async def _capture_locked(
        self,
        vm: VMConfig,
        provider: BaseProvider,
        fmt: str,
        max_width: int | None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
    ) -> Observation:
        frame = await provider.console_observe(display=vm.console.display)
        frame = self._encode_frame(frame, fmt, max_width, crop, quality)
        return self._set_observation(vm.name, frame)

    # ------------------------------------------------------------------ status
    async def lab_status(self, vm_name: str | None = None) -> dict[str, Any]:
        vm_configs = [self.vm(vm_name)] if vm_name else list(self.config.vms)

        async def describe(vm: VMConfig) -> dict[str, Any]:
            provider = self.provider(vm.name)
            item: dict[str, Any] = {
                "name": vm.name,
                "provider": vm.provider.value,
                "os": vm.os,
                "configured_path": vm.path,
                "configured_uuid": vm.uuid,
                "capabilities": provider.capabilities().to_dict(),
            }
            try:
                status = await asyncio.wait_for(provider.status(), timeout=20)
                item["runtime"] = status.to_dict()
            except TimeoutError:
                item["runtime"] = {"error": "状态查询超时"}
            except VMError as exc:
                item["runtime"] = {"error": exc.to_dict()["error"]}
            except Exception as exc:  # pragma: no cover - 本机环境相关
                item["runtime"] = {"error": str(exc)}
            return item

        vms = await asyncio.gather(*(describe(vm) for vm in vm_configs))
        return {
            "ok": True,
            "config_path": str(self.config_path),
            "state_dir": str(self.state_dir),
            "providers": [item.to_dict() for item in provider_availability()],
            "vms": vms,
        }

    # --------------------------------------------------------------- diagnosis
    async def deep_diagnose(self) -> dict[str, Any]:
        try:
            backend = keyring.get_keyring()
            keyring_name = getattr(backend, "name", backend.__class__.__name__)
        except Exception as exc:  # pragma: no cover - 依赖系统环境
            keyring_name = f"unavailable: {exc}"

        items: list[dict[str, Any]] = []
        for vm in self.config.vms:
            item: dict[str, Any] = {
                "name": vm.name,
                "provider": vm.provider.value,
                "os": vm.os,
            }
            try:
                provider = self.provider(vm.name)
                item["capabilities"] = provider.capabilities().to_dict()
            except VMError as exc:
                item["error"] = exc.to_dict()["error"]
                items.append(item)
                continue

            try:
                status = await asyncio.wait_for(provider.status(), timeout=20)
                item["runtime"] = status.to_dict()
            except TimeoutError:
                item["runtime"] = {"error": "状态查询超时"}
            except VMError as exc:
                item["runtime"] = {"error": exc.to_dict()["error"]}
            except Exception as exc:  # pragma: no cover - 本机环境相关
                item["runtime"] = {"error": str(exc)}

            try:
                item["guest_password_saved"] = bool(
                    self.credentials.get_guest_password(vm)
                )
            except VMError as exc:
                item["guest_password_saved"] = False
                item["guest_password_error"] = exc.code.value
            try:
                item["vnc_password_saved"] = bool(self.credentials.get_vnc_password(vm))
            except VMError as exc:
                item["vnc_password_saved"] = False
                item["vnc_password_error"] = exc.code.value

            if vm.provider is ProviderKind.VMWARE and vm.path:
                running = bool(item.get("runtime", {}).get("running"))
                item["console"] = _diagnose_vmware_console(vm, running=running)
            else:
                item["console"] = {
                    "transport": "screenshotpng+com",
                    "note": "VirtualBox 控制台由 screenshotpng 与 COM 鼠标注入组成；截图本身没有额外开关。",
                }
            items.append(item)

        return {
            "ok": True,
            "config_path": str(self.config_path),
            "state_dir": str(self.state_dir),
            "keyring_backend": keyring_name,
            "audit_log": str(self.audit.path),
            "vms": items,
        }

    # --------------------------------------------------------------- discovery
    async def discover(
        self,
        providers: list[str] | None = None,
        register: bool = False,
        search_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        discovered = await discover_all(providers, search_paths)
        registered: list[dict[str, Any]] = []

        if register:
            existing_names = {vm.name.lower() for vm in self.config.vms}
            existing_paths = {
                str(Path(vm.path)).lower() for vm in self.config.vms if vm.path
            }
            existing_uuids = {vm.uuid.lower() for vm in self.config.vms if vm.uuid}
            new_vms: list[VMConfig] = []
            for item in discovered:
                if item.path and str(Path(item.path)).lower() in existing_paths:
                    continue
                if item.uuid and item.uuid.lower() in existing_uuids:
                    continue
                name = item.name
                if name.lower() in existing_names:
                    name = f"{name} ({item.provider})"
                if name.lower() in existing_names:
                    name = f"{name}-{item.uuid[:8] if item.uuid else len(new_vms)}"
                try:
                    if item.provider == ProviderKind.VMWARE.value and item.path:
                        config = VMConfig(
                            name=name,
                            provider=ProviderKind.VMWARE,
                            path=item.path,
                            os=item.os_type,
                        )
                    elif item.provider == ProviderKind.VIRTUALBOX.value and item.uuid:
                        config = VMConfig(
                            name=name,
                            provider=ProviderKind.VIRTUALBOX,
                            uuid=item.uuid,
                            os=item.os_type,
                        )
                    else:
                        continue
                except Exception as exc:
                    logger.warning("跳过无法注册的虚拟机 %s: %s", item.name, exc)
                    continue
                new_vms.append(config)
                existing_names.add(name.lower())

            if new_vms:
                append_vms_to_config(new_vms, self.config_path)
                await self.reload()
                registered = [vm.to_dict() for vm in new_vms]

        return {
            "ok": True,
            "discovered": [item.to_dict() for item in discovered],
            "registered": registered,
            "register_note": (
                "已注册的虚拟机需要在配置文件中填写 guest_user，并通过 "
                "vm-mcp credential set <vm> 保存密码。"
                if registered
                else None
            ),
        }

    # ----------------------------------------------------------------- console
    async def observe(
        self,
        vm_name: str,
        fmt: str = "png",
        max_width: int | None = None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
        settle_ms: int = 0,
        wait_for_stable: bool = False,
        stable_timeout_sec: int = 5,
    ) -> Observation:
        if not 0 <= settle_ms <= 5000:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "settle_ms 必须在 0-5000 之间")
        if not 1 <= stable_timeout_sec <= 30:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "stable_timeout_sec 必须在 1-30 之间")
        vm = self.vm(vm_name)
        provider = self.provider(vm_name)
        async with self._lock(vm_name):
            if settle_ms:
                await asyncio.sleep(settle_ms / 1000)
            if not wait_for_stable:
                return await self._capture_locked(
                    vm, provider, fmt, max_width, crop, quality
                )

            deadline = time.monotonic() + stable_timeout_sec
            previous_data: bytes | None = None
            observation: Observation | None = None
            while True:
                observation = await self._capture_locked(
                    vm, provider, fmt, max_width, crop, quality
                )
                stable = previous_data == observation.frame.data
                if stable:
                    observation.extra["stable"] = True
                    return observation
                previous_data = observation.frame.data
                if time.monotonic() >= deadline:
                    observation.extra["stable"] = False
                    observation.extra["stable_timeout"] = True
                    return observation
                await asyncio.sleep(0.15)

    async def console_action(
        self,
        vm_name: str,
        observation_id: str,
        action: ConsoleAction,
        fmt: str = "png",
        max_width: int | None = None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
        settle_ms: int = 0,
    ) -> Observation:
        if not 0 <= settle_ms <= 5000:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "settle_ms 必须在 0-5000 之间")
        vm = self.vm(vm_name)
        provider = self.provider(vm_name)
        async with self._lock(vm_name):
            observation = self._validate_observation(vm_name, observation_id)
            self._validate_action_bounds(
                action, observation.frame.width, observation.frame.height
            )
            await provider.console_input(
                self._map_action_coordinates(action, observation.frame)
            )
            if settle_ms:
                await asyncio.sleep(settle_ms / 1000)
            self._invalidate_observation(vm_name)
            return await self._capture_locked(
                vm, provider, fmt, max_width, crop, quality
            )

    async def console_batch(
        self,
        vm_name: str,
        observation_id: str,
        actions: list[ConsoleAction],
        interval_ms: int = 100,
        stop_on_error: bool = True,
        fmt: str = "png",
        max_width: int | None = None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
        settle_ms: int = 0,
    ) -> Observation:
        if not 1 <= len(actions) <= 50:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "console_batch 一次需要 1-50 个动作")
        if not 0 <= interval_ms <= 5000:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "interval_ms 必须在 0-5000 之间")
        if not 0 <= settle_ms <= 5000:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "settle_ms 必须在 0-5000 之间")
        vm = self.vm(vm_name)
        provider = self.provider(vm_name)
        async with self._lock(vm_name):
            observation = self._validate_observation(vm_name, observation_id)
            mapped_actions = [
                self._map_action_coordinates(action, observation.frame)
                for action in actions
            ]
            if stop_on_error:
                for action in actions:
                    self._validate_action_bounds(
                        action, observation.frame.width, observation.frame.height
                    )
            errors: list[dict[str, Any]] = []
            if stop_on_error:
                try:
                    await provider.console_input_batch(mapped_actions, interval_ms)
                except Exception:
                    self._invalidate_observation(vm_name)
                    raise
            else:
                for index, action in enumerate(actions):
                    try:
                        self._validate_action_bounds(
                            action, observation.frame.width, observation.frame.height
                        )
                        await provider.console_input(mapped_actions[index])
                    except VMError as exc:
                        errors.append(
                            {
                                "index": index,
                                "action": action.type,
                                "error": exc.to_dict()["error"],
                            }
                        )
                    if index < len(actions) - 1 and interval_ms:
                        await asyncio.sleep(interval_ms / 1000)
            if settle_ms:
                await asyncio.sleep(settle_ms / 1000)
            self._invalidate_observation(vm_name)
            result = await self._capture_locked(
                vm, provider, fmt, max_width, crop, quality
            )
            if errors:
                result.extra["action_errors"] = errors
            return result

    async def console_wait_for_change(
        self,
        vm_name: str,
        observation_id: str,
        timeout_sec: int = 10,
        poll_ms: int = 250,
        fmt: str = "png",
        max_width: int | None = None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
    ) -> Observation:
        if not 1 <= timeout_sec <= 60:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "timeout_sec 必须在 1-60 之间")
        if not 100 <= poll_ms <= 2000:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "poll_ms 必须在 100-2000 之间")
        vm = self.vm(vm_name)
        provider = self.provider(vm_name)
        async with self._lock(vm_name):
            baseline = self._validate_observation(vm_name, observation_id)
            started = time.monotonic()
            deadline = started + timeout_sec
            observation: Observation | None = None
            while time.monotonic() < deadline:
                await asyncio.sleep(poll_ms / 1000)
                observation = await self._capture_locked(
                    vm, provider, fmt, max_width, crop, quality
                )
                if observation.sha256 != baseline.sha256:
                    observation.changed = True
                    observation.extra["baseline_observation_id"] = baseline.id
                    observation.extra["elapsed_ms"] = round(
                        (time.monotonic() - started) * 1000
                    )
                    return observation

            observation = observation or await self._capture_locked(
                vm, provider, fmt, max_width, crop, quality
            )
            observation.changed = False
            observation.extra["baseline_observation_id"] = baseline.id
            observation.extra["elapsed_ms"] = round(
                (time.monotonic() - started) * 1000
            )
            observation.extra["timeout"] = True
            return observation

    async def console_paste(
        self,
        vm_name: str,
        observation_id: str,
        text: str,
        submit: bool = False,
        mode: str = "auto",
        fmt: str = "png",
        max_width: int | None = None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
        settle_ms: int = 0,
    ) -> Observation:
        if not text:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "粘贴文本不能为空")
        if mode not in {"auto", "keys", "clipboard"}:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "mode 必须是 auto/keys/clipboard")
        if not 0 <= settle_ms <= 5000:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "settle_ms 必须在 0-5000 之间")
        vm = self.vm(vm_name)
        provider = self.provider(vm_name)
        async with self._lock(vm_name):
            self._validate_observation(vm_name, observation_id)
            await provider.console_paste(text, submit=submit)
            if settle_ms:
                await asyncio.sleep(settle_ms / 1000)
            self._invalidate_observation(vm_name)
            return await self._capture_locked(
                vm, provider, fmt, max_width, crop, quality
            )

    async def console_type_saved(
        self,
        vm_name: str,
        observation_id: str,
        field: str,
        submit: bool = False,
        fmt: str = "png",
        max_width: int | None = None,
        crop: ScreenshotCrop | None = None,
        quality: int = 85,
        settle_ms: int = 0,
    ) -> Observation:
        if field not in {"username", "password"}:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "field 必须是 username 或 password")
        if not 0 <= settle_ms <= 5000:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "settle_ms 必须在 0-5000 之间")
        vm = self.vm(vm_name)
        if field == "username":
            value = vm.guest_user
            if not value:
                raise VMError(ErrorCode.CREDENTIAL_NOT_FOUND, "没有保存 Guest 用户名")
        else:
            value = self.credentials.require_guest_password(vm)

        provider = self.provider(vm_name)
        async with self._lock(vm_name):
            self._validate_observation(vm_name, observation_id)
            await provider.console_paste(value, submit=submit)
            if settle_ms:
                await asyncio.sleep(settle_ms / 1000)
            self._invalidate_observation(vm_name)
            return await self._capture_locked(
                vm, provider, fmt, max_width, crop, quality
            )

    # ---------------------------------------------------------------- commands
    async def guest_command(
        self,
        vm_name: str,
        command: str,
        shell: str = "auto",
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        wait_sec: int = 10,
    ) -> dict[str, Any]:
        if not command.strip():
            raise VMError(ErrorCode.INVALID_ARGUMENT, "command 不能为空")
        if shell not in {"auto", "cmd", "powershell", "bash", "sh"}:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "不支持的 shell")
        timeout = timeout_sec or self.config.server.default_command_timeout
        if not 1 <= timeout <= self.config.server.max_command_timeout:
            raise VMError(
                ErrorCode.INVALID_ARGUMENT,
                f"timeout_sec 必须在 1-{self.config.server.max_command_timeout} 之间",
            )
        if not 0 <= wait_sec <= 60:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "wait_sec 必须在 0-60 之间")

        vm = self.vm(vm_name)
        provider = self.provider(vm_name)
        job_id = uuid.uuid4().hex
        from ..models import CommandSpec

        spec = CommandSpec(
            command=command,
            shell=shell,
            cwd=cwd,
            env=env or {},
            timeout_sec=timeout,
            os_type=vm.os,
        )
        handle = await provider.guest_exec_start(job_id, spec)
        task = self.tasks.create(
            TaskKind.COMMAND,
            vm.name,
            TaskState.RUNNING,
            data={
                "job_id": job_id,
                "command": command,
                "shell": shell,
                "cwd": cwd,
                "timeout_sec": timeout,
                "handle": handle.to_dict(),
                "stdout": "",
                "stderr": "",
                "exit_code": None,
                "truncated": False,
                "timed_out": False,
                "started_at": utc_now().isoformat(),
            },
        )
        self._start_command_worker(task.id, handle)
        await self._wait_for_command(task.id, wait_sec)
        return self.command_view(task.id)

    async def command_read(self, job_id: str, wait_sec: int = 5) -> dict[str, Any]:
        record = self.tasks.get(job_id)
        if record.kind is not TaskKind.COMMAND:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "该编号不是命令任务")
        if record.state in {TaskState.RUNNING, TaskState.PENDING}:
            handle_data = record.data.get("handle")
            if handle_data and job_id not in self._command_workers:
                self._start_command_worker(job_id, GuestJobHandle.from_dict(handle_data))
            await self._wait_for_command(job_id, wait_sec)
        return self.command_view(job_id)

    async def command_wait(
        self,
        job_id: str,
        timeout_sec: int = 30,
        *,
        progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        if not 1 <= timeout_sec <= 300:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "timeout_sec 必须在 1-300 之间")
        record = self.tasks.get(job_id)
        if record.kind is not TaskKind.COMMAND:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "该编号不是命令任务")

        started = time.monotonic()
        last_report = 0.0
        if progress:
            await progress(0, timeout_sec, "开始等待命令任务")
        while True:
            record = self.tasks.get(job_id)
            if record.state not in {TaskState.PENDING, TaskState.RUNNING}:
                break
            elapsed = time.monotonic() - started
            if elapsed >= timeout_sec:
                break
            if progress and elapsed - last_report >= 1.0:
                await progress(elapsed, timeout_sec, "等待命令任务完成")
                last_report = elapsed
            await asyncio.sleep(0.25)

        view = self.command_view(job_id)
        view["wait_timed_out"] = view["state"] in {
            TaskState.PENDING.value,
            TaskState.RUNNING.value,
        }
        if progress:
            message = "等待超时，任务仍在运行" if view["wait_timed_out"] else "等待结束"
            await progress(timeout_sec, timeout_sec, message)
        return view

    async def command_cancel(self, job_id: str) -> dict[str, Any]:
        record = self.tasks.get(job_id)
        if record.kind is not TaskKind.COMMAND:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "该编号不是命令任务")
        if record.state not in {TaskState.PENDING, TaskState.RUNNING}:
            return self.command_view(job_id)

        handle_data = record.data.get("handle")
        kill_error: dict[str, Any] | None = None
        if handle_data:
            handle = GuestJobHandle.from_dict(handle_data)
            try:
                await self.provider(handle.vm).guest_exec_kill(handle)
            except VMError as exc:
                kill_error = exc.to_dict()["error"]

        worker = self._command_workers.pop(job_id, None)
        if worker and not worker.done():
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass

        data: dict[str, Any] = {
            "cancelled_at": utc_now().isoformat(),
            "timed_out": False,
        }
        if kill_error:
            data["kill_error"] = kill_error
        self.tasks.update(job_id, state=TaskState.CANCELLED, data=data)
        return self.command_view(job_id)

    def job_list(
        self,
        vm: str | None = None,
        state: str | None = None,
        kind: str = "command",
        limit: int = 20,
    ) -> dict[str, Any]:
        if kind not in {"command", "operation", "all"}:
            raise VMError(
                ErrorCode.INVALID_ARGUMENT, "kind 必须是 command/operation/all"
            )
        task_state: TaskState | None = None
        if state:
            try:
                task_state = TaskState(state)
            except ValueError as exc:
                raise VMError(
                    ErrorCode.INVALID_ARGUMENT, f"不支持的 state: {state}"
                ) from exc
        if not 1 <= limit <= 100:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "limit 必须在 1-100 之间")

        records = self.tasks.list(
            kind=None if kind == "all" else TaskKind(kind),
            vm=vm,
            state=task_state,
            limit=limit,
        )
        jobs: list[dict[str, Any]] = []
        for record in records:
            entry: dict[str, Any] = {
                "job_id": record.id,
                "kind": record.kind.value,
                "vm": record.vm,
                "state": record.state.value,
                "updated_at": record.updated_at,
            }
            if record.kind is TaskKind.COMMAND:
                entry["command"] = (record.data.get("command") or "")[:200]
                entry["exit_code"] = record.data.get("exit_code")
            else:
                entry["action"] = record.data.get("action")
                entry["snapshot_name"] = record.data.get("snapshot_name")
            jobs.append(entry)
        return {"ok": True, "jobs": jobs}

    def command_view(self, job_id: str) -> dict[str, Any]:
        record = self.tasks.get(job_id)
        return {
            "ok": True,
            "job_id": job_id,
            "vm": record.vm,
            "state": record.state.value,
            "cancelled": record.state is TaskState.CANCELLED,
            "command": record.data.get("command"),
            "stdout": record.data.get("stdout", ""),
            "stderr": record.data.get("stderr", ""),
            "exit_code": record.data.get("exit_code"),
            "truncated": record.data.get("truncated", False),
            "timed_out": record.data.get("timed_out", False),
            "error": record.data.get("error"),
            "started_at": record.data.get("started_at"),
            "updated_at": record.updated_at,
        }

    def _start_command_worker(self, task_id: str, handle: GuestJobHandle) -> None:
        existing = self._command_workers.get(task_id)
        if existing and not existing.done():
            return
        task = self._track(self._command_worker(task_id, handle))
        self._command_workers[task_id] = task

    async def _command_worker(self, task_id: str, handle: GuestJobHandle) -> None:
        try:
            while True:
                record = self.tasks.get(task_id)
                if record.state not in {TaskState.PENDING, TaskState.RUNNING}:
                    return
                provider = self.provider(handle.vm)
                result = await provider.guest_exec_poll(handle)
                if result.state is TaskState.RUNNING:
                    if (
                        result.stdout != record.data.get("stdout", "")
                        or result.stderr != record.data.get("stderr", "")
                    ):
                        self.tasks.update(task_id, data=result.to_dict())
                    await asyncio.sleep(0.5)
                    continue
                self.tasks.update(task_id, state=result.state, data=result.to_dict())
                return
        except asyncio.CancelledError:
            raise
        except VMError as exc:
            self.tasks.update(
                task_id,
                state=TaskState.FAILED,
                data={"error": exc.to_dict()["error"]},
            )
        except Exception as exc:  # pragma: no cover - 本机环境相关
            logger.exception("命令任务 %s 失败", task_id)
            self.tasks.update(
                task_id,
                state=TaskState.FAILED,
                data={
                    "error": {
                        "code": ErrorCode.INTERNAL_ERROR.value,
                        "message": str(exc),
                    }
                },
            )
        finally:
            self._command_workers.pop(task_id, None)

    async def _wait_for_command(self, job_id: str, wait_sec: int) -> None:
        deadline = time.monotonic() + max(0, wait_sec)
        while time.monotonic() < deadline:
            record = self.tasks.get(job_id)
            if record.state not in {TaskState.PENDING, TaskState.RUNNING}:
                return
            await asyncio.sleep(0.25)

    # ------------------------------------------------------------------- files
    def _transfer_root(self) -> Path:
        return ensure_state_dir(self.config.server.resolved_transfer_root())

    def _resolve_local_path(self, local_path: str, *, must_exist: bool) -> Path:
        root = self._transfer_root()
        candidate = Path(local_path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        candidate = candidate.resolve()
        if candidate != root and root not in candidate.parents:
            raise VMError(
                ErrorCode.PATH_NOT_ALLOWED,
                f"本地路径必须位于文件传输根目录下: {root}",
                remediation=(
                    "使用相对路径，或在配置 [server].file_transfer_root 中设置允许的根目录。"
                ),
            )
        if must_exist and not candidate.is_file():
            raise VMError(
                ErrorCode.FILE_NOT_FOUND,
                f"本地文件不存在: {candidate}",
            )
        return candidate

    @staticmethod
    def _validate_guest_path(guest_path: str) -> str:
        value = guest_path.strip()
        if not value:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "guest_path 不能为空")
        if "\x00" in value or any(ord(char) < 32 for char in value):
            raise VMError(ErrorCode.INVALID_ARGUMENT, "guest_path 含非法控制字符")
        normalized = value.replace("\\", "/")
        if any(part == ".." for part in normalized.split("/")):
            raise VMError(
                ErrorCode.PATH_NOT_ALLOWED,
                "guest_path 不允许包含 .. 路径穿越",
            )
        is_absolute = (
            value.startswith("/")
            or value.startswith("\\\\")
            or (
                len(value) >= 3
                and value[0].isalpha()
                and value[1] == ":"
                and value[2] in {"\\", "/"}
            )
        )
        if not is_absolute:
            raise VMError(
                ErrorCode.INVALID_ARGUMENT,
                f"guest_path 必须是绝对路径: {value}",
            )
        return value

    async def guest_upload(
        self,
        vm_name: str,
        local_path: str,
        guest_path: str,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        if not 1 <= timeout_sec <= 3600:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "timeout_sec 必须在 1-3600 之间")
        vm = self.vm(vm_name)
        local = self._resolve_local_path(local_path, must_exist=True)
        size = local.stat().st_size
        if size > self.config.server.max_transfer_bytes:
            raise VMError(
                ErrorCode.FILE_TOO_LARGE,
                f"文件超过上传限制: {size} > {self.config.server.max_transfer_bytes}",
            )
        guest = self._validate_guest_path(guest_path)
        provider = self.provider(vm_name)
        result = await provider.guest_upload(
            local,
            guest,
            overwrite=overwrite,
            timeout_sec=timeout_sec,
        )
        return {
            "ok": True,
            "vm": vm.name,
            "local_path": str(local),
            "guest_path": guest,
            "bytes": result.get("bytes", size),
        }

    async def guest_download(
        self,
        vm_name: str,
        guest_path: str,
        local_path: str,
        *,
        overwrite: bool = False,
        timeout_sec: int = 300,
    ) -> dict[str, Any]:
        if not 1 <= timeout_sec <= 3600:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "timeout_sec 必须在 1-3600 之间")
        vm = self.vm(vm_name)
        local = self._resolve_local_path(local_path, must_exist=False)
        if local.exists() and not overwrite:
            raise VMError(
                ErrorCode.FILE_ALREADY_EXISTS,
                f"本地文件已存在: {local}",
                remediation="传入 overwrite=true 覆盖。",
            )
        local.parent.mkdir(parents=True, exist_ok=True)
        guest = self._validate_guest_path(guest_path)
        provider = self.provider(vm_name)
        result = await provider.guest_download(
            guest,
            local,
            overwrite=overwrite,
            timeout_sec=timeout_sec,
        )
        size = local.stat().st_size if local.exists() else result.get("bytes", 0)
        if size > self.config.server.max_transfer_bytes:
            raise VMError(
                ErrorCode.FILE_TOO_LARGE,
                f"下载文件超过限制: {size} > {self.config.server.max_transfer_bytes}",
                details={"local_path": str(local), "bytes": size},
            )
        return {
            "ok": True,
            "vm": vm.name,
            "guest_path": guest,
            "local_path": str(local),
            "bytes": size,
        }

    async def guest_list_dir(self, vm_name: str, guest_path: str) -> dict[str, Any]:
        vm = self.vm(vm_name)
        guest = self._validate_guest_path(guest_path)
        provider = self.provider(vm_name)
        os_type = await provider.guest_os()
        if os_type == "windows":
            command = (
                f"Get-ChildItem -LiteralPath {_quote_powershell(guest)} | "
                "ForEach-Object { if ($_.PSIsContainer) { $_.Name + '/' } else { $_.Name } }"
            )
            shell = "powershell"
        elif os_type == "linux":
            command = f"ls -1 -p -- {_quote_posix(guest)}"
            shell = "bash"
        else:
            raise VMError(
                ErrorCode.CONFIG_ERROR,
                f"无法判断虚拟机 {vm.name} 的 Guest OS，请在配置中设置 os=windows/linux",
            )
        job = await self.guest_command(
            vm_name,
            command,
            shell=shell,
            timeout_sec=30,
            wait_sec=10,
        )
        if job["state"] != TaskState.SUCCEEDED.value:
            return {
                "ok": job["state"] == TaskState.RUNNING.value,
                "vm": vm.name,
                "guest_path": guest,
                "state": job["state"],
                "job": job,
                "entries": [],
            }
        entries: list[dict[str, Any]] = []
        for line in job["stdout"].splitlines():
            name = line.strip()
            if not name:
                continue
            is_dir = name.endswith("/")
            entries.append({"name": name.rstrip("/"), "is_dir": is_dir})
        return {
            "ok": True,
            "vm": vm.name,
            "guest_path": guest,
            "entries": entries,
            "count": len(entries),
        }

    # ----------------------------------------------------------------- actions
    async def vm_action(
        self,
        vm_name: str,
        action: str,
        *,
        snapshot_name: str | None = None,
        description: str | None = None,
        include_memory: bool = False,
        force: bool = False,
        confirm: bool = False,
        start_mode: str = "gui",
        delete_children: bool = False,
    ) -> dict[str, Any]:
        action = action.strip().lower()
        if action not in _READ_ONLY_ACTIONS | _POWER_ACTIONS | _SNAPSHOT_ACTIONS:
            raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的 vm_action: {action}")
        vm = self.vm(vm_name)
        provider = self.provider(vm_name)

        if action == "status":
            return {"ok": True, "status": (await provider.status()).to_dict()}
        if action == "tools_status":
            return {"ok": True, "tools_state": await provider.tools_status()}
        if action == "ip":
            return {"ok": True, "ip": await provider.guest_ip()}
        if action == "snapshot_list":
            snapshots = await provider.snapshot_list()
            return {"ok": True, "snapshots": [item.to_dict() for item in snapshots]}

        if action in _DESTRUCTIVE_ACTIONS and not confirm:
            raise VMError(
                ErrorCode.CONFIRMATION_REQUIRED,
                f"{action} 是破坏性操作，需要 confirm=true",
                remediation="确认目标虚拟机无误后，传入 confirm=true 再执行。",
            )
        if action in _SNAPSHOT_ACTIONS and not snapshot_name:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "快照操作需要 snapshot_name")
        if not 1 <= len(start_mode) <= 16:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "start_mode 无效")

        self._invalidate_observation(vm.name)
        task = self.tasks.create(
            TaskKind.OPERATION,
            vm.name,
            TaskState.RUNNING,
            data={
                "action": action,
                "snapshot_name": snapshot_name,
                "description": description,
                "include_memory": include_memory,
                "force": force,
                "start_mode": start_mode,
                "delete_children": delete_children,
                "started_at": utc_now().isoformat(),
            },
        )
        self._track(
            self._operation_worker(
                task.id,
                vm.name,
                action,
                snapshot_name=snapshot_name,
                description=description,
                include_memory=include_memory,
                force=force,
                start_mode=start_mode,
                delete_children=delete_children,
            )
        )
        return {
            "ok": True,
            "operation_id": task.id,
            "vm": vm.name,
            "action": action,
            "state": TaskState.RUNNING.value,
            "message": "操作已开始；使用 vm_operation_read 查询结果。",
        }

    async def _operation_worker(
        self,
        task_id: str,
        vm_name: str,
        action: str,
        *,
        snapshot_name: str | None,
        description: str | None,
        include_memory: bool,
        force: bool,
        start_mode: str,
        delete_children: bool,
    ) -> None:
        try:
            provider = self.provider(vm_name)
            async with self._lock(vm_name):
                if action in _POWER_ACTIONS:
                    result = await provider.power(
                        action, start_mode=start_mode, force=force
                    )
                elif action == "snapshot_create":
                    result = await provider.snapshot_create(
                        snapshot_name or "", description, include_memory
                    )
                elif action == "snapshot_restore":
                    result = await provider.snapshot_restore(snapshot_name or "", force)
                elif action == "snapshot_delete":
                    result = await provider.snapshot_delete(
                        snapshot_name or "", delete_children
                    )
                else:  # pragma: no cover - 已在入口校验
                    raise VMError(ErrorCode.INVALID_ARGUMENT, f"不支持的动作: {action}")
            self.tasks.update(
                task_id,
                state=TaskState.SUCCEEDED,
                data={"result": result, "finished_at": utc_now().isoformat()},
            )
        except asyncio.CancelledError:
            raise
        except VMError as exc:
            self.tasks.update(
                task_id,
                state=TaskState.FAILED,
                data={"error": exc.to_dict()["error"], "finished_at": utc_now().isoformat()},
            )
        except Exception as exc:  # pragma: no cover - 本机环境相关
            logger.exception("操作任务 %s 失败", task_id)
            self.tasks.update(
                task_id,
                state=TaskState.FAILED,
                data={
                    "error": {
                        "code": ErrorCode.INTERNAL_ERROR.value,
                        "message": str(exc),
                    },
                    "finished_at": utc_now().isoformat(),
                },
            )

    async def operation_wait(
        self,
        operation_id: str,
        timeout_sec: int = 30,
        *,
        progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        if not 1 <= timeout_sec <= 300:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "timeout_sec 必须在 1-300 之间")
        record = self.tasks.get(operation_id)
        if record.kind is not TaskKind.OPERATION:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "该编号不是 VM 操作")

        started = time.monotonic()
        last_report = 0.0
        if progress:
            await progress(0, timeout_sec, "开始等待 VM 操作")
        while True:
            record = self.tasks.get(operation_id)
            if record.state not in {TaskState.PENDING, TaskState.RUNNING}:
                break
            elapsed = time.monotonic() - started
            if elapsed >= timeout_sec:
                break
            if progress and elapsed - last_report >= 1.0:
                await progress(elapsed, timeout_sec, "等待 VM 操作完成")
                last_report = elapsed
            await asyncio.sleep(0.25)

        view = self.operation_read(operation_id)
        view["wait_timed_out"] = view["state"] in {
            TaskState.PENDING.value,
            TaskState.RUNNING.value,
        }
        if progress:
            message = "等待超时，操作仍在运行" if view["wait_timed_out"] else "等待结束"
            await progress(timeout_sec, timeout_sec, message)
        return view

    def operation_read(self, operation_id: str) -> dict[str, Any]:
        record = self.tasks.get(operation_id)
        if record.kind is not TaskKind.OPERATION:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "该编号不是 VM 操作")
        return {
            "ok": True,
            "operation_id": operation_id,
            "vm": record.vm,
            "action": record.data.get("action"),
            "state": record.state.value,
            "result": record.data.get("result"),
            "error": record.data.get("error"),
            "message": record.data.get("message"),
            "started_at": record.data.get("started_at"),
            "updated_at": record.updated_at,
        }

    # ---------------------------------------------------------------- console prep
    async def prepare_console(self, vm_name: str) -> dict[str, Any]:
        vm = self.vm(vm_name)
        provider = self.provider(vm_name)
        result = await provider.prepare_console()
        return {"ok": True, "vm": vm.name, **result}

    # ------------------------------------------------------------------- misc
    def task_list(self, vm: str | None = None, limit: int = 50) -> list[TaskRecord]:
        return self.tasks.list(vm=vm, limit=limit)


def _quote_powershell(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _quote_posix(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _diagnose_vmware_console(vm: VMConfig, *, running: bool) -> dict[str, Any]:
    from ..providers.vmware import _read_vmx_value

    vmx = Path(vm.path or "")
    enabled = (
        _read_vmx_value(vmx, "RemoteDisplay.vnc.enabled", "").upper() == "TRUE"
    )
    raw_port = vm.console.vnc_port or _read_vmx_value(
        vmx, "RemoteDisplay.vnc.port", ""
    )
    port: int | None = None
    try:
        port = int(raw_port) if raw_port else None
    except ValueError:
        port = None

    reachable: bool | None = None
    if enabled and port:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.5):
                reachable = True
        except OSError:
            reachable = False

    if not enabled:
        remediation = "关机后运行 vm-mcp console prepare <vm>，再启动虚拟机。"
    elif not running:
        remediation = "启动虚拟机后再检查 VNC 端口。"
    elif reachable is False:
        remediation = "检查 VNC 端口与本地防火墙，或重新运行 console prepare。"
    else:
        remediation = None
    return {
        "transport": "vnc",
        "vnc_enabled": enabled,
        "vnc_port": port,
        "vnc_reachable": reachable,
        "remediation": remediation,
    }
