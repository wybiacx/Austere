# Austere 内部资源系统架构设计

> 创建 2026-06-20 · 最后修改 2026-08-12

## 背景

Austere 已经有多类由运行时管理、但不属于用户 workspace 的资源：

- 当前 run 的工具输出文件，例如长 `bash` / `shell` 输出。
- 未来的全局记忆，例如 `austere://memory/...`。
- run 内 artifact、content-addressed object、附件等。

这些资源不应该被简单建模为普通 filesystem 路径。普通路径表达的是宿主机文件位置，而 Austere 内部资源更重要的是表达资源的命名空间、生命周期、权限和解析上下文。

因此需要引入统一的 `austere://` 内部资源 URI 层。URI 是稳定资源引用，不是 workspace 路径缩写。

## 目标

- 提供统一的 Austere 内部资源引用格式。
- 让工具输出等 run-scoped 资源可以用短 URI 展示和读取。
- 为未来的全局 memory、artifact、object 等资源预留扩展点。
- 保持 workspace 语义干净：内部资源不参与 cwd、AGENTS 扫描、resume workspace 匹配。
- 让每个 namespace 明确声明自己的 scope、权限和可用能力。

## 当前实现状态

v1 已实现并硬化的范围：

- `austere://tool-output/<basename>` 和 `austere://tool-output/`。
- `austere://memory/`、`austere://memory/global/...` 和
  `austere://memory/projects/<project_id>/...` 的 Markdown file-like 资源。
- `austere://plans/<name>.md` 与 `austere://subagent/<task-id>.md` 两个 run-scoped
  只读命名空间：前者是 plan mode 的命名计划文件（唯一写入口是
  `write_plan`/`update_plan`），后者是探索子 agent 的答案文件（由
  `SubagentOutputStore` 写入，同步与后台派生共用同一份规范文本）。
- 新输出文件名使用短格式 `<tool>-output-<digest12>.txt`，例如 `bash-output-b49184e50d02.txt`。
- first-party local filesystem 工具支持按 capability 读取、搜索、列出和查询 metadata。
- 写类 filesystem 工具拒绝 `tool-output` URI。
- filesystem 工具可按 URI 手动读写 `.md` memory 文件；memory 写入不进入 workspace rollback。
- 长 `bash` / `shell` / background output 的用户可见提示优先使用 `full_output_uri`。
- tool event payload 保留原始 `arguments`，并提供 display-only `display_arguments` 给 TUI/replay 使用。
- result metadata/journal 保留真实 `full_output_path` 以及短 `full_output_uri`。

仍未实现：

- `austere://artifact/...`
- `austere://object/...`
- 跨 run URI
- 外部 MCP filesystem server 的 run-scoped resource context
- 自动记忆提取、清洗、遗忘、专用 memory tools 或 vector index

## URI 模型

基础格式：

```text
austere://<namespace>/<resource-id>
```

已实现的 namespace：

```text
austere://tool-output/<filename>
austere://memory/<path>
austere://plans/<name>.md
austere://subagent/<task-id>.md
```

语义：

- `scheme`: `austere`
- `namespace`: `tool-output`
- `resource-id`: tool output 文件名
- `scope`: 当前 loaded run
- `access`: 只读
- `backing store`: `~/.austere/runs/<run_id>/tool_outputs/`

Namespace：

| Namespace | Scope | Access | 说明 |
| --- | --- | --- | --- |
| `tool-output` | current run | read-only | 当前 run 的工具输出产物 |
| `memory` | global/user + project | read/write `.md` | 全局和项目 Markdown 记忆 |
| `plans` | current run | read-only | plan mode 的命名计划文件（唯一写入口是 `write_plan`/`update_plan`，handler 只读） |
| `subagent` | current run | read-only | 探索子 agent 的答案文件（唯一写入口是 `SubagentOutputStore`，handler 只读；`/rollback` 的工具输出清理刻意跳过本命名空间） |
| `artifact` | current run | system-write/read | run 内 artifact |
| `object` | content-addressed | read-only | content-addressed object store |

## Scope 规则

