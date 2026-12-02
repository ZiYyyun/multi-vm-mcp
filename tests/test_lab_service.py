import asyncio

import pytest

from vm_mcp.errors import ErrorCode, VMError
from vm_mcp.models import ConsoleAction, TaskState


async def test_observe_action_and_stale_observation(lab_service):
    observation = await lab_service.observe("test")
    assert observation.frame.width == 100
    assert observation.frame.height == 80

    action = ConsoleAction(type="move", x=10, y=10)
    updated = await lab_service.console_action("test", observation.id, action)
    assert updated.id != observation.id
    assert updated.frame.width == 100

    provider = lab_service.provider("test")
    assert provider.actions == [action]

    with pytest.raises(VMError) as exc:
        await lab_service.console_action("test", observation.id, action)
    assert exc.value.code is ErrorCode.STALE_OBSERVATION


async def test_batch_continue_on_error_records_details(lab_service):
    observation = await lab_service.observe("test")
    result = await lab_service.console_batch(
        "test",
        observation.id,
        [
            ConsoleAction(type="move", x=-1, y=0),
            ConsoleAction(type="move", x=5, y=5),
        ],
        interval_ms=0,
        stop_on_error=False,
    )
    assert result.extra["action_errors"][0]["error"]["code"] == ErrorCode.INVALID_ARGUMENT.value
    provider = lab_service.provider("test")
    assert len(provider.actions) == 1


async def test_paste_and_saved_credentials(lab_service, monkeypatch):
    observation = await lab_service.observe("test")
    await lab_service.console_paste("test", observation.id, "hello", submit=True)
    provider = lab_service.provider("test")
    assert provider.pasted[-1] == "hello\n"

    monkeypatch.setattr(
        lab_service.credentials, "require_guest_password", lambda vm: "secret"
    )
    observation = await lab_service.observe("test")
    await lab_service.console_type_saved("test", observation.id, "password", submit=True)
    assert provider.pasted[-1] == "secret\n"


async def test_guest_command_job_roundtrip(lab_service):
    started = await lab_service.guest_command("test", "echo hi", wait_sec=0)
    assert started["state"] == TaskState.RUNNING.value
    job_id = started["job_id"]

    await asyncio.sleep(0.2)
    partial = await lab_service.command_read(job_id, wait_sec=0)
    assert partial["state"] == TaskState.RUNNING.value
    assert "partial" in partial["stdout"]

    final = await lab_service.command_read(job_id, wait_sec=3)
    assert final["state"] == TaskState.SUCCEEDED.value
    assert "hello" in final["stdout"]
    assert final["exit_code"] == 0


async def test_vm_action_read_only_and_operation(lab_service):
    status = await lab_service.vm_action("test", "status")
    assert status["status"]["running"] is True

    ip = await lab_service.vm_action("test", "ip")
    assert ip["ip"] == "192.0.2.10"

    snapshots = await lab_service.vm_action("test", "snapshot_list")
    assert snapshots["snapshots"][0]["name"] == "snap1"

    started = await lab_service.vm_action("test", "snapshot_create", snapshot_name="snap2")
    operation_id = started["operation_id"]
    for _ in range(40):
        operation = lab_service.operation_read(operation_id)
        if operation["state"] != TaskState.RUNNING.value:
            break
        await asyncio.sleep(0.05)
    assert operation["state"] == TaskState.SUCCEEDED.value
    assert operation["result"]["name"] == "snap2"


async def test_destructive_action_requires_confirmation(lab_service):
    with pytest.raises(VMError) as exc:
        await lab_service.vm_action("test", "power_off")
    assert exc.value.code is ErrorCode.CONFIRMATION_REQUIRED


async def test_frame_encoding(lab_service):
    observation = await lab_service.observe("test", fmt="jpeg", max_width=64)
    assert observation.frame.format == "jpeg"
    assert observation.frame.width == 64


async def test_reload_rebuilds_providers(lab_service):
    before = lab_service.provider("test")
    result = await lab_service.reload()
    after = lab_service.provider("test")
    assert result["vms_after"] == 1
    assert before is not after
