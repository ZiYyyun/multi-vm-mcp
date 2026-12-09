"""Configuration loading and persistence."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

import tomlkit
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .errors import ErrorCode, VMError
from .models import ProviderKind


def _appdata() -> Path:
    value = os.environ.get("APPDATA")
    return Path(value) if value else Path.home() / "AppData" / "Roaming"


def _localappdata() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    return Path(value) if value else Path.home() / "AppData" / "Local"


def default_config_path() -> Path:
    if os.name == "nt":
        return _appdata() / "vmboxs-mcp" / "config.toml"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / "vmboxs-mcp" / "config.toml"


def default_state_dir() -> Path:
    if os.name == "nt":
        return _localappdata() / "vmboxs-mcp"
    xdg = os.environ.get("XDG_STATE_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "state") / "vmboxs-mcp"


def resolve_config_path(path: str | Path | None = None) -> Path:
    raw = path or os.environ.get("VM_MCP_CONFIG")
    if raw:
        return Path(raw).expanduser().resolve()
    return default_config_path()


def ensure_state_dir(path: Path) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise VMError(
            ErrorCode.INTERNAL_ERROR,
            f"无法创建状态目录: {path}: {exc}",
            remediation=(
                "在配置文件的 [server] 中把 state_dir 设置为当前用户可写的目录，"
                "例如工作区下的 .vm-mcp-state。"
            ),
        ) from exc
    return path


class ConsoleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vnc_port: int | None = Field(default=None, ge=1, le=65535)
    vnc_address: str = "127.0.0.1"
    display: int = Field(default=0, ge=0, le=3)
    transport: Literal["auto", "vnc"] = "auto"


class VMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    provider: ProviderKind
    path: str | None = None
    uuid: str | None = None
    os: Literal["windows", "linux", "unknown"] = "unknown"
    guest_user: str | None = None
    credential: str | None = None
    console: ConsoleConfig = Field(default_factory=ConsoleConfig)

    # 预留的 ESXi / vCenter 字段，v1 不实现对应 Provider。
    host: str | None = None
    datacenter: str | None = None
    cluster: str | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("虚拟机名称不能为空")
        return value

    @field_validator("path")
    @classmethod
    def _clean_path(cls, value: str | None) -> str | None:
        return str(Path(value).expanduser()) if value else None

    @model_validator(mode="after")
    def _validate_provider_fields(self) -> VMConfig:
        if self.provider is ProviderKind.VMWARE:
            if not self.path:
                raise ValueError("VMware 虚拟机需要 path (指向 .vmx 文件)")
            if not self.path.lower().endswith(".vmx"):
                raise ValueError("VMware 虚拟机的 path 必须指向 .vmx 文件")
        elif self.provider is ProviderKind.VIRTUALBOX:
            if not (self.uuid or self.path):
                raise ValueError("VirtualBox 虚拟机需要 uuid 或 path (名称/UUID)")
        elif self.provider is ProviderKind.ESXI and not self.host:
            raise ValueError("ESXi 虚拟机需要 host")
        return self

    @property
    def identifier(self) -> str:
        return self.uuid or self.path or self.name

    @property
    def keyring_account(self) -> str:
        return self.credential or self.name

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state_dir: str | None = None
    default_command_timeout: int = Field(default=120, ge=1, le=3600)
    max_command_timeout: int = Field(default=3600, ge=1, le=86400)
    command_output_limit: int = Field(default=200_000, ge=1024)
    search_paths: list[str] = Field(default_factory=list)
    vnc_host: str = "127.0.0.1"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    file_transfer_root: str | None = None
    max_transfer_bytes: int = Field(default=100_000_000, ge=1024, le=2_000_000_000)

    def resolved_state_dir(self) -> Path:
        if self.state_dir:
            return Path(self.state_dir).expanduser().resolve()
        return default_state_dir()

    def resolved_transfer_root(self) -> Path:
        if self.file_transfer_root:
            return Path(self.file_transfer_root).expanduser().resolve()
        return (self.resolved_state_dir() / "transfers").resolve()


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: ServerConfig = Field(default_factory=ServerConfig)
    vms: list[VMConfig] = Field(default_factory=list)

    def vm(self, name: str) -> VMConfig:
        needle = name.strip().lower()
        for vm in self.vms:
            if vm.name.lower() == needle:
                return vm
        raise VMError(
            ErrorCode.VM_NOT_FOUND,
            f"未找到名为 {name!r} 的虚拟机",
            remediation="使用 lab_status 查看已配置的虚拟机，或先通过 vm_discover 注册。",
        )

    def find_vm(self, name: str) -> VMConfig | None:
        needle = name.strip().lower()
        return next((vm for vm in self.vms if vm.name.lower() == needle), None)

    def validate_unique_names(self) -> None:
        seen: dict[str, str] = {}
        for vm in self.vms:
            key = vm.name.lower()
            if key in seen:
                raise VMError(
                    ErrorCode.CONFIG_ERROR,
                    f"配置中存在重复的虚拟机名称: {vm.name}",
                    details={"existing": seen[key], "duplicate": vm.name},
                )
            seen[key] = vm.name


def load_config(path: str | Path | None = None, *, require_exists: bool = False) -> AppConfig:
    config_path = resolve_config_path(path)
    if not config_path.exists():
        if require_exists:
            raise VMError(
                ErrorCode.CONFIG_ERROR,
                f"配置文件不存在: {config_path}",
                remediation="运行 vm-mcp init 生成初始配置。",
            )
        return AppConfig()

    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise VMError(
            ErrorCode.CONFIG_ERROR,
            f"无法读取配置文件: {config_path}: {exc}",
            remediation="检查 TOML 语法和文件权限。",
        ) from exc

    try:
        config = AppConfig.model_validate(raw)
    except ValidationError as exc:
        raise VMError(
            ErrorCode.CONFIG_ERROR,
            f"配置文件校验失败: {config_path}",
            details={"errors": exc.errors(include_url=False)},
        ) from exc

    config.validate_unique_names()
    return config


def _server_table(server: ServerConfig) -> tomlkit.items.Table:
    table = tomlkit.table()
    if server.state_dir:
        table["state_dir"] = server.state_dir
    table["default_command_timeout"] = server.default_command_timeout
    table["max_command_timeout"] = server.max_command_timeout
    table["command_output_limit"] = server.command_output_limit
    if server.search_paths:
        table["search_paths"] = server.search_paths
    table["vnc_host"] = server.vnc_host
    table["log_level"] = server.log_level
    if server.file_transfer_root:
        table["file_transfer_root"] = server.file_transfer_root
    table["max_transfer_bytes"] = server.max_transfer_bytes
    return table


def _vm_table(vm: VMConfig) -> tomlkit.items.Table:
    table = tomlkit.table()
    table["name"] = vm.name
    table["provider"] = vm.provider.value
    if vm.path:
        table["path"] = vm.path
    if vm.uuid:
        table["uuid"] = vm.uuid
    table["os"] = vm.os
    if vm.guest_user:
        table["guest_user"] = vm.guest_user
    if vm.credential:
        table["credential"] = vm.credential
    if vm.host:
        table["host"] = vm.host
    if vm.datacenter:
        table["datacenter"] = vm.datacenter
    if vm.cluster:
        table["cluster"] = vm.cluster
    console = tomlkit.table()
    if vm.console.vnc_port:
        console["vnc_port"] = vm.console.vnc_port
    console["vnc_address"] = vm.console.vnc_address
    console["display"] = vm.console.display
    console["transport"] = vm.console.transport
    table["console"] = console
    return table


def save_config(config: AppConfig, path: str | Path | None = None) -> Path:
    config_path = resolve_config_path(path)
    config_path.parent.mkdir(parents=True, exist_ok=True)

    doc = tomlkit.document()
    doc.add(tomlkit.comment("vm-mcp configuration"))
    doc["server"] = _server_table(config.server)

    vms = tomlkit.aot()
    for vm in config.vms:
        vms.append(_vm_table(vm))
    if config.vms:
        doc["vms"] = vms

    config_path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return config_path


def append_vms_to_config(
    vms: list[VMConfig], path: str | Path | None = None
) -> Path:
    """Append VM entries while preserving comments and existing layout where possible."""

    config_path = resolve_config_path(path)
    if not config_path.exists():
        return save_config(AppConfig(vms=vms), config_path)

    try:
        doc = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise VMError(
            ErrorCode.CONFIG_ERROR,
            f"无法解析现有配置: {config_path}: {exc}",
        ) from exc

    existing = doc.get("vms")
    if existing is None:
        aot = tomlkit.aot()
        for vm in vms:
            aot.append(_vm_table(vm))
        doc["vms"] = aot
    else:
        for vm in vms:
            existing.append(_vm_table(vm))

    config_path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return config_path


def config_path_display(path: str | Path | None = None) -> str:
    return str(resolve_config_path(path))
