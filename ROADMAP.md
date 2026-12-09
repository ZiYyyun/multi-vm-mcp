# multi-vm-mcp 后续升级规划

> 本文是 v0.1 之后的主线开发路线图与验收契约。  
> 原则：**主线功能优先、真机验证优先、接口向后兼容、安全边界不放松。**

---

## 1. 当前基线

### 1.1 已交付

| 模块 | 状态 |
|---|---|
| 16 个 MCP 工具 | 已完成 |
| VMware Provider（vmrun + VNC） | 已完成 |
| VirtualBox Provider（VBoxManage + COM） | 已完成 |
| 观察编号 / 批量动作 / 粘贴 / 保存凭据输入 | 已完成 |
| Guest 命令异步任务与 SQLite 持久化 | 已完成 |
| 电源 / 快照 / Tools / IP | 已完成 |
| TOML 配置 + CLI + 系统 keyring | 已完成 |
| 单元测试 | 63 项通过 |
| README / AI_GUIDE / MIT License | 已完成 |

### 1.2 已验证范围

- VMware Workstation：VNC 截图、鼠标移动、批量动作、过期观察拒绝、快照列表已在 CentOS 8 虚拟机验证。
- VMware Guest 命令：命令构造与错误路径已测试，**尚未用真实 Guest 密码做端到端执行**。
- VirtualBox：Provider/命令构造/键盘映射/单元测试通过，**尚未在运行中的 VBox 虚拟机做鼠标、键盘、Guest 命令实测**。
- 电源、快照创建/恢复/删除：**未在真实虚拟机执行**，避免改动用户环境。

### 1.3 当前版本的主要短板

1. 双 Provider 的真机覆盖不足，VirtualBox 是最大不确定性。
2. Guest 操作已有命令与文件上传/下载/目录浏览，仍缺进程管理。
3. 控制台每次动作新建 VNC 连接，全局 VNC 锁会串行化所有 VM。
4. 等待辅助已补齐，并能在客户端请求 progress 时上报进度；仍缺 MCP 协议级 cancellation。
5. 工具返回是文本 JSON，没有 MCP 结构化输出；工具注解与进度通知已补。
6. 没有审计日志、没有 `doctor --deep`、没有 `credential test`。
7. 没有 CI、没有 PyPI/可执行包分发、没有 CHANGELOG。
8. ESXi/vCenter 只有接口预留。

### 1.4 v0.2 当前进展

已完成：

- 20 个工具的 MCP Tool Annotations。
- 截图/GUI 深度优化：crop、缩放、JPEG 质量、settle_ms、wait_for_stable、sha256/变化标记、console_wait_for_change；新增 mouse_down/up、wait、key hold_ms、type_text interval_ms 与坐标越界检查。
- 审计日志 `audit.jsonl`，只记录安全元数据，不记录命令文本/密码。
- Guest 命令运行中部分输出、VMware PID 追踪、`cancelled` 状态定义。
- VNC 按 VM 独立锁与连接重试，不再全局串行化。
- `doctor --deep` 与 `credential test`。
- GitHub Actions CI（Windows/Linux + wheel 构建）与 `scripts/live_check.py`。
- Guest 文件传输提前落地：`guest_upload`、`guest_download`、`guest_list_dir`；本地路径限制在 `file_transfer_root`，Guest 路径必须绝对且拒绝 `..`，支持覆盖策略与大小上限。
- Guest 任务控制提前落地：`command_cancel` 终止运行中任务并标记 `cancelled`；`job_list` 按 VM/状态/类型列出任务与操作。
- 等待辅助提前落地：`command_wait`、`vm_operation_wait`，与已有 `console_wait_for_change` 组成统一的等待能力。
- MCP progress notification 提前落地：两个 wait 工具在客户端带 progressToken 时持续上报等待进度。

待完成：

- Windows/Linux Guest 的完整真机矩阵（VirtualBox 优先）。
- VMware Guest 命令的真实执行验证。
- MCP 结构化输出。
- MCP 协议级 cancellation（任务级取消已由 `command_cancel` 完成）。

---

## 2. 主线能力定义

后续开发只围绕以下五条主线，避免功能发散：

