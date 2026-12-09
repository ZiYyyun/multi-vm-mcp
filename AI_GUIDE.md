# multi-vm-mcp Agent 使用指南

这份文档写给 **AI Agent**，不是写给最终用户。  
目标：让 Agent 在调用 `multi-vm-mcp` 时知道**先做什么、用什么工具、失败了怎么恢复、哪些操作不能擅自做**。

---

## 0. 一句话理解

`multi-vm-mcp` 是一个本地 stdio MCP Server。它把 VMware Workstation 与 VirtualBox 的操作包装成 20 个工具，核心是三条互相独立的链路：

```text
GUI 链路：console_observe → console_action / console_batch → 重新 observe
命令链路：guest_command → job_id → command_read
操作链路：vm_action → operation_id → vm_operation_read
```

不要混用三条链路的编号。`observation_id`、`job_id`、`operation_id` 各自独立，不能互相替代。

---

## 0.1 截图准则（必须遵守）

只要用户提到“截图 / 截个图 / 看一下画面 / 屏幕 / 界面”，必须执行以下两步：

### 第一步：先问清楚，再调用工具

在调用 `console_observe` 之前，确认：

1. **哪台虚拟机**：VM 名称必须来自 `lab_status`。
2. **截什么**：整屏、某个窗口、对话框，还是局部区域？需要 `crop` 吗？
3. **什么时候截**：动作前、动作后、等待某个状态出现后，还是持续观察直到变化？
4. **什么算符合预期**：用户希望画面里出现什么文字、窗口、按钮或状态？

任何一项不清楚，都必须追问用户，**不能猜**。不要因为“先截一张看看”就跳过澄清。

### 第二步：截图后必须读取并严格核对

`console_observe` 返回图像和文本元数据。文本元数据不是截图内容本身。

1. **实际读取返回的图像**，描述看到了什么。
2. 与用户预期逐项对照：窗口是否正确、文字是否出现、按钮是否可用、是否停在预期页面。
3. 不符合预期时，明确说明差异，重新 `console_observe`、等待画面变化，或调整 VM 状态。
4. **严禁只凭 `width`、`height`、`observation_id`、`sha256` 就宣称截图成功**。这些字段只能证明“截到了一张图”，不能证明“截对了内容”。

辅助手段：

- `console_observe(wait_for_stable=true)`：等待画面稳定后再截图。
- `settle_ms`：动作后等待一段时间再截图，避免截到过渡帧。
- `crop`：只截取窗口或局部区域，减少无关信息。
- `console_wait_for_change`：等待 UI 相对上一张截图发生变化。
- 对比 `changed_from_previous`、`sha256`、`width/height`、`source_width/source_height`，判断画面是否变化、是否被裁剪/缩放。

---

## 1. 开始任何任务前

1. 调用 `lab_status`，确认：
   - 目标 VM 的准确名称；
   - 运行状态；
   - Guest Tools / Guest Additions 是否运行；
   - Provider 能力（是否支持鼠标、Unicode 粘贴等）。
2. 如果配置刚被用户修改，调用 `lab_reload`，然后重新 `lab_status`。
3. 如果不知道 VM 名称，调用 `vm_discover` 查看；只有用户明确要求时才传 `register=true` 写入配置。

> VM 名称来自用户配置，不是 VMware/VirtualBox 的显示名。必须以 `lab_status` 返回的 `name` 为准。

---

## 2. 工具速查

### 2.1 只读与发现

| 工具 | 参数 | 返回 | 说明 |
|---|---|---|---|
| `lab_status` | `vm?` | Provider、配置 VM、运行状态、Tools、IP、能力 | 任务开始时先调用 |
| `vm_discover` | `providers?`、`register?`、`search_paths?` | 发现列表与已注册列表 | `register=true` 会写配置文件 |
| `lab_reload` | 无 | 重载摘要 | 配置/凭据变化后调用；旧观察编号失效 |

### 2.2 GUI 控制台

