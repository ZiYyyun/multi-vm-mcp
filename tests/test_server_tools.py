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
        "console_paste",
        "console_type_saved",
        "guest_command",
        "command_read",
        "vm_action",
        "vm_operation_read",
    }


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
