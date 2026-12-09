import json

from mcp.types import ImageContent, TextContent


def _text(result) -> dict:
    for item in result:
        if isinstance(item, TextContent):
            return json.loads(item.text)
    raise AssertionError(f"no text content in {result!r}")


def _image(result) -> ImageContent:
    for item in result:
        if isinstance(item, ImageContent):
            return item
    raise AssertionError(f"no image content in {result!r}")


async def test_all_tools_registered(mcp_server):
    tools = await mcp_server.mcp.list_tools()
    names = {tool.name for tool in tools}
    assert names == {
        "lab_status",
        "vm_discover",
        "lab_reload",
        "console_observe",
        "console_action",
        "console_batch",
        "console_wait_for_change",
        "console_paste",
        "console_type_saved",
        "guest_command",
        "command_read",
        "command_wait",
        "command_cancel",
        "job_list",
        "guest_upload",
        "guest_download",
        "guest_list_dir",
        "vm_action",
        "vm_operation_read",
        "vm_operation_wait",
    }
    by_name = {tool.name: tool for tool in tools}
    assert by_name["lab_status"].annotations.readOnlyHint is True
    assert by_name["console_observe"].annotations.readOnlyHint is True
    assert by_name["console_action"].annotations.readOnlyHint is False
    assert by_name["vm_action"].annotations.destructiveHint is True
    assert by_name["vm_operation_read"].annotations.idempotentHint is True
    assert by_name["guest_upload"].annotations.readOnlyHint is False
    assert by_name["guest_list_dir"].annotations.readOnlyHint is True
    assert by_name["job_list"].annotations.readOnlyHint is True
    assert by_name["command_wait"].annotations.readOnlyHint is True
    assert by_name["vm_operation_wait"].annotations.readOnlyHint is True


async def test_audit_log_records_safe_metadata_only(mcp_server):
    await mcp_server.mcp.call_tool("console_observe", {"vm": "test"})
    service = mcp_server.get_service()
    record = service.audit.tail()[-1]
    assert record["tool"] == "console_observe"
    assert record["vm"] == "test"
    assert record["ok"] is True
    assert record["duration_ms"] >= 0

    await mcp_server.mcp.call_tool(
        "guest_command",
        {"vm": "test", "command": "echo secret-password", "wait_sec": 0},
    )
    records = service.audit.tail()
    dumped = json.dumps(records, ensure_ascii=False)
    assert "secret-password" not in dumped
    assert records[-1]["tool"] == "guest_command"
    assert records[-1]["command_length"] == len("echo secret-password")


async def test_lab_status_and_console_flow(mcp_server):
    status = _text(await mcp_server.mcp.call_tool("lab_status", {}))
    assert status["ok"] is True
    assert status["vms"][0]["name"] == "test"
    assert status["vms"][0]["runtime"]["running"] is True

    observed = await mcp_server.mcp.call_tool("console_observe", {"vm": "test"})
    assert _image(observed).mimeType == "image/png"
    meta = _text(observed)
    observation_id = meta["observation_id"]

    acted = await mcp_server.mcp.call_tool(
        "console_action",
        {
            "vm": "test",
            "observation_id": observation_id,
            "action": {"type": "move", "x": 5, "y": 6},
        },
    )
    acted_meta = _text(acted)
    assert acted_meta["ok"] is True
    assert acted_meta["observation_id"] != observation_id
    assert _image(acted).mimeType == "image/png"


async def test_error_payloads(mcp_server):
    missing = _text(
        await mcp_server.mcp.call_tool("console_observe", {"vm": "missing"})
    )
    assert missing["error"]["code"] == "VM_NOT_FOUND"

    bad_job = _text(await mcp_server.mcp.call_tool("command_read", {"job_id": "missing"}))
    assert bad_job["error"]["code"] == "JOB_NOT_FOUND"

    destructive = _text(
        await mcp_server.mcp.call_tool("vm_action", {"vm": "test", "action": "power_off"})
    )
    assert destructive["error"]["code"] == "CONFIRMATION_REQUIRED"


async def test_wait_tools_through_mcp(mcp_server):
    started = _text(
        await mcp_server.mcp.call_tool(
            "guest_command", {"vm": "test", "command": "echo hi", "wait_sec": 0}
        )
    )
    waited = _text(
        await mcp_server.mcp.call_tool(
            "command_wait", {"job_id": started["job_id"], "timeout_sec": 5}
        )
    )
    assert waited["state"] == "succeeded"

    operation = _text(
        await mcp_server.mcp.call_tool(
            "vm_action",
            {"vm": "test", "action": "snapshot_create", "snapshot_name": "snap2"},
        )
    )
    result = _text(
        await mcp_server.mcp.call_tool(
            "vm_operation_wait",
            {"operation_id": operation["operation_id"], "timeout_sec": 5},
        )
    )
    assert result["state"] == "succeeded"


async def test_vm_action_and_operation_tools(mcp_server):
    status = _text(
        await mcp_server.mcp.call_tool("vm_action", {"vm": "test", "action": "status"})
    )
    assert status["status"]["state"] == "running"

    started = _text(
        await mcp_server.mcp.call_tool(
            "vm_action",
            {"vm": "test", "action": "snapshot_create", "snapshot_name": "snap2"},
        )
    )
    assert started["operation_id"]

    operation = _text(
        await mcp_server.mcp.call_tool(
            "vm_operation_read", {"operation_id": started["operation_id"]}
        )
    )
    assert operation["action"] == "snapshot_create"