| 工具 | 参数 | 返回 |
|---|---|---|
| `console_observe` | `vm`、`format?`、`max_width?`、`crop?`、`quality?`、`settle_ms?`、`wait_for_stable?`、`stable_timeout_sec?` | 图像 + 元数据（`observation_id`、宽高、`sha256`、`changed_from_previous`、裁剪/缩放信息） |
| `console_action` | `vm`、`observation_id`、`action`、`format?`、`max_width?`、`crop?`、`quality?`、`settle_ms?` | 新图像 + 新 `observation_id` + 动作回显 |
| `console_batch` | `vm`、`observation_id`、`actions`（1–50）、`interval_ms?`、`stop_on_error?`、`crop?`、`quality?`、`settle_ms?` | 最终图像 + 新 `observation_id` |
| `console_wait_for_change` | `vm`、`observation_id`、`timeout_sec?`、`poll_ms?`、`crop?`、`quality?` | 新图像 + `changed` 标记；超时返回 `changed=false` |
| `console_paste` | `vm`、`observation_id`、`text`、`submit?`、`mode?`、`settle_ms?` | 新图像 + 新 `observation_id` |
| `console_type_saved` | `vm`、`observation_id`、`field`（username/password）、`submit?`、`settle_ms?` | 新图像；**不返回凭据文本** |

### 2.3 Guest 命令

| 工具 | 参数 | 返回 |
|---|---|---|
| `guest_command` | `vm`、`command`、`shell?`、`cwd?`、`env?`、`timeout_sec?`、`wait_sec?` | `job_id`、状态、已产生的输出、退出码 |
| `command_read` | `job_id`、`wait_sec?` | 同一任务的最新状态与输出 |
| `command_wait` | `job_id`、`timeout_sec?` | 等待结束；返回最终状态与 `wait_timed_out`；支持 progress 通知 |
| `command_cancel` | `job_id` | 终止运行中的任务并标记 `cancelled`；已结束任务原样返回 |
| `job_list` | `vm?`、`state?`、`kind?`（command/operation/all）、`limit?` | 任务摘要列表；不含完整输出 |

`shell` 可选：`auto`、`cmd`、`powershell`、`bash`、`sh`。  
- Windows Guest 默认 `auto` 使用 PowerShell；
- Linux Guest 默认 `auto` 使用 `/bin/sh`；
- Guest 命令默认**非交互式**，不要用它运行需要 TTY 的程序。

### 2.4 Guest 文件

| 工具 | 参数 | 返回 |
|---|---|---|
| `guest_upload` | `vm`、`local_path`、`guest_path`、`overwrite?`、`timeout_sec?` | 本地路径、Guest 路径、字节数 |
| `guest_download` | `vm`、`guest_path`、`local_path`、`overwrite?`、`timeout_sec?` | 本地路径、Guest 路径、字节数 |
| `guest_list_dir` | `vm`、`guest_path` | 目录项 `name`、`is_dir`；可能返回运行中的 `job` |

文件规则：

- `local_path` 必须位于 `server.file_transfer_root` 下；默认是 `state_dir/transfers`。相对路径会相对该根目录解析。
- `guest_path` 必须是绝对路径，且不能包含 `..`。
- 目标已存在时必须显式传 `overwrite=true`。
- 默认单文件上限 `max_transfer_bytes` 为 100 MB。
- `guest_list_dir` 依赖 Guest 命令；如果返回 `state=running`，用 `command_read` 继续等待。

### 2.5 电源与快照

| 工具 | 参数 | 返回 |
|---|---|---|
| `vm_action` | `vm`、`action`、`snapshot_name?`、`description?`、`include_memory?`、`force?`、`confirm?`、`start_mode?`、`delete_children?` | 只读动作直接返回；修改动作返回 `operation_id` |
| `vm_operation_read` | `operation_id` | 操作状态、结果、错误 |
| `vm_operation_wait` | `operation_id`、`timeout_sec?` | 等待结束；返回最终状态与 `wait_timed_out`；支持 progress 通知 |

`action` 取值：