`austere://tool-output/...` 隐式解析到当前 loaded run：

```text
~/.austere/runs/<current_run_id>/tool_outputs/<filename>
```

它不支持隐式跨 run 访问。未来如果需要跨 run 访问，应引入显式 scope，例如：

```text
austere://run/<run_id>/tool-output/<filename>
```

但这不是第一期范围。

`austere://memory/...` 是 global/user scope，不跟当前 run 生命周期绑定。项目记忆使用当前 workspace
canonical path 的稳定 hash 作为 `project_id`：

```text
austere://memory/projects/<project_id>/
```

memory 虽然使用同一 URI scheme，但解析、权限、生命周期和 rollback 语义都不同于 run-scoped tool output。

## 核心抽象

新增 `austere.core.resources` 包，作为所有 `austere://` URI 的统一入口。

建议模型：

```python
@dataclass(frozen=True)
class ResourceRef:
    uri: str
    namespace: str
    scope: str
    name: str
    path: str | None = None
```

```python
@dataclass(frozen=True)
class ResolvedResource:
    uri: str
    kind: str
    readonly: bool
    path: Path | None = None
```

实际 resolver（`austere/core/resources/resolver.py`）——按 capability 参数化，而不是每种能力一个方法：

```python
class AustereResourceResolver:
    @classmethod
    def for_runtime(cls, *, tool_output_store, current_run_id,
                    memory_root=None, current_workspace_id=None,
                    plan_file_store=None, subagent_output_store=None): ...
    def is_resource_uri(self, value: str) -> bool: ...
    def parse(self, uri: str) -> ResourceRef: ...
    def resolve(self, uri: str, capability: ResourceCapability) -> ResolvedResource: ...
    def display_uri_for_path(self, path: str | Path) -> str | None: ...
```

`for_runtime` 只在对应 store / 上下文可用时注册该 namespace 的 handler；filesystem 工具在
`paths._resolve()` 里带着自己需要的 capability 调用 `resolve()`。

namespace handler 负责：

- 校验 URI 语法。
- 声明支持的 capability。
- 根据当前 runtime context 解析资源。
- 对不支持的操作给出明确错误。

## Capability 模型

不能假设所有 `austere://` URI 都是普通文件。

工具应该按能力请求资源：

| Capability | 用途 |
| --- | --- |
| `read_text` | `read_file` 读取文本 |
| `list` | `list_directory` / `find_files` 枚举 |
| `search_text` | `grep` / `rg` 搜索 |
| `write_text` | 文本写入 |
| `metadata` | `file_info` 查询 |

第一期 `tool-output` 支持：

- `read_text`
- `list`
- `search_text`
- `metadata`

不支持：

- `write_text`

`memory` namespace 仅把 Markdown 文件声明为 file-like text resource。子目录（`global/`、
`projects/<workspace_id>/`）可 list/search/metadata；`.md` 文件可 read/search/metadata/write。
两个例外由 `_validate_capability_scope` 强制：`austere://memory/` 根不支持 list 与 search（只做
metadata 与其下的具名访问），`austere://memory/projects/` 这一层完全不可访问——项目记忆只能经
当前 workspace 的 id 进入。自动记忆维护、冲突处理、清洗和遗忘不是资源层能力。

## Tool Output Namespace

`tool-output` 是第一个落地 namespace。

URI 格式：

```text
austere://tool-output/<basename>
```

校验规则：

- scheme 必须是 `austere`。
- namespace/host 必须是 `tool-output`。
- resource id 必须是 basename。
- 拒绝 `/`、`\`、`..`、空字符串、空字节。
- 拒绝 query 和 fragment。

解析规则：

```text
austere://tool-output/bash-output-b49184e50d02.txt
  -> ~/.austere/runs/<current_run_id>/tool_outputs/bash-output-b49184e50d02.txt
```

权限规则：

- 读工具允许。
- 写工具拒绝。
- 不加入 workspace roots。
- 不参与 cwd、AGENTS 扫描、resume workspace matching。

`ToolOutputStore.write_text()` 应返回：

- `full_output_path`
- `full_output_uri`
- `full_output_chars`
- `full_output_sha256`

## Filesystem 工具集成

filesystem 工具在处理路径前先判断是否是 `austere://` URI。