| 主线 | 内容 | 不包含 |
|---|---|---|
| **M1 多后端 VM 生命周期** | 发现、状态、电源、快照、Provider 能力探测 | 创建/克隆 VM（后续单独评估） |
| **M2 控制台控制** | 截图、鼠标键盘、批量动作、Unicode 粘贴、稳定性等待 | OCR、图像识别、远程桌面协议 |
| **M3 Guest 操作** | 命令、文件传输、目录、进程、长任务 | 交互式 TTY、GUI 自动化框架 |
| **M4 Agent 契约** | 结构化输出、工具注解、错误码、资源/提示词、进度与取消 | 自研 Agent 框架 |
| **M5 配置与运维** | 初始化向导、凭据测试、深度诊断、审计、CI、分发 | 多用户 RBAC、云托管 |

---

## 3. 差距清单

| 领域 | v0.1 现状 | 目标 | 优先级 | 版本 |
|---|---|---|---|---|
| VMware 真机 | 部分验证 | 完整 live 测试矩阵 | P0 | v0.2 |
| VirtualBox 真机 | 未实测 | 完整 live 测试矩阵 | P0 | v0.2 |
| Guest 命令健壮性 | 已完成基础异步任务 | 部分输出、可靠终止、编码/退出码加固 | P0 | v0.2 |
| 控制台会话 | 每动作新建 VNC，全局锁 | 每 VM 持久会话、重连、按 VM 锁 | P0 | v0.2 |
| Agent 契约 | 文本 JSON | 结构化输出 + 工具注解 + 错误码文档 | P0 | v0.2 |
| 诊断 | `doctor` 基础版 | `doctor --deep`、`credential test` | P0 | v0.2 |
| CI | 无 | Windows/Linux 单元测试 + 打包检查 | P0 | v0.2 |
| 文件传输 | upload/download/list 已完成（提前落地） | mkdir/delete 与传输进度 | P1 | v0.2 部分 / v0.3 剩余 |
| 进程管理 | 仅内部 kill | list/kill 工具 | P1 | v0.3 |
| 快照生命周期 | 基础 CRUD | 树、当前标记、恢复并启动、预检 | P1 | v0.3 |
| 等待辅助 | command_wait / vm_operation_wait / console_wait_for_change 已完成（含 progress） | — | P1 | v0.2 完成 |
| 进度/取消 | progress notification 与 command_cancel 已完成 | MCP 协议级 cancellation | P1 | v0.3 部分完成 |
| MCP 资源/提示词 | 无 | VM 列表、状态、任务、常用流程提示词 | P1 | v0.3 |
| 审计日志 | 仅普通日志 | 工具调用审计 + 脱敏 | P1 | v0.3 |
| 初始化向导 | 手动编辑配置 | `vm-mcp setup` 交互式向导 | P1 | v0.3 |
| 多显示器 | 仅 VBox display 索引 | VMware 多显示器、显示选择 | P2 | v0.4 |
| ESXi/vCenter | 接口预留 | 基础 Provider（发现/状态/电源/快照/控制台） | P2 | v0.4 |
| 分发 | 源码安装 | PyPI + `uvx` + 可选 PyInstaller | P2 | v0.4 |
| 英文文档 | 中文 README/AI_GUIDE | 英文 README + 文档站点 | P2 | v0.4 |
| 稳定 API | 0.1 | 接口冻结、兼容承诺、迁移指南 | P2 | v1.0 |

---

## 4. 版本路线图

```mermaid
flowchart LR
    V01["v0.1<br/>基础可用"] --> V02["v0.2<br/>可信赖的主线"]
    V02 --> V03["v0.3<br/>Agent 原生体验"]
    V03 --> V04["v0.4<br/>多后端与分发"]
    V04 --> V10["v1.0<br/>稳定版"]
```

### v0.2 — 可信赖的主线

**目标：把现有工具在 VMware 与 VirtualBox 上都做扎实，并让 Agent 更容易正确调用。**

范围：

1. **双 Provider 真机认证**
   - VMware：Windows Guest + Linux Guest。
   - VirtualBox：Windows Guest + Linux Guest。
   - 每个 Provider 验证：发现、状态、截图、鼠标、键盘、命令、电源、快照。
   - 记录每个能力的真实结果与限制，更新能力矩阵。
2. **Guest 命令加固**
   - 运行中读取部分输出。
   - 可靠记录 Guest 进程 PID，超时/取消时优先按 PID 终止。
   - Windows 输出编码、PowerShell 退出码、Linux `$?` 的边界测试。
   - 任务状态增加 `cancelled`。
3. **控制台会话可靠性**
   - 每 VM 独立 VNC 会话，去掉全局 VNC 锁。
   - 断线重连与退避；连接失败后明确要求重新 observe。
   - 增加“画面稳定”等待：连续两帧哈希一致或达到超时。