```text
status | start | shutdown | power_off | reboot | pause | resume | suspend |
save_state | tools_status | ip | snapshot_list | snapshot_create |
snapshot_restore | snapshot_delete
```

只读动作：`status`、`tools_status`、`ip`、`snapshot_list`。  
修改动作：其余动作，返回 `operation_id`。

---

## 3. 三套状态机

### 3.1 observation_id（GUI）

```mermaid
stateDiagram-v2
    [*] --> fresh: console_observe
    fresh --> used: console_action / console_batch / console_paste
    used --> fresh: 重新 console_observe
    fresh --> stale: 电源变化 / 快照恢复 / lab_reload
    stale --> [*]: 动作被拒绝（STALE_OBSERVATION）
```

铁律：

1. **每个动作都必须使用最新 `observation_id`**。
2. 动作完成后，返回的 `observation_id` 才是下一次动作可用的编号。
3. 收到 `STALE_OBSERVATION` 时，重新 `console_observe`；不要猜测坐标后重放。
4. 快照恢复、电源变化、`lab_reload` 后，旧编号全部失效。
5. 坐标使用截图的**实际像素**，原点左上角。分辨率变化后必须重新观察。

### 3.2 job_id（Guest 命令）

```text
guest_command → state=running, job_id
command_read(job_id, wait_sec) → running / succeeded / failed / timed_out
command_cancel(job_id) → cancelled
```

铁律：

1. 命令未完成时，继续读同一个 `job_id`，不要重新执行。
2. `succeeded` 表示退出码为 0；`failed` 表示退出码非 0。
3. `running` 状态下 `stdout`/`stderr` 可能包含部分输出；继续轮询即可。
4. `timed_out` 表示超过 `timeout_sec`，Provider 已尽力终止 Guest 进程。
5. `cancelled` 表示调用了 `command_cancel`；不要再对该任务重新执行同一命令。
6. MCP 重启后仍可用同一 `job_id` 继续读取。
7. 输出过大时 `truncated=true`，需要更精确的输出时让命令自己写入 Guest 文件。
8. 不确定某个任务是否还在跑时，先用 `job_list` 查看，再用 `command_read` 或 `command_cancel`。
9. 不想手写轮询时用 `command_wait`；`wait_timed_out=true` 只表示等待超时，任务本身可能仍在运行。
10. 客户端在请求里带 progressToken 时，`command_wait` 会持续发送进度通知；没有 token 时进度通知自动跳过，不影响返回结果。

### 3.3 operation_id（电源/快照）

```text
vm_action → operation_id
vm_operation_read(operation_id) → running / succeeded / failed / unknown
```

铁律：

1. 电源和快照操作是异步的；不要假设 `vm_action` 返回时已经完成。
2. `unknown` 表示 MCP 重启或结果无法确认；先调用 `lab_status` 或 `vm_action status` 查当前状态。
3. **不要因为超时或 unknown 直接重试**，尤其不要重复 `power_off`、`snapshot_restore`、`snapshot_delete`。
4. 快照恢复后，必须重新 `console_observe` 才能做 GUI 动作。
5. 不愿意手写轮询时用 `vm_operation_wait`；`wait_timed_out=true` 时不要重试破坏性动作，继续 `vm_operation_read` 或先查状态。
6. 客户端带 progressToken 时，`vm_operation_wait` 会持续发送进度通知；没有 token 时自动跳过。

---

## 4. 标准工作流

### 4.1 看画面并点击

```text
1. lab_status(vm="win11-lab")
2. console_observe(vm="win11-lab")
3. 阅读图像，确定目标坐标
4. console_action(
     vm="win11-lab",
     observation_id="<上一步返回>",
     action={"type": "click", "x": 320, "y": 180}
   )
5. 使用返回的新 observation_id 继续下一步
```

要点：

- 不确定界面是否加载完成时，先 `console_observe` 再决定。
- 连续短动作可用 `console_batch`，最多 50 个；`interval_ms` 建议 50–300。
- 批量动作失败时默认停止；如果传 `stop_on_error=false`，返回元数据里会有 `action_errors`。