读类工具：

- `read_file`
- `grep` / `rg`
- `find_files`
- `list_directory`
- `file_info`

如果参数是 `austere://...`，通过 `AustereResourceResolver` 解析，再执行对应读操作。

写类工具：

- `write_file`
- `update_file`
- `preview_write`

对 `austere://tool-output/...` 返回只读错误。

普通路径仍经过 workspace containment 校验：绝对路径行为保持兼容，workspace-relative path 会相对第一个 workspace 解析（两种工具模式都以 workspace 为作用域）。

工具 schema 保留 `file_path` / `path` 参数，但描述应说明支持 absolute path、workspace-relative path 和受支持的 Austere 内部资源 URI，并保留 file/directory 的目标类型语义。

## Runtime 集成

`AgentRuntimeV2` 持有资源 resolver 的运行期上下文。

resolver context 至少包含：

- 当前 `run.id`
- SQLite run root
- `ToolOutputStore`
- 未来的 memory store handle

first-party filesystem provider 接收 resolver provider，类似当前动态只读根 provider。

加载不同 run 后，当前 run-scoped URI 自动解析到新 run：

```text
runtime.load_run("run_a")
read_file("austere://tool-output/x.txt") -> run_a/tool_outputs/x.txt

runtime.load_run("run_b")
read_file("austere://tool-output/x.txt") -> run_b/tool_outputs/x.txt
```

memory-only run store 下，如果没有 durable output store，`tool-output` URI 不可用。executor 保持当前 fallback：提示无法保存 durable output。

## Executor 行为

长 `bash`、`shell`、`bash_output`、`shell_output` 输出被持久化时，metadata 应包含：

- `full_output_uri`
- `full_output_path`
- `full_output_chars`
- `full_output_sha256`
- `truncation_line`
- `truncation_column`
- `continue_read_offset`

用户/agent 可见文本优先使用 URI：

```text
Full bash_output output saved at: austere://tool-output/bash-output-b49184e50d02.txt
Continue with read_file from offset=123 using a limit appropriate to the task.
```

绝对路径保留在 metadata/journal 中，不放进主要提示文本，避免 UI 和上下文过长。

输出文件内容保持原始文本，不做软换行或分块。

## TUI 展示

TUI 渲染应使用资源 resolver 的 display 规则：

- 如果某个绝对路径能映射为 `austere://tool-output/<name>`，展示 URI。
- 不修改实际 tool call 参数；事件 payload 中 `arguments` 保留原始参数。
- 使用 display-only `display_arguments` 渲染普通界面和 read-only batch tree。
- 不修改持久化 memory。
- debug/metadata 视图仍可显示真实绝对路径。

这样普通界面短而稳定，审计信息仍完整。

外部 MCP filesystem server 当前没有 loaded-run context。未配置 resolver 时，
`austere://tool-output/...` 应报告 unsupported resource URI，而不是把 URI 当作
宿主机路径解析。

## Memory Namespace

`austere://memory/...` v1 提供基础 Markdown 存储和 URI 访问。

语义：

- global/user scope。
- project scope 使用 `projects/<project_id>/`。
- 生命周期不跟当前 run 绑定。
- 默认启用；runtime/headless 配置可关闭，CLI 可用 `--no-memory` 关闭。
- 仅 `.md` 文件可读写。
- 拒绝 `..`、空字节、反斜杠、非 `.md` 文件、query/fragment 和 symlink escape。
- memory 写入返回 `memory_mutation` metadata，不记录为 workspace rollback mutation。
- runtime 启动时会补建基础目录和 index skeleton；只在缺失时创建，不覆盖已有文件。

Bootstrap 创建（`bootstrap_memory_store()`，`austere/app/runtime/instructions.py`）——只补建 root 与 global 两层：

```text
~/.austere/memory/
  index.md
  global/
    index.md
```