4. **Agent 契约**
   - 所有工具增加 MCP Tool Annotations：只读、破坏性、幂等、开放世界。
   - 主要返回改为 Pydantic 结构化输出，同时保留文本 JSON 兼容。
   - 统一错误码文档与稳定错误结构。
5. **诊断与凭据**
   - `vm-mcp doctor --deep`：检查二进制、版本、VNC 端口、Tools、keyring、状态目录、权限。
   - `vm-mcp credential test <vm>`：验证 Guest 凭据与 VNC 密码。
6. **CI**
   - GitHub Actions：Windows + Linux 跑 ruff / pytest / build。
   - Live 测试通过环境变量启用，不在默认 CI 中执行。

验收：

- 四类 Guest 的 live 矩阵全部通过，或明确记录不可用原因。
- 20 个工具在 MCP Inspector 中显示注解与结构化输出。
- `doctor --deep` 能定位常见配置问题。
- 默认 CI 全绿；单元测试覆盖新增状态与错误路径。
- 现有工具名称、参数、错误码保持不变。

---

### v0.3 — Agent 原生体验

**目标：减少 Agent 的轮询和猜测，让“文件 + 进程 + 快照 + 等待”成为完整工作流。**

范围：

1. **Guest 文件与进程**
   - `guest_upload` / `guest_download` / `guest_list_dir` 已在 v0.2 提前完成。
   - 补齐 `guest_mkdir`、`guest_delete`。
   - `guest_process_list`、`guest_process_kill`。
   - 传输进度回报。
2. **快照生命周期**
   - 快照树、父节点、当前快照标记。
   - VMware 快照描述：评估 VIX/COM 方案，至少返回“Provider 不支持”的明确能力。
   - `snapshot_restore_and_start` 或 `vm_action(snapshot_restore, start_after=true)`。
   - 恢复前预检：VM 状态、磁盘空间、快照是否存在。
   - VirtualBox `delete_children` 语义明确化。
3. **等待辅助（v0.2 已提前完成）**
   - `vm_operation_wait(operation_id, timeout_sec)` 已完成。
   - `command_wait(job_id, timeout_sec)` 已完成。
   - `console_wait_for_change(observation_id, timeout_sec)` 已完成。
   - 保留现有 `*_read`，wait 为新增能力，不破坏旧流程。
4. **MCP 体验**
   - 长操作发送 progress notification：已在 `command_wait` / `vm_operation_wait` 完成。
   - MCP 协议级 cancellation：任务级取消已由 `command_cancel` 完成，协议级取消仍待实现。
   - MCP Resources：`vm://list`、`vm://status`、`vm://jobs`、`vm://snapshots`。
   - MCP Prompts：GUI 操作、命令排错、快照恢复、登录流程。
5. **审计与初始化**
   - JSONL 审计日志：时间、工具、VM、动作、耗时、结果、错误码；不记录密码。
   - `vm-mcp setup` 交互式向导：检测 Provider → 发现 VM → 选择 → 填 guest_user → 保存凭据 → 准备控制台 → 安装客户端。
   - `vm-mcp config validate` / `config show`。
6. **控制台增强**
   - `console_batch` 返回逐动作结果。
   - 可选返回中间截图（`capture_each`）。
   - HiDPI/缩放元数据；坐标始终以截图实际像素为准。
   - VMware 多显示器评估。

验收：

- 文件上传/下载在两种 Provider 的 Windows/Linux Guest 上通过。
- 快照树与恢复并启动通过。
- Agent 不再需要手写轮询循环即可完成长任务。
- 审计日志覆盖全部 20 个工具，且不出现凭据。
- `setup` 能在 5 个步骤内完成一台 VM 的配置。

---

### v0.4 — 多后端与分发

**目标：扩展到 ESXi/vCenter，并把安装、发布、文档做到可公开使用。**

范围：

1. **ESXi / vCenter Provider**
   - `pyvmomi` 连接、证书校验选项、凭据管理。
   - 发现、状态、电源、快照。
   - 控制台：优先 VNC，WebMKS 作为后续。
   - Guest 命令：VMware Tools。
   - 能力矩阵与错误码对齐。
2. **批量操作**
   - 对多台 VM 执行同一种只读检查（状态/Tools/IP）。
   - 批量电源/快照需要逐台确认或显式 `confirm=true`。
