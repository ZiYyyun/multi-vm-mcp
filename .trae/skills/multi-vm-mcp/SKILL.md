---
name: multi-vm-mcp
description: Control local VMware and VirtualBox VMs via multi-vm-mcp, including console screenshots, mouse and keyboard actions, guest commands, power, and snapshots. Use for VM console GUI and guest automation.
---

# multi-vm-mcp Skill

Use the `multi-vm-mcp` MCP tools for local VMware Workstation and VirtualBox virtual machines. Start with `lab_status` to get the exact VM name and current state.

## Screenshot rules (mandatory)

1. **Clarify before capturing.** If the user asks for a screenshot, first ask:
   - Which VM?
   - What exactly should be captured: full screen, a window, a dialog, or a region?
   - When should it be captured: before an action, after an action, after a wait, or when a specific state appears?
   - What must be visible for the screenshot to count as correct?

   If any of these is ambiguous, ask before calling `console_observe`. Do not guess.

2. **Read and verify after capturing.** After `console_observe` returns an image, inspect the actual image content and compare it with the user's expected result. Report what is visible in the image. If it does not match the expectation, explain the mismatch and re-observe or adjust the VM state. Never claim the screenshot succeeded based only on metadata such as width, height, or `observation_id`.

3. **Use the verification helpers.** Prefer `console_observe` with `wait_for_stable=true` for stable screenshots. Use `crop` for a window or region, `settle_ms` to wait before capture, and `console_wait_for_change` to wait for a UI change. Check `changed_from_previous`, `sha256`, `width`, `height`, `source_width`, and `source_height` in the text metadata when comparing frames.

## Standard GUI loop

1. `lab_status` to confirm the VM is running and Tools are available.
2. `console_observe` with the right `crop`, `wait_for_stable`, and `settle_ms`.
3. Read the image and verify it matches the user's expected screen.
4. `console_action` or `console_batch` with the latest `observation_id`.
5. Read the returned image and verify the result before reporting success.
6. If the screen did not change as expected, use `console_wait_for_change` or re-observe; never blindly replay actions.

## Actions

- Mouse: `move`, `click`, `double_click`, `right_click`, `middle_click`, `mouse_down`, `mouse_up`, `drag`, `scroll_up`, `scroll_down`.
- Keyboard: `key` with optional `hold_ms`, `hotkey`, `type_text` with optional `interval_ms`.
- Waiting: `wait` with `duration_ms`.
- Coordinates are screenshot pixels. Cropped or scaled screenshots are mapped back to guest coordinates automatically; always use the latest returned frame dimensions.
- Every action invalidates the previous `observation_id`. Use the new one returned by the action.

## Commands and operations

- `guest_command` returns a `job_id`. Poll `command_read` with the same `job_id`; do not re-run long commands.
- `command_wait` blocks until the job ends or times out; check `wait_timed_out` before assuming completion. It reports MCP progress when the client sends a progress token.
- `command_cancel` stops a running guest command and marks it `cancelled`; never re-run a cancelled job to "replace" it.
- `job_list` lists command jobs and VM operations by VM, state, and kind when you do not have the id.
- `vm_action` returns an `operation_id` for power and snapshot changes. Poll `vm_operation_read`, or use `vm_operation_wait` for a bounded wait with progress notifications.
- `power_off`, `snapshot_restore`, and `snapshot_delete` require explicit user approval and `confirm=true`.
- Never reveal passwords. Use `console_type_saved` for saved credentials.

## Files

- `guest_upload` and `guest_download` move files between the host transfer root and the guest.
- `guest_list_dir` lists a guest directory. If it returns `state=running`, poll `command_read`.
- Local paths must stay under `server.file_transfer_root`; guest paths must be absolute and must not contain `..`.
- Ask before transferring passwords, private keys, or other sensitive files. Use `overwrite=true` only when the user agrees.

## Recovery

- `STALE_OBSERVATION`: call `console_observe` again.
- `CONSOLE_NOT_READY`: ask the user to power off and run `vm-mcp console prepare <vm>`, then start the VM.
- `VM_NOT_RUNNING`: start the VM and poll `vm_operation_read`.
- `AUTH_FAILED` or `CREDENTIAL_NOT_FOUND`: ask the user to run `vm-mcp credential set <vm>`.
- `CONFIRMATION_REQUIRED`: get explicit approval before passing `confirm=true`.
- `UNKNOWN_RESULT`: check `lab_status` or `vm_action status`; do not retry the mutation.

See `AI_GUIDE.md` at the repository root for the full tool and error reference.
