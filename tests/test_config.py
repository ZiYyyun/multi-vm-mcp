import pytest

from vm_mcp.config import (
    AppConfig,
    ConsoleConfig,
    ServerConfig,
    VMConfig,
    append_vms_to_config,
    default_config_path,
    default_state_dir,
    load_config,
    save_config,
)
from vm_mcp.errors import ErrorCode, VMError
from vm_mcp.models import ProviderKind


def _vms(tmp_path):
    return [
        VMConfig(
            name="win",
            provider=ProviderKind.VMWARE,
            path=str(tmp_path / "win.vmx"),
            os="windows",
            guest_user="Administrator",
            console=ConsoleConfig(vnc_port=5901),
        ),
        VMConfig(
            name="linux",
            provider=ProviderKind.VIRTUALBOX,
            uuid="1234",
            os="linux",
        ),
    ]


def test_save_and_load_roundtrip(tmp_path):
    config_path = tmp_path / "config.toml"
    save_config(
        AppConfig(
            server=ServerConfig(state_dir=str(tmp_path / "state")),
            vms=_vms(tmp_path),
        ),
        config_path,
    )
    loaded = load_config(config_path)
    assert [vm.name for vm in loaded.vms] == ["win", "linux"]
    assert loaded.vms[0].console.vnc_port == 5901
    assert loaded.vms[1].provider is ProviderKind.VIRTUALBOX


def test_duplicate_names_rejected(tmp_path):
    config_path = tmp_path / "config.toml"
    vm = VMConfig(
        name="same",
        provider=ProviderKind.VIRTUALBOX,
        uuid="1",
    )
    save_config(AppConfig(vms=[vm, vm.model_copy()]), config_path)
    with pytest.raises(VMError) as exc:
        load_config(config_path)
    assert exc.value.code is ErrorCode.CONFIG_ERROR


def test_vmware_requires_vmx(tmp_path):
    with pytest.raises(ValueError):
        VMConfig(name="bad", provider=ProviderKind.VMWARE, path=str(tmp_path / "bad.vmdk"))


def test_virtualbox_requires_identifier():
    with pytest.raises(ValueError):
        VMConfig(name="bad", provider=ProviderKind.VIRTUALBOX)


def test_default_paths_are_separate_from_reference_app():
    assert "vmboxs-mcp" in str(default_config_path())
    assert "vmboxs-mcp" in str(default_state_dir())


def test_missing_config_is_empty_and_optional(tmp_path):
    config = load_config(tmp_path / "missing.toml")
    assert config.vms == []
    with pytest.raises(VMError):
        load_config(tmp_path / "missing.toml", require_exists=True)


def test_find_vm_is_case_insensitive(tmp_path):
    config = AppConfig(vms=[VMConfig(name="Win11", provider=ProviderKind.VIRTUALBOX, uuid="1")])
    assert config.find_vm("win11") is not None
    assert config.vm("WIN11").name == "Win11"


def test_append_vms_preserves_comments(tmp_path):
    config_path = tmp_path / "config.toml"
    config_path.write_text('# keep me\n[server]\nlog_level = "INFO"\n', encoding="utf-8")
    append_vms_to_config(
        [VMConfig(name="new", provider=ProviderKind.VIRTUALBOX, uuid="1")],
        config_path,
    )
    text = config_path.read_text(encoding="utf-8")
    assert "# keep me" in text
    loaded = load_config(config_path)
    assert loaded.vms[0].name == "new"