3. **分发**
   - PyPI 发布；`uvx multi-vm-mcp`。
   - GitHub Releases：wheel + 可选 PyInstaller Windows x64 便携包。
   - `CHANGELOG.md`、`CONTRIBUTING.md`、`SECURITY.md`。
4. **文档**
   - 英文 README。
   - Provider 配置示例：VMware、VirtualBox、ESXi。
   - 故障排查手册与 live 测试说明。
5. **性能与稳定性**
   - 10 台 VM 状态查询并行基准。
   - 控制台动作延迟基准。
   - VNC 会话复用率与内存占用。

验收：

- ESXi 基础能力在至少一个实验环境通过。
- PyPI 安装与 `uvx` 启动可用。
- 发布包包含 LICENSE、README、AI_GUIDE、CHANGELOG。
- 性能基准写入文档。

---

### v1.0 — 稳定版

**目标：接口冻结、兼容承诺、可维护的长期版本。**

范围：

- 工具名称、参数、错误码进入稳定契约；破坏性变更走主版本。
- 配置 schema 版本化与迁移工具。
- SQLite schema 版本化与自动迁移。
- 完整 live 测试矩阵与发布前检查清单。
- 安全审查：命令注入、路径穿越、凭据泄漏、VNC 暴露面。
- 兼容性矩阵：Windows/Linux 宿主、VMware/VirtualBox/ESXi、Windows/Linux Guest。
- 迁移指南与升级说明。

验收：

- 所有 P0/P1 工作包关闭。
- 发布检查清单全部通过。
- 至少有 2 个独立环境完成 live 验证。

---

## 5. 详细工作包

### WP-01 双 Provider 真机认证（P0）

任务：

- 定义 live 测试矩阵与环境变量。
- 为 VMware/VirtualBox 各准备 Windows 与 Linux Guest。
- 自动执行：发现 → 状态 → 截图 → 鼠标 → 键盘 → 粘贴 → 命令 → 电源 → 快照。
- 记录每项结果：通过 / 受限 / 不支持，并更新能力矩阵。
- 发现的问题进入缺陷修复，不绕过。

验收：

- 测试报告包含 Provider 版本、Guest OS、Tools 版本、每项结果。
- VirtualBox 鼠标绝对坐标、Guest 命令、Unicode 粘贴至少各有一条真机证据。
- VMware Guest 命令至少有一条真实执行证据。

风险：

- VirtualBox COM/版本差异。
- Guest Additions 未安装或鼠标集成未启用。
- VMware VNC 需要关机准备。

---

### WP-02 Guest 操作加固（P0/P1）

任务：

- 部分输出：轮询时读取已写入的 stdout/stderr。
- PID 追踪与终止：VMware 从 `listProcessesInGuest` 匹配，VBox 从 `guestcontrol start` 返回 PID。
- 编码：Windows OEM/UTF-8、PowerShell UTF-8、Linux UTF-8 的测试样本。
- 文件传输：upload/download/list 已完成；mkdir/delete 待补。
- 进程管理：list/kill。
- 大小限制、覆盖策略、路径校验、错误码。

验收：

- 10 MB 文件双向传输成功。
- 超时任务能被终止并返回 `timed_out`。
- 非 UTF-8 输出不崩溃、不丢关键错误。
- 路径穿越与非法路径被拒绝。

---

### WP-03 控制台可靠性（P0/P1）

任务：

- 每 VM 持久 VNC 会话与按 VM 锁。
- 断线重连、退避、会话失效提示。
- 画面稳定等待与变化检测。
- 批量动作逐动作结果。
- HiDPI 元数据。
- 多显示器评估（VMware 优先）。

验收：

- 两个 VM 并发 observe 不互相阻塞。
- VNC 断开后能自动重连或明确失败。
- 批量 50 动作在真实界面可用。
- 画面变化等待能减少 Agent 盲目轮询。

---

### WP-04 电源与快照生命周期（P1）

任务：

- 快照树、父节点、当前标记。
- 恢复并启动。
- 恢复前预检。
- VirtualBox `delete_children` 语义。
- 操作幂等键与重复执行保护。
- 未知结果恢复流程。

验收：

- 快照恢复后无需手动 start。
- 同一 operation 重复提交不会重复执行破坏性动作。
- VMware 快照描述能力有明确结论。

---

### WP-05 Agent 契约（P0/P1）

任务：

- Tool annotations。
- Pydantic 结构化输出。
- 错误码文档与稳定结构。
- Progress notification。
- Cancellation。
- MCP Resources / Prompts。
- 等待辅助工具。

验收：

