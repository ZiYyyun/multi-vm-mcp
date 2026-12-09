import asyncio

import pytest

from tests.fake_provider import tiny_png
from vm_mcp.errors import ErrorCode, VMError
from vm_mcp.models import ConsoleAction, Frame, ScreenshotCrop, TaskState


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


async def test_command_cancel_marks_job_cancelled(lab_service):
    provider = lab_service.provider("test")
    provider.hang = True
    started = await lab_service.guest_command("test", "sleep 30", wait_sec=0)
    job_id = started["job_id"]

    cancelled = await lab_service.command_cancel(job_id)
    assert cancelled["state"] == "cancelled"
    assert cancelled["cancelled"] is True
    assert len(provider.kills) == 1

    again = await lab_service.command_cancel(job_id)
    assert again["state"] == "cancelled"
    assert len(provider.kills) == 1

    read = await lab_service.command_read(job_id, wait_sec=0)
    assert read["state"] == "cancelled"


async def test_command_cancel_rejects_unknown_job(lab_service):
    with pytest.raises(VMError) as exc:
        await lab_service.command_cancel("missing")
    assert exc.value.code is ErrorCode.JOB_NOT_FOUND


async def test_job_list_filters(lab_service):
    await lab_service.guest_command("test", "echo one", wait_sec=5)

    listing = lab_service.job_list(vm="test")
    assert listing["ok"] is True
    assert len(listing["jobs"]) == 1
    assert listing["jobs"][0]["kind"] == "command"
    assert "echo one" in listing["jobs"][0]["command"]

    assert lab_service.job_list(state="cancelled")["jobs"] == []
    with pytest.raises(VMError):
        lab_service.job_list(state="bogus")


async def test_command_wait_returns_final_state(lab_service):
    started = await lab_service.guest_command("test", "echo hi", wait_sec=0)
    result = await lab_service.command_wait(started["job_id"], timeout_sec=5)
    assert result["state"] == "succeeded"
    assert result["wait_timed_out"] is False


async def test_command_wait_times_out(lab_service):
    provider = lab_service.provider("test")
    provider.hang = True
    started = await lab_service.guest_command("test", "sleep 30", wait_sec=0)

    result = await lab_service.command_wait(started["job_id"], timeout_sec=1)
    assert result["state"] == "running"
    assert result["wait_timed_out"] is True
    await lab_service.command_cancel(started["job_id"])


async def test_operation_wait_returns_final_state(lab_service):
    started = await lab_service.vm_action(
        "test", "snapshot_create", snapshot_name="snap2"
    )
    result = await lab_service.operation_wait(started["operation_id"], timeout_sec=5)
    assert result["state"] == "succeeded"
    assert result["result"]["name"] == "snap2"
    assert result["wait_timed_out"] is False


async def test_command_wait_reports_progress(lab_service):
    provider = lab_service.provider("test")
    provider.hang = True
    started = await lab_service.guest_command("test", "sleep 30", wait_sec=0)

    events: list[tuple[float, float | None]] = []

    async def report(value, total, message=None):
        events.append((value, total))

    result = await lab_service.command_wait(
        started["job_id"], timeout_sec=1, progress=report
    )
    assert result["wait_timed_out"] is True
    assert events[0] == (0, 1)
    assert events[-1] == (1, 1)
    await lab_service.command_cancel(started["job_id"])


async def test_operation_wait_reports_progress(lab_service):
    started = await lab_service.vm_action(
        "test", "snapshot_create", snapshot_name="snap2"
    )

    events: list[tuple[float, float | None]] = []

    async def report(value, total, message=None):
        events.append((value, total))

    result = await lab_service.operation_wait(
        started["operation_id"], timeout_sec=5, progress=report
    )
    assert result["state"] == "succeeded"
    assert events[0] == (0, 5)
    assert events[-1] == (5, 5)


async def test_guest_file_transfer(lab_service):
    root = lab_service.state_dir / "transfers"
    root.mkdir(parents=True, exist_ok=True)
    local = root / "upload.txt"
    local.write_text("hello", encoding="utf-8")

    uploaded = await lab_service.guest_upload("test", str(local), "/tmp/upload.txt")
    assert uploaded["ok"] is True
    assert uploaded["bytes"] == 5
    provider = lab_service.provider("test")
    assert provider.uploads[0][1] == "/tmp/upload.txt"

    downloaded = await lab_service.guest_download(
        "test", "/tmp/download.txt", "download.txt"
    )
    assert downloaded["ok"] is True
    assert (root / "download.txt").read_bytes() == b"downloaded"


