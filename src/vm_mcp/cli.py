"""Command line interface for vm-mcp."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Annotated

import tomlkit
import typer

from . import __version__
from .config import (
    AppConfig,
    ConsoleConfig,
    VMConfig,
    load_config,
    resolve_config_path,
    save_config,
)
from .credentials import CredentialStore
from .errors import ErrorCode, VMError
from .logging_setup import setup_logging
from .models import ProviderKind
from .providers import discover_all, provider_availability
from .services.lab import LabService

app = typer.Typer(
    name="vm-mcp",
    help="本机 VMware / VirtualBox MCP Server",
    no_args_is_help=True,
    add_completion=False,
)

vm_app = typer.Typer(help="管理配置文件中的虚拟机", no_args_is_help=True)
credential_app = typer.Typer(help="管理 Guest / VNC 凭据", no_args_is_help=True)
console_app = typer.Typer(help="控制台准备与检查", no_args_is_help=True)
app.add_typer(vm_app, name="vm")
app.add_typer(credential_app, name="credential")
app.add_typer(console_app, name="console")

ConfigOpt = Annotated[
    Path | None,
    typer.Option(
        "--config", "-c", help="配置文件路径；默认使用 %APPDATA%/vmboxs-mcp/config.toml"
    ),
]


def _fail(exc: Exception) -> None:
    if isinstance(exc, VMError):
        typer.secho(f"{exc.code.value}: {exc.message}", fg=typer.colors.RED, err=True)
        if exc.remediation:
            typer.secho(f"提示: {exc.remediation}", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(1)
    typer.secho(f"错误: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


# ---------------------------------------------------------------------------
# serve / init
# ---------------------------------------------------------------------------
@app.command()
def serve(
    config: ConfigOpt = None,
    log_level: str | None = typer.Option(None, "--log-level", help="DEBUG/INFO/WARNING/ERROR"),
) -> None:
    """启动 stdio MCP Server。"""
    try:
        config_path = resolve_config_path(config)
        app_config = load_config(config_path)
        level = (log_level or app_config.server.log_level).upper()
        setup_logging(app_config.server.resolved_state_dir(), level)
        from . import server

        server.configure(config_path)
        server.mcp.run(transport="stdio")
    except VMError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        raise typer.Exit(0) from None
    except Exception as exc:
        _fail(exc)


@app.command()
def init(
    config: ConfigOpt = None,
    force: bool = typer.Option(False, "--force", help="覆盖已存在的配置"),
) -> None:
    """生成初始配置文件。"""
    config_path = resolve_config_path(config)
    if config_path.exists() and not force:
        typer.secho(f"配置文件已存在: {config_path}", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(1)
    try:
        path = save_config(AppConfig(), config_path)
    except Exception as exc:
        _fail(exc)
    typer.secho(f"已生成配置: {path}", fg=typer.colors.GREEN)
    typer.echo("下一步:")
    typer.echo("  1. vm-mcp discover --register")
    typer.echo("  2. 编辑配置填写 guest_user")
    typer.echo("  3. vm-mcp credential set <vm>")
    typer.echo("  4. vm-mcp install codex")


# ---------------------------------------------------------------------------
# discover
# ---------------------------------------------------------------------------
@app.command()
def discover(
    config: ConfigOpt = None,
    providers: list[str] | None = typer.Option(
        None, "--provider", "-p", help="限定 vmware / virtualbox，可重复"
    ),
    register: bool = typer.Option(False, "--register", help="把发现结果写入配置"),
    search_path: list[str] | None = typer.Option(
        None, "--search-path", help="额外的虚拟机搜索目录，可重复"
    ),
    json_output: bool = typer.Option(False, "--json", help="输出 JSON"),
) -> None:
    """发现本机虚拟机。"""
    try:
        if register:
            service = LabService(config)
            result = asyncio.run(
                service.discover(providers, register=True, search_paths=search_path)
            )
            asyncio.run(service.aclose())
            if json_output:
                typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
                return
            for item in result["registered"]:
                typer.secho(f"已注册: {item['name']}", fg=typer.colors.GREEN)
            if not result["registered"]:
                typer.echo("没有新的虚拟机需要注册。")
            return

        found = asyncio.run(discover_all(providers, search_path))
        if json_output:
            typer.echo(
                json.dumps([item.to_dict() for item in found], ensure_ascii=False, indent=2)
            )
            return
        if not found:
            typer.echo("没有发现虚拟机。")
            return
        for item in found:
            state = "运行中" if item.running else item.state
            identifier = item.path or item.uuid or ""
            typer.echo(f"{item.name}\t{item.provider}\t{state}\t{identifier}")
    except VMError as exc:
        _fail(exc)
    except Exception as exc:
        _fail(exc)


# ---------------------------------------------------------------------------
# vm management
# ---------------------------------------------------------------------------
@vm_app.command("list")
def vm_list(config: ConfigOpt = None) -> None:
    """列出配置中的虚拟机。"""
    try:
        app_config = load_config(resolve_config_path(config))
    except VMError as exc:
        _fail(exc)
    if not app_config.vms:
        typer.echo("配置中没有虚拟机。")
        return
    for vm in app_config.vms:
        identifier = vm.path or vm.uuid or ""
        typer.echo(f"{vm.name}\t{vm.provider.value}\t{vm.os}\t{identifier}")


@vm_app.command("add")
def vm_add(
    name: str = typer.Option(..., "--name", help="AI 使用的虚拟机名称"),
    provider: str = typer.Option(..., "--provider", help="vmware 或 virtualbox"),
    path: str | None = typer.Option(None, "--path", help="VMX 路径或 VirtualBox 名称"),
    uuid: str | None = typer.Option(None, "--uuid", help="VirtualBox UUID/名称"),
    os_type: str = typer.Option("unknown", "--os", help="windows / linux / unknown"),
    guest_user: str | None = typer.Option(None, "--guest-user"),
    credential: str | None = typer.Option(None, "--credential", help="凭据库账户名，默认同 VM 名称"),
    vnc_port: int | None = typer.Option(None, "--vnc-port"),
    config: ConfigOpt = None,
) -> None:
    """添加一台虚拟机到配置。"""
    try:
        try:
            provider_kind = ProviderKind(provider.lower())
        except ValueError as exc:
            raise VMError(
                ErrorCode.INVALID_ARGUMENT, "--provider 必须是 vmware 或 virtualbox"
            ) from exc
        if os_type not in {"windows", "linux", "unknown"}:
            raise VMError(ErrorCode.INVALID_ARGUMENT, "--os 必须是 windows/linux/unknown")
        app_config = load_config(resolve_config_path(config))
        if app_config.find_vm(name):
            raise VMError(
                ErrorCode.VM_ALREADY_EXISTS,
                f"虚拟机名称已存在: {name}",
            )
        vm = VMConfig(
            name=name,
            provider=provider_kind,
            path=path,
            uuid=uuid,
            os=os_type,
            guest_user=guest_user,
            credential=credential,
            console=ConsoleConfig(vnc_port=vnc_port),
        )
        app_config.vms.append(vm)
        save_config(app_config, resolve_config_path(config))
        typer.secho(f"已添加: {name}", fg=typer.colors.GREEN)
        typer.echo(f"下一步: vm-mcp credential set {name}")
    except VMError as exc:
        _fail(exc)
    except Exception as exc:
        _fail(exc)


@vm_app.command("remove")
def vm_remove(
    name: str = typer.Option(..., "--name"),
    config: ConfigOpt = None,
) -> None:
    """从配置中移除一台虚拟机。"""
    try:
        app_config = load_config(resolve_config_path(config))
        target = app_config.vm(name)
        app_config.vms = [vm for vm in app_config.vms if vm.name.lower() != target.name.lower()]
        save_config(app_config, resolve_config_path(config))
        typer.secho(f"已移除: {target.name}", fg=typer.colors.GREEN)
    except VMError as exc:
        _fail(exc)


# ---------------------------------------------------------------------------
# credentials
# ---------------------------------------------------------------------------
@credential_app.command("set")
def credential_set(
    name: str = typer.Argument(..., help="虚拟机名称"),
    field: str = typer.Option("guest", "--field", help="guest 或 vnc"),
    password: str | None = typer.Option(None, "--password", help="不传则交互输入"),
    config: ConfigOpt = None,
) -> None:
    """保存 Guest 登录密码或 VNC 密码到系统凭据库。"""
    if field not in {"guest", "vnc"}:
        typer.secho("--field 必须是 guest 或 vnc", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    try:
        app_config = load_config(resolve_config_path(config))
        vm = app_config.vm(name)
        if password is None:
            password = typer.prompt(
                f"请输入 {vm.name} 的 {field} 密码", hide_input=True, confirmation_prompt=True
            )
        store = CredentialStore()
        if field == "guest":
            store.set_guest_password(vm.keyring_account, password)
        else:
            store.set_vnc_password(vm.keyring_account, password)
        typer.secho(f"已保存 {vm.name} 的 {field} 凭据", fg=typer.colors.GREEN)
    except VMError as exc:
        _fail(exc)


@credential_app.command("test")
def credential_test(
    name: str = typer.Argument(..., help="虚拟机名称"),
    field: str = typer.Option("guest", "--field", help="guest 或 vnc"),
    config: ConfigOpt = None,
) -> None:
    """验证已保存的 Guest 凭据或 VNC 密码是否可用。"""
    if field not in {"guest", "vnc"}:
        typer.secho("--field 必须是 guest 或 vnc", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    try:
        service = LabService(config)
        try:
            if field == "guest":
                job = asyncio.run(
                    service.guest_command(
                        name,
                        "echo vm-mcp-credential-test",
                        timeout_sec=30,
                        wait_sec=20,
                    )
                )
                ok = (
                    job.get("state") == "succeeded"
                    and "vm-mcp-credential-test" in job.get("stdout", "")
                )
                payload = {
                    "ok": ok,
                    "vm": name,
                    "field": field,
                    "state": job.get("state"),
                    "exit_code": job.get("exit_code"),
                    "stdout": job.get("stdout", "")[:200],
                    "stderr": job.get("stderr", "")[:200],
                }
            else:
                observation = asyncio.run(service.observe(name))
                payload = {
                    "ok": True,
                    "vm": name,
                    "field": field,
                    "width": observation.frame.width,
                    "height": observation.frame.height,
                }
        finally:
            asyncio.run(service.aclose())
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        if not payload["ok"]:
            raise typer.Exit(1)
    except VMError as exc:
        _fail(exc)


@credential_app.command("clear")
def credential_clear(
    name: str = typer.Argument(..., help="虚拟机名称"),
    field: str = typer.Option("guest", "--field", help="guest 或 vnc"),
    config: ConfigOpt = None,
) -> None:
    """清除系统凭据库中的密码。"""
    try:
        app_config = load_config(resolve_config_path(config))
        vm = app_config.vm(name)
        CredentialStore().clear(vm.keyring_account, field)
        typer.secho(f"已清除 {vm.name} 的 {field} 凭据", fg=typer.colors.GREEN)
    except VMError as exc:
        _fail(exc)


# ---------------------------------------------------------------------------
# console
# ---------------------------------------------------------------------------
@console_app.command("prepare")
def console_prepare(
    name: str = typer.Argument(..., help="虚拟机名称"),
    config: ConfigOpt = None,
) -> None:
    """准备控制台：VMware 写入 VNC 配置；VirtualBox 检查 Guest Additions。"""
    try:
        service = LabService(config)
        result = asyncio.run(service.prepare_console(name))
        asyncio.run(service.aclose())
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("restart_required"):
            typer.secho("请启动/重启虚拟机后再使用 console_observe。", fg=typer.colors.YELLOW)
    except VMError as exc:
        _fail(exc)


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------
@app.command()
def doctor(
    config: ConfigOpt = None,
    json_output: bool = typer.Option(False, "--json"),
    deep: bool = typer.Option(
        False, "--deep", help="深度检查状态目录、keyring、VNC 端口和凭据"
    ),
) -> None:
    """检查 Provider、配置、凭据库和虚拟机状态。"""
    result: dict[str, object] = {
        "config_path": str(resolve_config_path(config)),
        "providers": [item.to_dict() for item in provider_availability()],
    }
    try:
        service = LabService(config)
        try:
            result["status"] = asyncio.run(service.lab_status())
            if deep:
                result["deep"] = asyncio.run(service.deep_diagnose())
        finally:
            asyncio.run(service.aclose())
    except Exception as exc:
        import traceback

        result["error"] = str(exc)
        result["detail"] = traceback.format_exc()
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        typer.echo(f"配置: {result['config_path']}")
        for item in result["providers"]:  # type: ignore[union-attr]
            state = "OK" if item["installed"] else "MISSING"
            typer.echo(
                f"Provider {item['provider']}: {state} {item.get('version') or ''} "
                f"{item.get('binary') or item.get('error') or ''}"
            )
        status = result.get("status")
        if isinstance(status, dict):
            for vm in status.get("vms", []):
                runtime = vm.get("runtime", {})
                typer.echo(
                    f"VM {vm['name']}: {runtime.get('state', 'unknown')} "
                    f"tools={runtime.get('tools_state')} ip={runtime.get('ip')}"
                )
        deep_result = result.get("deep")
        if isinstance(deep_result, dict):
            typer.echo(f"Keyring: {deep_result.get('keyring_backend')}")
            typer.echo(f"Audit: {deep_result.get('audit_log')}")
            for vm in deep_result.get("vms", []):
                console = vm.get("console", {})
                typer.echo(
                    f"Deep {vm['name']}: guest_password={vm.get('guest_password_saved')} "
                    f"vnc_password={vm.get('vnc_password_saved')} "
                    f"console={console}"
                )
        if "error" in result:
            typer.secho(f"错误: {result['error']}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)


# ---------------------------------------------------------------------------
# client install
# ---------------------------------------------------------------------------
def _mcp_command(config_path: Path) -> dict[str, object]:
    return {
        "command": sys.executable,
        "args": ["-m", "vm_mcp", "serve", "--config", str(config_path)],
        "env": {},
    }


def _backup(path: Path) -> None:
    if path.exists():
        backup = path.with_name(path.name + ".bak-vm-mcp")
        if not backup.exists():
            backup.write_bytes(path.read_bytes())


@app.command()
def install(
    client: str = typer.Argument(..., help="codex / claude-code / claude-desktop / cursor / trae"),
    config: ConfigOpt = None,
    print_only: bool = typer.Option(False, "--print", help="只输出配置，不写文件"),
) -> None:
    """把 vm-mcp 写入 MCP 客户端的 stdio 配置。"""
    config_path = resolve_config_path(config)
    command = _mcp_command(config_path)
    client_key = client.lower()

    if client_key == "codex":
        content = tomlkit.document()
        table = tomlkit.table()
        table["command"] = command["command"]
        table["args"] = command["args"]
        content["mcp_servers"] = tomlkit.table()
        content["mcp_servers"]["vm-mcp"] = table  # type: ignore[index]
        rendered = tomlkit.dumps(content)
        target = Path.home() / ".codex" / "config.toml"
        if print_only:
            typer.echo(rendered)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        _backup(target)
        doc = tomlkit.parse(target.read_text(encoding="utf-8")) if target.exists() else tomlkit.document()
        if "mcp_servers" not in doc:
            doc["mcp_servers"] = tomlkit.table()
        doc["mcp_servers"]["vm-mcp"] = table  # type: ignore[index]
        target.write_text(tomlkit.dumps(doc), encoding="utf-8")
        typer.secho(f"已写入 {target}；重启 Codex 后生效。", fg=typer.colors.GREEN)
        return

    if client_key in {"claude-desktop", "cursor", "claude-code", "trae"}:
        payload = {"mcpServers": {"vm-mcp": command}}
        rendered = json.dumps(payload, ensure_ascii=False, indent=2)
        if print_only or client_key == "trae":
            typer.echo(rendered)
            if client_key == "trae":
                typer.secho(
                    "Trae 的 MCP 配置文件路径因版本而异，请把上面的 JSON 粘贴到对应设置中。",
                    fg=typer.colors.YELLOW,
                )
            return

        if client_key == "claude-desktop":
            import os

            appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
            target = appdata / "Claude" / "claude_desktop_config.json"
        elif client_key == "cursor":
            target = Path.home() / ".cursor" / "mcp.json"
        else:
            target = Path.home() / ".claude.json"

        target.parent.mkdir(parents=True, exist_ok=True)
        _backup(target)
        data: dict[str, object] = {}
        if target.exists():
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        servers = data.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            servers = {}
            data["mcpServers"] = servers
        servers["vm-mcp"] = command  # type: ignore[index]
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        typer.secho(f"已写入 {target}；重启客户端后生效。", fg=typer.colors.GREEN)
        return

    typer.secho(f"不支持的客户端: {client}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


@app.command()
def version() -> None:
    """显示版本。"""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
