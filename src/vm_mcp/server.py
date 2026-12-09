"""FastMCP tool definitions for vm-mcp."""

from __future__ import annotations

import inspect
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.types import TextContent, ToolAnnotations

from .errors import ErrorCode, VMError
from .models import ConsoleAction, ScreenshotCrop
from .services.lab import LabService, Observation

logger = logging.getLogger("vm_mcp.server")

mcp = FastMCP(
    "vm-mcp",
    instructions=(
        "本服务用于操作本机 VMware Workstation/Player 与 Oracle VirtualBox 虚拟机。"
        "GUI 流程：console_observe → console_action/console_batch；每次动作必须使用最新的 "
        "observation_id。命令流程：guest_command 返回 job_id，未完成时用 command_read 继续读取；"
        "需要等待时用 command_wait，需要停止时用 command_cancel，忘记编号时用 job_list。"
        "电源和快照修改：vm_action 返回 operation_id，用 vm_operation_read 或 vm_operation_wait 确认结果。"
        "破坏性操作需要 confirm=true。"
        "截图准则：用户要求截图时，必须先问清楚截什么、什么时候截；拿到截图后必须实际读取"
        "返回的图像并严格核对是否符合预期，再报告结果。不要只看元数据就宣称截图成功。"
    ),
)

_service: LabService | None = None
_service_lock = threading.Lock()
_config_path: str | Path | None = None


def configure(config_path: str | Path | None = None) -> None:
    """Set the config path before the MCP server starts."""
    global _config_path, _service
    _config_path = config_path
    with _service_lock:
        if _service is not None:
            _service = None


def get_service() -> LabService:
    global _service
    if _service is not None:
        return _service
    with _service_lock:
        if _service is None:
            _service = LabService(_config_path)
        return _service


def _annotations(
    title: str,
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
) -> ToolAnnotations:
    return ToolAnnotations(
        title=title,
        readOnlyHint=read_only,
        destructiveHint=destructive,
        idempotentHint=idempotent,
        openWorldHint=False,
    )


async def _execute(
    factory,
    *,
    tool: str,
    vm: str | None = None,
    extra: dict[str, Any] | None = None,
) -> Any:
    service: LabService | None = None
    started = time.perf_counter()
    try:
        service = get_service()
        result = factory(service)
        if inspect.isawaitable(result):
            result = await result
        service.audit.write(
            tool,
            vm=vm,
            ok=True,
            duration_ms=(time.perf_counter() - started) * 1000,
            extra=extra,
        )
        return result
    except VMError as exc:
        if service is not None:
            service.audit.write(
                tool,
                vm=vm,
                ok=False,
                duration_ms=(time.perf_counter() - started) * 1000,
                error_code=exc.code.value,
                extra=extra,
            )
        return exc.to_dict()
    except Exception as exc:  # pragma: no cover - 防御性兜底
        logger.exception("工具执行失败")
        if service is not None:
            service.audit.write(
                tool,
                vm=vm,
                ok=False,
                duration_ms=(time.perf_counter() - started) * 1000,
                error_code=ErrorCode.INTERNAL_ERROR.value,
                extra=extra,
            )
        return {
            "ok": False,
            "error": {
                "code": ErrorCode.INTERNAL_ERROR.value,
                "message": str(exc),
            },
        }


def _progress_callback(ctx: Context | None):
    async def report(
        progress: float, total: float | None, message: str | None = None
    ) -> None:
        if ctx is None:
            return
        try:
            await ctx.report_progress(progress, total, message)
        except Exception:  # pragma: no cover - 通知失败不应中断工具
            logger.debug("progress notification failed", exc_info=True)

    return report


def _observation_content(observation: Observation, extra: dict[str, Any] | None = None):
    meta = observation.meta()
    if extra:
        meta.update(extra)
    return [
        Image(data=observation.frame.data, format=observation.frame.format),
        TextContent(type="text", text=json.dumps(meta, ensure_ascii=False)),
    ]


def _with_observation(result: Any, extra: dict[str, Any] | None = None):
    if isinstance(result, Observation):
        return _observation_content(result, extra)
    return result


