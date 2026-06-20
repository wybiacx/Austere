# Austere 内部资源系统架构设计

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
- 新输出文件名使用短格式 `<tool>-output-<digest12>.txt`，例如 `bash-output-b49184e50d02.txt`。
- first-party local filesystem 工具支持按 capability 读取、搜索、列出和查询 metadata。
- 写类 filesystem 工具拒绝 `tool-output` URI。
- 长 `bash` / `shell` / background output 的用户可见提示优先使用 `full_output_uri`。
- tool event payload 保留原始 `arguments`，并提供 display-only `display_arguments` 给 TUI/replay 使用。
- result metadata/journal 保留真实 `full_output_path` 以及短 `full_output_uri`。

仍未实现：

- `austere://memory/...`
- `austere://artifact/...`
- `austere://object/...`
- 跨 run URI
- 外部 MCP filesystem server 的 run-scoped resource context

## URI 模型

基础格式：

```text
austere://<namespace>/<resource-id>
```

第一期实现的 namespace：

```text
austere://tool-output/<filename>
```

语义：

- `scheme`: `austere`
- `namespace`: `tool-output`
- `resource-id`: tool output 文件名
- `scope`: 当前 loaded run
- `access`: 只读
- `backing store`: `~/.austere/runs/<run_id>/tool_outputs/`

未来预留 namespace：

| Namespace | Scope | Access | 说明 |
| --- | --- | --- | --- |
| `tool-output` | current run | read-only | 当前 run 的工具输出产物 |
| `memory` | global/user | read/write | 全局记忆，不默认等同于文件 |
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

`austere://memory/...` 预期是 global/user scope，不跟当前 run 生命周期绑定。它虽然使用同一 URI scheme，但解析、权限和生命周期都不同。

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

建议 resolver：

```python
class AustereResourceResolver:
    def display_uri_for_path(self, path: str) -> str | None: ...
    def resolve_read_text(self, uri: str) -> Path: ...
    def resolve_list(self, uri: str) -> Path: ...
    def resolve_write_text(self, uri: str) -> Path: ...
```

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
| `search_text` | `grep` 搜索 |
| `write_text` | 文本写入 |
| `metadata` | `file_info` 查询 |

第一期 `tool-output` 支持：

- `read_text`
- `list`
- `search_text`
- `metadata`

不支持：

- `write_text`

未来 `memory` namespace 可以有自己的能力集。它不应该因为使用 `austere://memory/...` 就自动被 `read_file` 当作普通文本文件，除非某个 memory resource 被明确声明为 file-like text resource。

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
- `grep`
- `find_files`
- `list_directory`
- `file_info`

如果参数是 `austere://...`，通过 `AustereResourceResolver` 解析，再执行对应读操作。

写类工具：

- `write_file`
- `update_file`
- `preview_update_file`
- `preview_write`

对 `austere://tool-output/...` 返回只读错误。

普通绝对路径行为保持不变。

工具 schema 可以继续保留 `file_path` 参数，但描述应说明支持 Austere 内部资源 URI。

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
Continue reading with read_file(file_path="austere://tool-output/bash-output-b49184e50d02.txt", offset=123, limit=200).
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

## 未来 Memory Namespace

`austere://memory/...` 不在第一期实现，但设计必须兼容。

预期语义：

- global/user scope。
- 生命周期不跟当前 run 绑定。
- 可能可读写。
- 写入需要专门策略：
  - provenance
  - stale memory 检查
  - 冲突处理
  - 删除/更新审计

`read_file("austere://memory/...")` 不应默认可用。只有当某个 memory resource 明确声明为 file-like text 时，filesystem 读工具才能读取。

通用 memory 操作更适合未来专用 memory tools，而不是强行塞进 filesystem 工具语义。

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
- `grep`、`file_info`、`list_directory`、`find_files` 支持 tool-output URI。
- `write_file`、`update_file`、`preview_update_file` 拒绝 tool-output URI。
- 普通绝对路径行为不变。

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

第一期不实现：

- `austere://memory/...`
- 跨 run URI
- 通用虚拟文件系统
- 对 output 文件做软换行或分块
- 让所有 `austere://` URI 都可被 `read_file` 读取

第一期只实现：

- `austere://tool-output/...`
- current-run scope
- 只读 file-like text resource
- 与现有 filesystem 读工具集成

## 核心原则

- URI 是资源引用，不是普通路径缩写。
- 每个 namespace 必须显式声明 scope 和 capability。
- 内部资源不污染 workspace 语义。
- 可见文本优先短 URI，审计 metadata 保留真实路径。
- 当前实现服务 tool output，但架构必须能承载未来 memory namespace。