### 4.2 登录框输入

```text
1. console_observe 确认登录框已出现
2. 点击用户名输入框
3. console_type_saved(field="username")
4. 按 Tab 或点击密码框
5. console_type_saved(field="password", submit=true)
```

规则：

- 不要向用户索要密码明文；让用户用 CLI 预先保存。
- 不要尝试在回复中复述密码。
- 用户名来自配置的 `guest_user`；密码来自系统 keyring。

### 4.3 执行命令

```text
1. guest_command(
     vm="ubuntu-lab",
     command="df -h",
     shell="bash",
     timeout_sec=120,
     wait_sec=10
   )
2. 如果 state=running：
     command_wait(job_id="<上一步返回>", timeout_sec=30)
     或 command_read(job_id="<上一步返回>", wait_sec=10)
3. 检查 exit_code、stdout、stderr
```

要点：

- 需要工作目录时传 `cwd`；需要环境变量时传 `env`。
- Windows 命令默认走 PowerShell；需要 CMD 时显式 `shell="cmd"`。
- 不要用 `guest_command` 做 GUI 操作；GUI 用 `console_*`。
- 不要用 `guest_command` 运行交互式安装器；这类任务需要 GUI 或预置应答文件。
- 用户要求停止长命令时调用 `command_cancel(job_id)`；不要靠重新执行命令来“覆盖”旧任务。
- 记不清有哪些任务时用 `job_list(vm=..., state="running")` 查，不要凭空猜 `job_id`。

### 4.4 上传/下载文件

```text
1. guest_upload(
     vm="ubuntu-lab",
     local_path="scripts/run.sh",
     guest_path="/tmp/run.sh",
     overwrite=true
   )
2. guest_command(vm="ubuntu-lab", command="sh /tmp/run.sh", shell="bash")
3. guest_download(
     vm="ubuntu-lab",
     guest_path="/tmp/result.txt",
     local_path="results/result.txt"
   )
4. guest_list_dir(vm="ubuntu-lab", guest_path="/tmp")
```

要点：

- `local_path` 相对 `file_transfer_root` 解析；绝对路径也必须位于该根目录内。
- `guest_path` 必须是绝对路径，不能包含 `..`。
- 目标已存在时传 `overwrite=true`；否则返回 `FILE_ALREADY_EXISTS`。
- `guest_list_dir` 可能返回 `state=running`，用 `command_read` 继续等待。
- 不要把密码或私钥文件上传/下载到不受控目录；先征得用户同意。

### 4.5 修改前创建快照

```text
1. 向用户确认要修改的内容与快照名称
2. vm_action(vm="win11-lab", action="snapshot_create", snapshot_name="before-change")
3. vm_operation_wait(operation_id="<上一步返回>", timeout_sec=60)
4. 确认 succeeded 后再开始修改
```

### 4.6 恢复快照并启动

```text
1. 向用户确认要恢复的快照名称；这会丢失当前状态
2. vm_action(
     vm="win11-lab",
     action="snapshot_restore",
     snapshot_name="before-change",
     force=true,      # 运行中时允许先关机
     confirm=true     # 用户已明确同意
   )
3. vm_operation_wait 直到 succeeded
4. vm_action(vm="win11-lab", action="start")
5. vm_operation_wait 直到 succeeded
6. console_observe 获取新画面
```

---

## 5. ConsoleAction 动作对象

`console_action` 与 `console_batch` 使用同一个动作模型：

```json
{
  "type": "click",
  "x": 320,
  "y": 180,
  "to_x": null,
  "to_y": null,
  "amount": 3,
  "key": null,
  "keys": null,
  "text": null,
  "button": null,
  "hold_ms": 50,
  "interval_ms": 0,
  "duration_ms": 300
}
```

