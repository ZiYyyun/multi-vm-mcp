from pathlib import Path

from vm_mcp.console.vbox_keys import key_combo_scancodes, key_press_parts, key_scancodes
from vm_mcp.models import CommandSpec
from vm_mcp.providers.guest_scripts import build_wrapper
from vm_mcp.providers.vmware import _read_vmx_value, _set_vmx_values


def test_cmd_wrapper():
    spec = CommandSpec(
        command="echo ok",
        shell="cmd",
        cwd=r"C:\Temp",
        env={"A": "1"},
        os_type="windows",
    )
    name, data = build_wrapper(spec, "windows", r"C:\Temp\out.txt", r"C:\Temp\err.txt", r"C:\Temp\exit.txt")
    assert name == "run.cmd"
    assert b"echo ok" in data
    assert b"%ERRORLEVEL%" in data


def test_powershell_wrapper():
    spec = CommandSpec(command="Get-Date", shell="powershell", os_type="windows")
    name, data = build_wrapper(spec, "windows", "out", "err", "exit")
    assert name == "run.ps1"
    assert data.startswith(b"\xef\xbb\xbf")
    assert b"$LASTEXITCODE" in data


def test_auto_windows_uses_powershell_wrapper():
    spec = CommandSpec(command="Get-Date", shell="auto", os_type="windows")
    name, _ = build_wrapper(spec, "windows", "out", "err", "exit")
    assert name == "run.ps1"


def test_shell_wrapper():
    spec = CommandSpec(command="echo ok", shell="bash", cwd="/tmp", os_type="linux")
    name, data = build_wrapper(spec, "linux", "/tmp/out", "/tmp/err", "/tmp/exit")
    assert name == "run.sh"
    assert b"echo ok" in data
    assert b"echo $?" in data


def test_vbox_scancodes():
    assert key_combo_scancodes(["ctrl", "c"]) == ["1d", "2e", "ae", "9d"]
    assert key_scancodes("A") == ["2a", "1e", "9e", "aa"]
    assert key_scancodes("enter") == ["1c", "9c"]
    assert key_press_parts("a") == (["1e"], ["9e"])
    assert key_press_parts("A") == (["2a", "1e"], ["9e", "aa"])


def test_vmx_value_editing(tmp_path: Path):
    vmx = tmp_path / "test.vmx"
    vmx.write_text('.encoding = "UTF-8"\ndisplayName = "test"\n', encoding="utf-8")
    backup = _set_vmx_values(
        vmx,
        {
            "RemoteDisplay.vnc.enabled": "TRUE",
            "RemoteDisplay.vnc.port": "5901",
        },
    )
    assert backup is not None and backup.exists()
    assert _read_vmx_value(vmx, "RemoteDisplay.vnc.enabled", "") == "TRUE"
    assert _read_vmx_value(vmx, "RemoteDisplay.vnc.port", "") == "5901"