# ---------------------------------------------------------------------------
# status / discovery
# ---------------------------------------------------------------------------
@mcp.tool(annotations=_annotations("Lab status", read_only=True, idempotent=True))
async def lab_status(vm: str | None = None) -> Any:
    """查看已配置虚拟机、Provider 安装状态、运行状态、Guest Tools 与控制台能力。"""
    return await _execute(lambda service: service.lab_status(vm), tool="lab_status", vm=vm)


@mcp.tool(annotations=_annotations("Discover virtual machines", idempotent=True))
async def vm_discover(
    providers: list[str] | None = None,
    register: bool = False,
    search_paths: list[str] | None = None,
) -> Any:
    """发现 VMware / VirtualBox 虚拟机；register=true 时把发现的虚拟机追加到配置。"""
    return await _execute(
        lambda service: service.discover(providers, register, search_paths),
        tool="vm_discover",
        extra={"providers": providers, "register": register},
    )


@mcp.tool(annotations=_annotations("Reload configuration", idempotent=True))
async def lab_reload() -> Any:
    """重新加载配置与凭据，关闭旧控制台连接；之后必须重新 console_observe。"""
    return await _execute(lambda service: service.reload(), tool="lab_reload")


# ---------------------------------------------------------------------------
# console
# ---------------------------------------------------------------------------
@mcp.tool(annotations=_annotations("Observe VM console", read_only=True, idempotent=True))
async def console_observe(
    vm: str,
    format: str = "png",
    max_width: int | None = None,
    crop: ScreenshotCrop | None = None,
    quality: int = 85,
    settle_ms: int = 0,
    wait_for_stable: bool = False,
    stable_timeout_sec: int = 5,
) -> Any:
    """获取虚拟机当前画面、分辨率与 observation_id。后续动作必须使用该编号。

    crop 可只截取局部区域；settle_ms 在截图前等待；wait_for_stable 会等待画面稳定。
    返回的 sha256 与 changed_from_previous 可用于截图核对。
    """
    result = await _execute(
        lambda service: service.observe(
            vm,
            format,
            max_width,
            crop,
            quality,
            settle_ms,
            wait_for_stable,
            stable_timeout_sec,
        ),
        tool="console_observe",
        vm=vm,
        extra={"format": format},
    )
    return _with_observation(result)


@mcp.tool(annotations=_annotations("Console action"))
async def console_action(
    vm: str,
    observation_id: str,
    action: ConsoleAction,
    format: str = "png",
    max_width: int | None = None,
    crop: ScreenshotCrop | None = None,
    quality: int = 85,
    settle_ms: int = 0,
) -> Any:
    """在最新观察上执行一次鼠标或键盘动作，返回动作后的画面与新 observation_id。"""
    result = await _execute(
        lambda service: service.console_action(
            vm,
            observation_id,
            action,
            format,
            max_width,
            crop,
            quality,
            settle_ms,
        ),
        tool="console_action",
        vm=vm,
        extra={"action_type": action.type, "format": format},
    )
    return _with_observation(result, {"action": action.model_dump(exclude_none=True)})


@mcp.tool(annotations=_annotations("Console action batch"))
async def console_batch(
    vm: str,
    observation_id: str,
    actions: list[ConsoleAction],
    interval_ms: int = 100,
    stop_on_error: bool = True,
    format: str = "png",
    max_width: int | None = None,
    crop: ScreenshotCrop | None = None,
    quality: int = 85,
    settle_ms: int = 0,
) -> Any:
    """执行 1-50 个可预期的短动作，返回最终画面与新 observation_id。"""
    result = await _execute(
        lambda service: service.console_batch(
            vm,
            observation_id,
            actions,
            interval_ms,
            stop_on_error,
            format,
            max_width,
            crop,
            quality,
            settle_ms,
        ),
        tool="console_batch",
        vm=vm,
        extra={"action_count": len(actions), "format": format},
    )
    return _with_observation(result, {"action_count": len(actions)})