`projects/<project_id>/index.md` 不在 bootstrap 中创建，而是**惰性**生成：首次写入某个项目 memory 文件时由 `filesystem/paths.py` 按需补建该项目的 index skeleton（`DEFAULT_PROJECT_MEMORY_INDEX`）。

`profile.md`、`preferences.md`、`workflows.md`、`facts.md` 等内容文件只作为 index 中的建议入口，不由 bootstrap 自动创建。

通用 memory 操作（自动增加、删除、清洗、遗忘、冲突处理）仍适合未来专用 memory tools，而不是强行塞进 filesystem 工具语义。

## Plans Namespace

`austere://plans/<name>.md` 暴露 plan mode 的命名计划文件（`PlanResourceHandler`，`austere/core/resources/plan.py`），scope 为当前 run。

语义：

- 只读 handler：文件支持 READ_TEXT/METADATA，root 支持 LIST/METADATA。`read_file` 在 react 与 plan 两种模式下都能回读任意计划文件，`list_directory("austere://plans/")` 浏览当前 run 的命名计划。
- 唯一写入口是 plan-mode 工具 `write_plan`/`update_plan`；`write_file`/`update_file` 无论走 URI 还是裸真实路径都被拒（handler 只读 + `readonly_roots` 守卫兜底）。
- backing store：SQLite run store 下位于 `~/.austere/runs/<run_id>/plan/<name>.md`，memory run store 下惰性落到系统临时目录。
- 名字是不可信输入，经 `normalize_plan_file_name` 白名单校验（basename-only、`[A-Za-z0-9._-]`、自动补 `.md`、限长）。

## 测试计划

Tool output URI：

- 生成短文件名和 `full_output_uri`。
- 不同 invocation id 不碰撞。
- 文件内容保持原文。

Resolver：

- 合法 `austere://tool-output/<file>` 能解析到当前 run。
- 非法 URI 被拒绝：
  - 错误 scheme
  - 错误 namespace
  - 包含 `/`
  - 包含 `..`
  - 包含 query / fragment
  - 空文件名

Filesystem：

- `read_file` 支持 tool-output URI。
- `grep` / `rg`、`file_info`、`list_directory`、`find_files` 支持 tool-output URI。
- `write_file`、`update_file` 拒绝 tool-output URI。
- 普通绝对路径行为保持兼容；workspace-relative path 相对第一个 workspace 解析（两种工具模式都以 workspace 为作用域）。

Runtime：

- 当前 run 变化后，tool-output URI 解析到新的 run。
- URI 不进入 workspace metadata。
- URI 不影响 AGENTS 扫描和 resume matching。

Executor：

- 截断提示使用 `full_output_uri`。
- metadata/journal 保留真实绝对路径。

TUI：

- tool output 绝对路径展示为 `austere://tool-output/<file>`。
- 非 tool output 路径不被错误替换。

## 边界与非目标

当前不实现：

- 跨 run URI
- 通用虚拟文件系统
- 对 output 文件做软换行或分块
- 让所有 `austere://` URI 都可被 `read_file` 读取
- 自动记忆提取、清洗、遗忘或 vector index

当前实现：

- `austere://tool-output/...`
- current-run scope
- 只读 file-like text resource
- 与现有 filesystem 读工具集成
- `austere://memory/...`
- global/project scope
- read/write Markdown file-like resource
- memory 写入与 workspace rollback 隔离
- `austere://plans/...`
- current-run scope
- 只读 file-like text resource，唯一写入口是 `write_plan` / `update_plan`
- `austere://subagent/...`
- current-run scope
- 只读 file-like text resource（支持 search_text），唯一写入口是 `SubagentOutputStore`
- `/rollback` 按 URI 前缀显式跳过 subagent 答案

## 核心原则

- URI 是资源引用，不是普通路径缩写。
- 每个 namespace 必须显式声明 scope 和 capability。
- 内部资源不污染 workspace 语义。
- 可见文本优先短 URI，审计 metadata 保留真实路径。
- 当前实现服务 tool output、基础 Markdown memory、plan 文件与 subagent 答案；未来 namespace 仍需保持明确 scope 与 capability。