async def test_file_transfer_paths_are_restricted(lab_service, tmp_path):
    root = lab_service.state_dir / "transfers"
    root.mkdir(parents=True, exist_ok=True)
    inside = root / "inside.txt"
    inside.write_text("x", encoding="utf-8")

    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(VMError) as exc:
        await lab_service.guest_upload("test", str(outside), "/tmp/x")
    assert exc.value.code is ErrorCode.PATH_NOT_ALLOWED

    with pytest.raises(VMError) as exc:
        await lab_service.guest_upload("test", str(inside), "/tmp/../etc/passwd")
    assert exc.value.code is ErrorCode.PATH_NOT_ALLOWED

    existing = root / "exists.txt"
    existing.write_text("old", encoding="utf-8")
    with pytest.raises(VMError) as exc:
        await lab_service.guest_download("test", "/tmp/x", "exists.txt")
    assert exc.value.code is ErrorCode.FILE_ALREADY_EXISTS


async def test_guest_list_dir(lab_service):
    result = await lab_service.guest_list_dir("test", "/tmp")
    assert result["ok"] is True
    assert result["entries"][0]["name"] == "hello"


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


async def test_observation_hash_and_crop(lab_service):
    first = await lab_service.observe("test")
    assert first.sha256
    assert first.changed is True

    second = await lab_service.observe("test")
    assert second.previous_id == first.id
    assert second.changed is False

    cropped = await lab_service.observe(
        "test", crop=ScreenshotCrop(x=10, y=10, width=40, height=20)
    )
    assert cropped.frame.width == 40
    assert cropped.frame.height == 20


async def test_action_bounds_check(lab_service):
    observation = await lab_service.observe("test")
    with pytest.raises(VMError) as exc:
        await lab_service.console_action(
            "test", observation.id, ConsoleAction(type="click", x=200, y=10)
        )
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


async def test_cropped_scaled_action_coordinates_are_mapped(lab_service):
    observation = await lab_service.observe(
        "test",
        crop=ScreenshotCrop(x=10, y=10, width=80, height=60),
        max_width=64,
    )
    assert observation.frame.width == 64
    assert observation.frame.height == 48
    await lab_service.console_action(
        "test", observation.id, ConsoleAction(type="move", x=5, y=5)
    )
    provider = lab_service.provider("test")
    assert provider.actions[-1].x == 16
    assert provider.actions[-1].y == 16


async def test_wait_for_stable_and_change(lab_service, monkeypatch):
    stable = await lab_service.observe(
        "test", wait_for_stable=True, stable_timeout_sec=2
    )
    assert stable.extra.get("stable") is True

    provider = lab_service.provider("test")
    calls = {"count": 0}

    async def changing(display: int = 0) -> Frame:
        calls["count"] += 1
        return Frame(
            data=tiny_png((calls["count"] % 2, 0, 0)),
            width=100,
            height=80,
        )

    monkeypatch.setattr(provider, "console_observe", changing)
    baseline = await lab_service.observe("test")
    changed = await lab_service.console_wait_for_change(
        "test", baseline.id, timeout_sec=2, poll_ms=100
    )
    assert changed.changed is True
    assert changed.extra["baseline_observation_id"] == baseline.id

    async def constant(display: int = 0) -> Frame:
        return Frame(data=tiny_png((7, 7, 7)), width=100, height=80)

    monkeypatch.setattr(provider, "console_observe", constant)
    baseline2 = await lab_service.observe("test")
    unchanged = await lab_service.console_wait_for_change(
        "test", baseline2.id, timeout_sec=1, poll_ms=100
    )
    assert unchanged.changed is False
    assert unchanged.extra.get("timeout") is True


async def test_reload_rebuilds_providers(lab_service):
    before = lab_service.provider("test")
    result = await lab_service.reload()
    after = lab_service.provider("test")
    assert result["vms_after"] == 1
    assert before is not after