@mcp.tool(annotations=_annotations("Wait for console change", read_only=True, idempotent=True))
async def console_wait_for_change(
    vm: str,
    observation_id: str,
    timeout_sec: int = 10,
    poll_ms: int = 250,
    format: str = "png",
    max_width: int | None = None,
    crop: ScreenshotCrop | None = None,
    quality: int = 85,
) -> Any:
    """等待画面相对指定 observation 发生变化；返回新画面与 changed 标记。

    如果超时仍无变化，返回 changed=false 和当前画面，便于 Agent 判断是否符合预期。
    """
    result = await _execute(
        lambda service: service.console_wait_for_change(
            vm,
            observation_id,
            timeout_sec,
            poll_ms,
            format,
            max_width,
            crop,
            quality,
        ),
        tool="console_wait_for_change",
        vm=vm,
        extra={"format": format},
    )
    return _with_observation(result)


@mcp.tool(annotations=_annotations("Console paste text"))
async def console_paste(
    vm: str,
    observation_id: str,
    text: str,
    submit: bool = False,
    mode: str = "auto",
    format: str = "png",
    max_width: int | None = None,
    crop: ScreenshotCrop | None = None,
    quality: int = 85,
    settle_ms: int = 0,
) -> Any:
    """向已聚焦的输入框粘贴 Unicode/长文本；submit=true 时在末尾回车。"""
    result = await _execute(
        lambda service: service.console_paste(
            vm,
            observation_id,
            text,
            submit,
            mode,
            format,
            max_width,
            crop,
            quality,
            settle_ms,
        ),
        tool="console_paste",
        vm=vm,
        extra={"text_length": len(text), "submitted": submit, "format": format},
    )
    return _with_observation(
        result, {"submitted": submit, "text_length": len(text)}
    )


@mcp.tool(annotations=_annotations("Console type saved credential"))
async def console_type_saved(
    vm: str,
    observation_id: str,
    field: Literal["username", "password"],
    submit: bool = False,
    format: str = "png",
    max_width: int | None = None,
    crop: ScreenshotCrop | None = None,
    quality: int = 85,
    settle_ms: int = 0,
) -> Any:
    """向已聚焦的登录框输入保存的用户名或密码；结果不会返回凭据文本。"""
    result = await _execute(
        lambda service: service.console_type_saved(
            vm,
            observation_id,
            field,
            submit,
            format,
            max_width,
            crop,
            quality,
            settle_ms,
        ),
        tool="console_type_saved",
        vm=vm,
        extra={"field": field, "submitted": submit, "format": format},
    )
    return _with_observation(
        result, {"field": field, "submitted": submit, "credential_returned": False}
    )


# ---------------------------------------------------------------------------
# guest commands
# ---------------------------------------------------------------------------
@mcp.tool(annotations=_annotations("Run guest command"))
async def guest_command(
    vm: str,
    command: str,
    shell: str = "auto",
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout_sec: int | None = None,
    wait_sec: int = 10,
) -> Any:
    """通过 Guest Tools 执行命令，返回 job_id；未完成时用 command_read 继续读取。"""
    return await _execute(
        lambda service: service.guest_command(
            vm, command, shell, cwd, env, timeout_sec, wait_sec
        ),
        tool="guest_command",
        vm=vm,
        extra={"command_length": len(command), "shell": shell},
    )


@mcp.tool(annotations=_annotations("Read command job", read_only=True, idempotent=True))
async def command_read(job_id: str, wait_sec: int = 5) -> Any:
    """读取同一个命令任务的状态、输出与退出码；MCP 重启后仍可继续读取。"""
    return await _execute(
        lambda service: service.command_read(job_id, wait_sec),
        tool="command_read",
    )


@mcp.tool(annotations=_annotations("Wait for command job", read_only=True, idempotent=True))
async def command_wait(
    job_id: str,
    timeout_sec: int = 30,
    ctx: Context | None = None,
) -> Any:
    """等待命令任务结束或超时；返回最终状态，wait_timed_out 表示仍未结束。

    客户端请求 progress 时，等待期间会持续上报进度。
    """
    return await _execute(
        lambda service: service.command_wait(
            job_id, timeout_sec, progress=_progress_callback(ctx)
        ),
        tool="command_wait",
    )


@mcp.tool(annotations=_annotations("Cancel command job"))
async def command_cancel(job_id: str) -> Any:
    """终止正在运行的 Guest 命令任务并标记为 cancelled；已结束的任务原样返回。"""
    return await _execute(
        lambda service: service.command_cancel(job_id),
        tool="command_cancel",
    )