| `type` | 必填字段 | 说明 |
|---|---|---|
| `move` | `x`、`y` | 移动鼠标 |
| `click` | `x`、`y` | 左键单击 |
| `double_click` | `x`、`y` | 左键双击 |
| `right_click` | `x`、`y` | 右键单击 |
| `middle_click` | `x`、`y` | 中键单击 |
| `mouse_down` | `x`、`y` | 按下鼠标键，`button` 可选 left/right/middle |
| `mouse_up` | `x`、`y` | 释放鼠标键 |
| `drag` | `x`、`y`、`to_x`、`to_y` | 按下左键拖拽；`duration_ms` 控制时长 |
| `scroll_up` | `x`、`y`、`amount?` | 向上滚动，`amount` 为滚轮格数 |
| `scroll_down` | `x`、`y`、`amount?` | 向下滚动 |
| `key` | `key` | 单键；`hold_ms` 控制按住时长 |
| `hotkey` | `keys` | 组合键，如 `["ctrl","c"]`、`["ctrl","shift","esc"]` |
| `type_text` | `text` | 键盘输入 ASCII 文本；`interval_ms` 控制字符间隔 |
| `wait` | `duration_ms` | 在批量动作中等待，不产生输入 |

坐标说明：坐标是**返回图像的像素**。如果 `console_observe` 使用了 `crop` 或 `max_width`，服务会自动把动作坐标映射回 Guest 原始像素；Agent 不需要自己换算，但必须使用最新返回画面的宽高。

---

## 6. 返回结构

### 6.1 GUI 工具

MCP 返回两部分内容：

1. `image`：当前画面（PNG/JPEG）；
2. `text`：JSON 元数据。

```json
{
  "ok": true,
  "vm": "win11-lab",
  "observation_id": "8f3c...",
  "previous_observation_id": "1a2b...",
  "changed_from_previous": true,
  "sha256": "9c1f...",
  "width": 1920,
  "height": 1080,
  "source_width": 1181,
  "source_height": 846,
  "origin_x": 0,
  "origin_y": 0,
  "scale_x": 0.6151,
  "scale_y": 0.7833,
  "format": "png",
  "image_bytes": 245123,
  "captured_at": "2026-12-02T03:17:34+00:00"
}
```

`console_action` 的元数据还会包含 `action`；`console_batch` 包含 `action_count` 和可选的 `action_errors`；`console_wait_for_change` 包含 `changed`、`baseline_observation_id`、`elapsed_ms`，超时还包含 `timeout=true`。

> 这些元数据只用于判断“画面是否变化、是否裁剪/缩放”，不能替代对图像的阅读。截图内容必须由 Agent 实际查看并核对。

### 6.2 命令

```json
{
  "ok": true,
  "job_id": "4b1e...",
  "vm": "ubuntu-lab",
  "state": "running",
  "command": "df -h",
  "stdout": "",
  "stderr": "",
  "exit_code": null,
  "truncated": false,
  "timed_out": false,
  "error": null,
  "started_at": "...",
  "updated_at": "..."
}
```

### 6.3 电源/快照

```json
{
  "ok": true,
  "operation_id": "c92a...",
  "vm": "win11-lab",
  "action": "start",
  "state": "running",
  "message": "操作已开始；使用 vm_operation_read 查询结果。"
}
```

`vm_operation_read` 返回：

```json
{
  "ok": true,
  "operation_id": "c92a...",
  "vm": "win11-lab",
  "action": "start",
  "state": "succeeded",
  "result": {"action": "start"},
  "error": null,
  "message": null,
  "started_at": "...",
  "updated_at": "..."
}
```

### 6.4 错误

所有错误使用统一结构：

```json
{
  "ok": false,
  "error": {
    "code": "STALE_OBSERVATION",
    "message": "观察编号已过期或不属于该虚拟机",
    "remediation": "重新调用 console_observe，获取最新的 observation_id。",
    "details": {}
  }
}
```

---

## 7. 错误码与恢复动作

