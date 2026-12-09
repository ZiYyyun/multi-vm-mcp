"""Structured error types shared by providers, services and tools."""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    VM_NOT_FOUND = "VM_NOT_FOUND"
    VM_ALREADY_EXISTS = "VM_ALREADY_EXISTS"
    CONFIG_ERROR = "CONFIG_ERROR"
    PROVIDER_NOT_INSTALLED = "PROVIDER_NOT_INSTALLED"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    VM_NOT_RUNNING = "VM_NOT_RUNNING"
    VM_MUST_BE_OFF = "VM_MUST_BE_OFF"
    CONSOLE_NOT_READY = "CONSOLE_NOT_READY"
    STALE_OBSERVATION = "STALE_OBSERVATION"
    CAPABILITY_UNSUPPORTED = "CAPABILITY_UNSUPPORTED"
    TOOLS_NOT_RUNNING = "TOOLS_NOT_RUNNING"
    AUTH_FAILED = "AUTH_FAILED"
    CREDENTIAL_NOT_FOUND = "CREDENTIAL_NOT_FOUND"
    KEYRING_UNAVAILABLE = "KEYRING_UNAVAILABLE"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    TIMEOUT = "TIMEOUT"
    UNKNOWN_RESULT = "UNKNOWN_RESULT"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    FILE_ALREADY_EXISTS = "FILE_ALREADY_EXISTS"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    PATH_NOT_ALLOWED = "PATH_NOT_ALLOWED"
    UNICODE_INPUT_UNSUPPORTED = "UNICODE_INPUT_UNSUPPORTED"
    NO_INTERACTIVE_SESSION = "NO_INTERACTIVE_SESSION"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class VMError(Exception):
    """An error that can be rendered safely to an MCP client."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        remediation: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.remediation = remediation
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code.value, "message": self.message}
        if self.remediation:
            error["remediation"] = self.remediation
        if self.details:
            error["details"] = self.details
        return {"ok": False, "error": error}

    def __str__(self) -> str:
        return f"{self.code.value}: {self.message}"
