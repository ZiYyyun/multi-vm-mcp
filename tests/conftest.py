"""Test fixtures."""

from __future__ import annotations

import pytest

from tests.fake_provider import FakeProvider
from vm_mcp.config import AppConfig, ServerConfig, VMConfig, save_config
from vm_mcp.models import ProviderKind
from vm_mcp.services.lab import LabService


def make_config(tmp_path, *, guest_user: str | None = "tester"):
    config_path = tmp_path / "config.toml"
    vm = VMConfig(
        name="test",
        provider=ProviderKind.VMWARE,
        path=str(tmp_path / "test.vmx"),
        os="linux",
        guest_user=guest_user,
    )
    save_config(
        AppConfig(
            server=ServerConfig(state_dir=str(tmp_path / "state")),
            vms=[vm],
        ),
        config_path,
    )
    return config_path


@pytest.fixture
def lab_service(tmp_path, monkeypatch):
    config_path = make_config(tmp_path)
    monkeypatch.setattr(
        "vm_mcp.services.lab.create_provider",
        lambda context: FakeProvider(context),
    )
    service = LabService(config_path)
    yield service
    service.tasks.close()


@pytest.fixture
def mcp_server(tmp_path, monkeypatch):
    from vm_mcp import server

    config_path = make_config(tmp_path)
    monkeypatch.setattr(
        "vm_mcp.services.lab.create_provider",
        lambda context: FakeProvider(context),
    )
    server._service = None
    server.configure(config_path)
    yield server
    if server._service is not None:
        server._service.tasks.close()
        server._service = None