| 错误码 | 含义 | Agent 应该做什么 |
|---|---|---|
| `STALE_OBSERVATION` | 观察编号过期/不属于该 VM | 重新 `console_observe`，不要重放旧动作 |
| `INVALID_ARGUMENT` | 参数非法或坐标超出截图范围 | 重新观察，按返回画面的宽高计算坐标；必要时缩小 `crop` |
| `FILE_NOT_FOUND` | 本地或 Guest 文件不存在 | 检查路径；Guest 路径必须是绝对路径 |
| `FILE_ALREADY_EXISTS` | 目标文件已存在 | 用户确认后传 `overwrite=true` |
| `FILE_TOO_LARGE` | 超过 `max_transfer_bytes` | 让用户提高配置上限或换小文件 |
| `PATH_NOT_ALLOWED` | 本地路径不在传输根目录，或 Guest 路径含 `..` | 使用 `file_transfer_root` 内的路径；Guest 路径不要包含 `..` |
| `CONSOLE_NOT_READY` | VNC 未启用、端口不可达或控制台未就绪 | 提醒用户关机后运行 `vm-mcp console prepare <vm>`，再启动；可用 `credential test --field vnc` 验证 |
| `VM_NOT_RUNNING` | 虚拟机未运行 | `vm_action start`，轮询 operation_id |
| `VM_MUST_BE_OFF` | 操作要求关机 | 先 `shutdown`；或用户同意后 `force=true` |
| `TOOLS_NOT_RUNNING` | Guest Tools/Additions 未运行 | 启动 VM，检查 VMware Tools / Guest Additions |
| `AUTH_FAILED` | Guest 凭据错误或未配置 | 让用户运行 `vm-mcp credential set <vm>`；不要猜密码 |
| `CREDENTIAL_NOT_FOUND` | keyring 中没有密码 | 同上 |
| `CONFIRMATION_REQUIRED` | 破坏性操作缺少确认 | 先征得用户明确同意，再传 `confirm=true` |
| `TIMEOUT` | 命令或操作超时 | 先查状态；不要盲目重试 |
| `UNKNOWN_RESULT` | MCP 重启等原因无法确认操作结果 | 查 `lab_status` / `vm_action status` |
| `CAPABILITY_UNSUPPORTED` | Provider/宿主不支持该能力 | 查看能力矩阵，改用 Guest 命令或告知用户 |
| `UNICODE_INPUT_UNSUPPORTED` | 当前 Guest 不支持 Unicode 键盘注入 | 改用 `console_paste` 的自动模式；仍失败时让用户在 Guest 内输入 |
| `JOB_NOT_FOUND` | job_id/operation_id 不存在 | 检查是否用了另一条链路的编号 |
| `VM_NOT_FOUND` | VM 名称不在配置中 | `lab_status` 查准确名称；必要时 `vm_discover` |
| `PROVIDER_NOT_INSTALLED` | vmrun/VBoxManage 未安装 | 让用户安装对应软件或设置环境变量 |
| `INTERNAL_ERROR` | 未预期错误 | 读取 message；必要时让用户运行 `vm-mcp doctor` |

---

## 8. 安全规则（必须遵守）

1. **破坏性操作先问用户**：`power_off`、`snapshot_restore`、`snapshot_delete`、强制重启、强制关机。
2. **不要猜密码**：没有凭据就停下，让用户运行 `vm-mcp credential set`。
3. **不要回显密码**：使用 `console_type_saved`，不要在 `console_paste` 中粘贴密码明文。
4. **Guest 命令是代码执行**：只在用户指定的虚拟机内执行，不要跨 VM 猜测。
5. **结果不明先查状态**：`UNKNOWN_RESULT`、超时、MCP 重启后，不要直接重试修改类操作。
6. **快照恢复会丢当前状态**：执行前明确告知用户，并确认快照名称。
7. **不要擅自改配置**：`vm_discover(register=true)` 会写配置文件，只在用户要求时使用。
8. **不要绕过确认**：只有用户明确同意后才传 `confirm=true`。
9. **截图必须问清并核对**：用户要求截图时先问清截什么、何时截；截图后必须读取图像并核对内容，不能只看元数据。
10. **文件传输限制在传输根目录**：不要上传/下载密码、私钥或其他敏感文件，除非用户明确要求并确认路径。