- MCP Inspector 能看到注解、结构化输出、progress。
- 取消长任务后状态为 `cancelled`。
- 资源可列出 VM、状态、任务、快照。
- 旧客户端仍能读取文本 JSON。

---

### WP-06 配置、诊断与审计（P0/P1）

任务：

- `doctor --deep`。
- `credential test`。
- `config validate/show`。
- `setup` 向导。
- 审计 JSONL 与脱敏。
- 状态目录权限检查与修复建议。

验收：

- 常见错误（VNC 未开、Tools 未跑、密码错、目录不可写）能定位到具体原因。
- 审计日志不包含密码、VNC 密码、完整敏感命令。
- `setup` 可从零完成一台 VM 配置。

---

### WP-07 测试与 CI（P0）

任务：

- GitHub Actions：Windows/Linux、ruff、pytest、build。
- FakeProvider 覆盖新增工具。
- Provider 命令构造测试。
- 失败注入：超时、认证失败、VNC 断开、进程不存在。
- Live 测试脚本与报告模板。
- 覆盖率目标与门槛。

验收：

- 默认 CI 全绿。
- 新增功能必须有测试。
- Live 测试可一键运行并输出报告。

---

### WP-08 分发与文档（P2）

任务：

- PyPI 包名与版本策略。
- `uvx` 启动说明。
- PyInstaller Windows 便携包。
- 英文 README。
- CHANGELOG / CONTRIBUTING / SECURITY。
- 文档站点或 docs/ 目录。

验收：

- 新用户按 README 可在 10 分钟内完成安装与首台 VM 配置。
- 发布包可离线运行（除 Provider 本身）。

---

### WP-09 ESXi/vCenter（P2）

任务：

- Provider 接口对齐。
- pyvmomi 连接与凭据。
- 发现、状态、电源、快照。
- 控制台：VNC/WebMKS 评估。
- Guest 命令：VMware Tools。
- 测试与文档。

验收：

- 至少一个 ESXi 实验环境完成基础能力验证。
- 不影响 VMware Workstation/VirtualBox Provider。

---

## 6. 优先级与依赖

```mermaid
flowchart TD
    WP01["WP-01 双 Provider 真机认证"] --> WP02["WP-02 Guest 操作加固"]
    WP01 --> WP03["WP-03 控制台可靠性"]
    WP01 --> WP07["WP-07 测试与 CI"]
    WP02 --> WP04["WP-04 电源/快照生命周期"]
    WP03 --> WP04
    WP05["WP-05 Agent 契约"] --> WP06["WP-06 配置/诊断/审计"]
    WP07 --> WP05
    WP04 --> WP08["WP-08 分发与文档"]
    WP06 --> WP08
    WP08 --> WP09["WP-09 ESXi/vCenter"]
```

| 优先级 | 工作包 | 说明 |
|---|---|---|
| P0 | WP-01、WP-02（核心）、WP-03（核心）、WP-05（注解/结构化输出）、WP-06（doctor/credential test）、WP-07 | v0.2 必须完成 |
| P1 | WP-02（文件/进程）、WP-03（多显示器）、WP-04、WP-05（资源/进度/取消）、WP-06（向导/审计） | v0.3 |
| P2 | WP-08、WP-09 | v0.4 |
| P3 | 创建/克隆 VM、HTTP 传输、多用户 RBAC | v1.0 之后单独评估 |

---

## 7. 接口与兼容策略

1. **工具名保持稳定**：v0.2–v0.4 只新增工具与可选参数，不重命名现有工具。
2. **返回兼容**：结构化输出新增字段，同时保留文本 JSON；旧客户端仍可读取。
3. **错误码稳定**：已有错误码不改语义；新增错误码写入文档。
4. **配置 schema 版本**：新增 `[server].schema_version`，v1.0 提供迁移命令。
5. **SQLite schema 版本**：新增 `schema_version` 表；启动时自动迁移，失败时备份。
6. **语义化版本**：破坏性变更只进主版本；v0.x 允许新增可选能力。
7. **弃用策略**：至少保留一个小版本，并在 README/CHANGELOG 标注。

---

## 8. 测试策略

