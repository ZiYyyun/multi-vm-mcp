"""Credential storage backed by the operating system keyring."""

from __future__ import annotations

import os
import re

import keyring
from keyring.errors import KeyringError

from .config import VMConfig
from .errors import ErrorCode, VMError

SERVICE_NAME = "vm-mcp"


def _env_name(vm_name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", vm_name.upper()).strip("_")


class CredentialStore:
    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        self.service_name = service_name

    # ------------------------------------------------------------------ guest
    def get_guest_password(self, vm: VMConfig) -> str | None:
        env_key = f"VM_MCP_{_env_name(vm.name)}_PASSWORD"
        if os.environ.get(env_key):
            return os.environ[env_key]

        try:
            return keyring.get_password(self.service_name, f"{vm.keyring_account}:guest")
        except KeyringError as exc:
            raise VMError(
                ErrorCode.KEYRING_UNAVAILABLE,
                f"无法访问系统凭据库: {exc}",
                remediation="确认系统凭据服务可用，或使用 VM_MCP_<VM>_PASSWORD 环境变量。",
            ) from exc

    def require_guest_password(self, vm: VMConfig) -> str:
        password = self.get_guest_password(vm)
        if not password:
            raise VMError(
                ErrorCode.CREDENTIAL_NOT_FOUND,
                f"虚拟机 {vm.name} 没有保存 Guest 登录密码",
                remediation=f"运行 vm-mcp credential set {vm.name} 保存密码。",
            )
        return password

    def set_guest_password(self, account: str, password: str) -> None:
        self._set(f"{account}:guest", password)

    # -------------------------------------------------------------------- vnc
    def get_vnc_password(self, vm: VMConfig) -> str | None:
        env_key = f"VM_MCP_{_env_name(vm.name)}_VNC_PASSWORD"
        if os.environ.get(env_key):
            return os.environ[env_key]

        try:
            return keyring.get_password(self.service_name, f"{vm.keyring_account}:vnc")
        except KeyringError as exc:
            raise VMError(
                ErrorCode.KEYRING_UNAVAILABLE,
                f"无法访问系统凭据库: {exc}",
            ) from exc

    def set_vnc_password(self, account: str, password: str) -> None:
        self._set(f"{account}:vnc", password)

    # ------------------------------------------------------------------ common
    def _set(self, account: str, password: str) -> None:
        try:
            keyring.set_password(self.service_name, account, password)
        except KeyringError as exc:
            raise VMError(
                ErrorCode.KEYRING_UNAVAILABLE,
                f"无法写入系统凭据库: {exc}",
                remediation="确认系统凭据服务可用后再试。",
            ) from exc

    def clear(self, account: str, field: str) -> None:
        try:
            keyring.delete_password(self.service_name, f"{account}:{field}")
        except keyring.errors.PasswordDeleteError:
            return
        except KeyringError as exc:
            raise VMError(
                ErrorCode.KEYRING_UNAVAILABLE,
                f"无法删除系统凭据: {exc}",
            ) from exc
