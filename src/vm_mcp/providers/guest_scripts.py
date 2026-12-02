"""Guest-side wrapper scripts used by both providers."""

from __future__ import annotations

import locale

from ..models import CommandSpec


def join_guest(directory: str, filename: str, os_type: str) -> str:
    separator = "\\" if os_type == "windows" else "/"
    return f"{directory.rstrip(separator)}{separator}{filename}"


def quote_shell(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def build_wrapper(
    spec: CommandSpec, os_type: str, out_path: str, err_path: str, exit_path: str
) -> tuple[str, bytes]:
    shell = spec.shell
    if shell == "auto":
        shell = "powershell" if os_type == "windows" else "bash"

    if shell == "powershell":
        lines = [
            '$ErrorActionPreference = "Continue"',
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
            "$OutputEncoding = [System.Text.Encoding]::UTF8",
        ]
        if spec.cwd:
            lines.append(f"Set-Location -LiteralPath {quote_shell(spec.cwd)}")
        for key, value in spec.env.items():
            lines.append(f"$env:{key} = {quote_shell(value)}")
        lines.extend(
            [
                f"{spec.command} 1> {quote_shell(out_path)} 2> {quote_shell(err_path)}",
                "if ($null -ne $LASTEXITCODE) { $code = $LASTEXITCODE } elseif ($?) { $code = 0 } else { $code = 1 }",
                f"Set-Content -LiteralPath {quote_shell(exit_path)} -Value $code -Encoding Ascii",
            ]
        )
        return "run.ps1", ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")

    if shell == "cmd" and os_type == "windows":
        command = " ".join(line.strip() for line in spec.command.splitlines() if line.strip())
        lines = ["@echo off", "chcp 65001 >nul"]
        if spec.cwd:
            lines.append(f'cd /d "{spec.cwd}" 2>nul')
        for key, value in spec.env.items():
            lines.append(f'set "{key}={value}"')
        lines.append(f'{command} 1> "{out_path}" 2> "{err_path}"')
        lines.append(f'> "{exit_path}" echo %ERRORLEVEL%')
        encoding = locale.getpreferredencoding(False) or "utf-8"
        return "run.cmd", ("\r\n".join(lines) + "\r\n").encode(encoding, errors="replace")

    lines = ["#!/bin/sh"]
    if spec.cwd:
        lines.append(
            f"cd {quote_shell(spec.cwd)} 2>/dev/null || {{ echo 127 > {quote_shell(exit_path)}; exit 127; }}"
        )
    for key, value in spec.env.items():
        lines.append(f"export {key}={quote_shell(value)}")
    lines.extend(
        [
            f"{spec.command} > {quote_shell(out_path)} 2> {quote_shell(err_path)}",
            f"echo $? > {quote_shell(exit_path)}",
        ]
    )
    return "run.sh", ("\n".join(lines) + "\n").encode("utf-8")