| 层级 | 内容 | 是否默认 CI |
|---|---|---|
| 单元测试 | 配置、模型、状态机、错误码、命令构造、脱敏 | 是 |
| 契约测试 | 20 个工具的输入/输出 schema、注解、错误结构 | 是 |
| FakeProvider | 全部工具的正常/异常/超时路径 | 是 |
| Live 测试 | VMware/VirtualBox/ESXi + Windows/Linux Guest | 否，手动/定时 |
| 故障注入 | VNC 断开、Tools 停止、密码错误、进程不存在 | 是（mock） |
| 安全测试 | 路径穿越、命令注入、凭据泄漏、VNC 暴露 | 是（静态/单元） |
| 性能测试 | 10 VM 状态查询、截图延迟、批量动作 | 否，发布前 |

Live 测试环境变量建议：

```text
VM_MCP_LIVE=1
VM_MCP_LIVE_VMWARE_VMX=...
VM_MCP_LIVE_VMWARE_GUEST_USER=...
VM_MCP_LIVE_VBOX_UUID=...
VM_MCP_LIVE_VBOX_GUEST_USER=...
```

凭据从 keyring 或环境变量读取，不写入测试报告。

---

## 9. 安全与可靠性

- 审计日志：工具名、VM、动作、耗时、状态、错误码；密码字段永久排除。
- 命令文本：默认记录截断后的摘要；完整命令只在 debug 级别记录。
- 幂等：破坏性 operation 支持 `idempotency_key`，重复提交返回同一 operation。
- 限流：每 VM 控制台动作串行；每 VM 同时最多 2 个 Guest 命令。
- 路径校验：文件传输拒绝 `..` 穿越与 Provider 不允许的路径。
- VNC：默认绑定 `127.0.0.1`；密码只从 keyring/VMX 读取，不返回给 Agent。
- Guest 命令：明确提示是任意代码执行；不提供跨 VM 自动扩散能力。
- 失败恢复：所有操作先记录状态，再执行；启动时把未完成 operation 标记 `unknown`。

---

## 10. 交付物

每个版本必须包含：

- 代码与测试。
- README / AI_GUIDE 更新。
- CHANGELOG 条目。
- 能力矩阵更新。
- live 测试报告（如果该版本涉及 Provider 能力）。
- 迁移说明（如果涉及配置/数据库 schema）。

---

## 11. 风险与开放决策

| 风险/决策 | 影响 | 建议 |
|---|---|---|
| VirtualBox COM 版本差异 | 鼠标注入不稳定 | v0.2 先用真机矩阵确认，再决定是否保留 COM 方案 |
| VMware VNC 需关机准备 | 首次配置中断 | `setup` 向导中明确提示，并支持自动检测 |
| Guest Tools 缺失 | 命令/IP/粘贴不可用 | `doctor --deep` 提前检测并给出安装建议 |
| Windows sandbox/目录权限 | 状态目录不可写 | 支持 `state_dir` 覆盖，`doctor` 给出可写目录建议 |
| 文件传输路径安全 | 路径穿越 | 统一路径校验与白名单 |
| ESXi 认证/证书 | 连接复杂 | 单独 Provider，不影响本机 Provider |
| 分发方式 | 用户体验 | 优先 PyPI + `uvx`，PyInstaller 作为补充 |
| 英文文档 | 公共仓库可读性 | v0.4 完成英文 README |

需要用户确认的决策：

1. v0.2 是否按本规划聚焦“真机认证 + Guest 命令加固 + Agent 契约 + CI”？
2. 文件传输已提前到 v0.2 完成 upload/download/list；mkdir/delete 是否仍在 v0.3 补齐？
3. ESXi/vCenter 是否按 v0.4 推进，还是提前？
4. 是否需要在 v0.2 就提供 PyInstaller 便携包？
5. 英文 README 是否需要在 v0.3 提前完成？

---

## 12. 建议的立即开工顺序

1. 建立 live 测试矩阵与脚本（WP-01、WP-07）。
2. 修复真机暴露的问题（WP-02、WP-03）。
3. 加 Tool Annotations、结构化输出、错误码文档（WP-05）。
4. 加 `doctor --deep` 与 `credential test`（WP-06）。
5. 接入 GitHub Actions（WP-07）。
6. 进入 v0.3 的文件传输、进程管理、等待辅助与快照生命周期。

---

## 13. 版本完成定义（Definition of Done）

一个版本只有同时满足以下条件才算完成：

- 主线功能在目标 Provider 上通过真机验证，或有明确的能力限制记录。
- 新增/修改工具有单元测试与契约测试。
- 错误码、返回结构、配置字段写入文档。
- README、AI_GUIDE、CHANGELOG 同步更新。
- CI 全绿。
- 没有未处理的 P0 缺陷。
- 不破坏现有工具名称、参数和错误语义。