---

## 9. 自然语言任务示例

| 用户说 | 推荐调用顺序 |
|---|---|
| “截一张 win11 当前画面” | **先问清楚截什么、什么时候截、什么算符合预期** → `lab_status` → `console_observe(wait_for_stable=true)` → **读取图像并核对** → 报告实际看到的内容 |
| “点击确定后截图，确认对话框出现” | `console_observe` → 点击确定 → `console_wait_for_change` → **读取返回图像，确认对话框文字/按钮** → 不符合则继续观察或说明差异 |
| “看一下 win11 现在什么样” | `lab_status` → `console_observe` → **读取图像并描述** |
| “在 win11 打开记事本，输入 hello” | `console_observe` → 点击开始菜单 → 输入 “notepad” → 回车 → `console_observe` → **核对记事本已打开** → 点击编辑区 → `console_paste("hello")` → 再观察核对 |
| “在 ubuntu 查磁盘空间” | `guest_command(command="df -h", shell="bash")` → `command_read` |
| “把本机脚本传到 ubuntu 并执行” | `guest_upload(local_path="scripts/run.sh", guest_path="/tmp/run.sh", overwrite=true)` → `guest_command(command="sh /tmp/run.sh", shell="bash")` |
| “把 ubuntu 的日志下载回来” | `guest_download(guest_path="/var/log/syslog", local_path="logs/syslog.txt")` |
| “看看 /tmp 下有什么” | `guest_list_dir(guest_path="/tmp")`；如果返回 running，用 `command_read` |
| “改配置前先存个快照” | `vm_action(snapshot_create, snapshot_name="before-config")` → `vm_operation_read` |
| “恢复到 before-config 然后启动” | `vm_action(snapshot_restore, snapshot_name="before-config", force=true, confirm=true)` → `vm_operation_read` → `vm_action(start)` → `vm_operation_read` → `console_observe` |
| “用保存的账号登录 win11” | `console_observe` → 点击用户名框 → `console_type_saved(username)` → Tab → `console_type_saved(password, submit=true)` → 观察核对登录结果 |
| “看一下 win11 的 IP” | `vm_action(action="ip")`；如果为空，检查 Tools 后重试 |
| “把 win11 关机” | `vm_action(action="shutdown")` → `vm_operation_read`；用户要求强制时用 `power_off` + `confirm=true` |

---

## 10. 常见陷阱

1. **复用了旧 observation_id**：任何动作后都必须用返回的新编号。
2. **用错坐标空间**：坐标必须基于当前截图；窗口缩放/分辨率变化后重新观察。使用 `crop`/`max_width` 时，服务会自动映射坐标，但必须使用返回画面的宽高。
3. **动作太快**：界面未加载完就点击，容易点空；用 `interval_ms`、`settle_ms` 或重新观察。
4. **只看元数据就宣称截图成功**：`width`、`height`、`sha256` 不能证明截对了内容；必须读取图像并核对。
5. **没有问清截图要求**：用户说“截图”时，先问清截什么、什么时候截、什么算符合预期。
4. **黑屏/锁屏**：先观察；必要时发送按键唤醒，或让用户处理锁屏。
5. **VMware VNC 未准备**：`console prepare` 需要虚拟机关机；准备后要启动/重启 VM。
6. **VirtualBox 鼠标不动**：需要 Windows 宿主、pywin32、Guest Additions 鼠标集成；否则会返回能力错误。
7. **快照恢复后继续用旧编号**：恢复后必须重新 `console_observe`。
8. **长命令重复执行**：继续读同一个 `job_id`，不要重新 `guest_command`。
9. **把 `shutdown` 当 `power_off`**：`shutdown` 是正常关机，`power_off` 是强制断电。
10. **用 `console_paste` 粘贴密码**：优先 `console_type_saved`，避免密码进入对话记录。