@mcp.tool(annotations=_annotations("List command jobs", read_only=True, idempotent=True))
async def job_list(
    vm: str | None = None,
    state: str | None = None,
    kind: str = "command",
    limit: int = 20,
) -> Any:
    """列出命令任务或 VM 操作，可按 VM、状态与类型过滤；不返回完整输出。"""
    return await _execute(
        lambda service: service.job_list(vm, state, kind, limit),
        tool="job_list",
        vm=vm,
    )


# ---------------------------------------------------------------------------
# guest files
# ---------------------------------------------------------------------------
@mcp.tool(annotations=_annotations("Upload file to guest"))
async def guest_upload(
    vm: str,
    local_path: str,
    guest_path: str,
    overwrite: bool = False,
    timeout_sec: int = 300,
) -> Any:
    """把文件从本机传输到 Guest。

    local_path 必须在配置的文件传输根目录内；guest_path 必须是绝对路径。
    """
    return await _execute(
        lambda service: service.guest_upload(
            vm, local_path, guest_path, overwrite=overwrite, timeout_sec=timeout_sec
        ),
        tool="guest_upload",
        vm=vm,
    )


@mcp.tool(annotations=_annotations("Download file from guest"))
async def guest_download(
    vm: str,
    guest_path: str,
    local_path: str,
    overwrite: bool = False,
    timeout_sec: int = 300,
) -> Any:
    """把 Guest 文件下载到本机传输根目录。

    local_path 必须在配置的文件传输根目录内；guest_path 必须是绝对路径。
    """
    return await _execute(
        lambda service: service.guest_download(
            vm, guest_path, local_path, overwrite=overwrite, timeout_sec=timeout_sec
        ),
        tool="guest_download",
        vm=vm,
    )


@mcp.tool(annotations=_annotations("List guest directory", read_only=True, idempotent=True))
async def guest_list_dir(vm: str, guest_path: str) -> Any:
    """列出 Guest 目录内容；返回名称与 is_dir。"""
    return await _execute(
        lambda service: service.guest_list_dir(vm, guest_path),
        tool="guest_list_dir",
        vm=vm,
    )


# ---------------------------------------------------------------------------
# power / snapshots
# ---------------------------------------------------------------------------
@mcp.tool(annotations=_annotations("Wait for VM operation", read_only=True, idempotent=True))
async def vm_operation_wait(
    operation_id: str,
    timeout_sec: int = 30,
    ctx: Context | None = None,
) -> Any:
    """等待电源/快照操作结束或超时；返回最终状态，wait_timed_out 表示仍未结束。

    客户端请求 progress 时，等待期间会持续上报进度。
    """
    return await _execute(
        lambda service: service.operation_wait(
            operation_id, timeout_sec, progress=_progress_callback(ctx)
        ),
        tool="vm_operation_wait",
    )


@mcp.tool(annotations=_annotations("VM power and snapshot action", destructive=True))
async def vm_action(
    vm: str,
    action: str,
    snapshot_name: str | None = None,
    description: str | None = None,
    include_memory: bool = False,
    force: bool = False,
    confirm: bool = False,
    start_mode: str = "gui",
    delete_children: bool = False,
) -> Any:
    """电源、快照、Tools 与 IP 操作。修改类动作返回 operation_id。

    action: status | start | shutdown | power_off | reboot | pause | resume |
    suspend | save_state | tools_status | ip | snapshot_list | snapshot_create |
    snapshot_restore | snapshot_delete。
    """
    return await _execute(
        lambda service: service.vm_action(
            vm,
            action,
            snapshot_name=snapshot_name,
            description=description,
            include_memory=include_memory,
            force=force,
            confirm=confirm,
            start_mode=start_mode,
            delete_children=delete_children,
        ),
        tool="vm_action",
        vm=vm,
        extra={"action": action, "confirm": confirm, "snapshot_name": snapshot_name},
    )


@mcp.tool(annotations=_annotations("Read VM operation", read_only=True, idempotent=True))
async def vm_operation_read(operation_id: str) -> Any:
    """查询电源或快照操作的最终状态；结果不明时先查虚拟机状态，不要直接重试。"""
    return await _execute(
        lambda service: service.operation_read(operation_id),
        tool="vm_operation_read",
    )