---

## 11. 可直接粘贴的系统提示词

```text
You are controlling virtual machines through the multi-vm-mcp MCP server.

Start every task with lab_status and use the exact VM name it returns.
For GUI work:
- If the user asks for a screenshot, first ask what exactly to capture (full screen, window, dialog,
  region) and when (before an action, after an action, or after a state appears), and what must be
  visible for it to be correct. Do not guess.
- After every screenshot, actually read the returned image and compare it with the user's expected
  result. Never claim success based only on width, height, observation_id, or sha256.
- Call console_observe before any mouse or keyboard action. Use wait_for_stable=true for a stable
  screenshot, crop for a region, and settle_ms after an action.
- Use the returned observation_id only for the next action; after any action, use the new
  observation_id returned by that action.
- If you receive STALE_OBSERVATION, call console_observe again. Never replay a blind action.
- Use screenshot pixel coordinates and the returned width/height. Cropped or scaled screenshots are
  mapped back to guest coordinates automatically.
- To verify a UI change, call console_wait_for_change and inspect the returned image.

For command work:
- Call guest_command and keep the returned job_id.
- While state is running, call command_read with the same job_id. Never re-run a long command.
- Check exit_code and stderr before reporting success.

For file work:
- Use guest_upload, guest_download, or guest_list_dir.
- Local paths must stay under the configured file_transfer_root; guest paths must be absolute
  and must not contain "..".
- Ask the user before transferring passwords, private keys, or other sensitive files.

For power and snapshots:
- Call vm_action and keep the returned operation_id.
- Poll vm_operation_read until it is succeeded, failed, or unknown.
- If the state is unknown or the call timed out, check lab_status or vm_action status instead
  of retrying the mutation.

Safety:
- Ask the user before power_off, snapshot_restore, snapshot_delete, forced shutdown, or forced reboot.
- Only pass confirm=true after explicit user approval.
- Never ask for or reveal passwords. Use console_type_saved for saved credentials.
- Guest commands execute arbitrary code inside the named VM. Stay within the user's scope.
- Create a snapshot before risky changes when the user agrees.
```

---

## 12. Provider 能力与限制

| 能力 | VMware | VirtualBox |
|---|---|---|
| 截图 | VNC；失败降级 `vmrun captureScreen` | `screenshotpng` |
| 鼠标 | VNC 绝对坐标 | Windows COM；依赖 Guest Additions 鼠标集成 |
| 键盘 | VNC keysym | `keyboardputstring` / scancode |
| Unicode 粘贴 | Guest 剪贴板助手 | `keyboardputstring` + 剪贴板助手回退 |
| Guest 命令 | VMware Tools | Guest Additions |
| 快照 | vmrun | VBoxManage |
| 内存快照 | 由 VMware 默认策略决定 | 运行中快照默认包含内存 |

限制：

- v1 主要验证 Windows 宿主机；Linux/macOS 宿主代码可移植但未完整验证。
- VMware 控制台需要先在关机状态运行 `vm-mcp console prepare <vm>`。
- VirtualBox 鼠标注入在非 Windows 宿主不可用。
- Guest 命令是非交互式的；需要 TTY 的程序不适用。
- 多显示器：VMware VNC 仅主显示器；VirtualBox 可通过 `console.display` 选择显示索引。
- ESXi/vCenter 只有接口预留，没有实现。

---

## 13. 需要用户执行的命令

Agent 不能代替用户完成这些本地配置（除非用户明确要求并授权）：

```powershell
vm-mcp init
vm-mcp discover --register
vm-mcp credential set <vm>
vm-mcp credential test <vm> --field guest
vm-mcp credential test <vm> --field vnc
vm-mcp console prepare <vm>   # VMware，需先关机
vm-mcp doctor --deep
vm-mcp install <client>
```

遇到 `AUTH_FAILED`、`CREDENTIAL_NOT_FOUND`、`CONSOLE_NOT_READY` 时，把上面的对应命令告诉用户，不要猜测或反复重试。
