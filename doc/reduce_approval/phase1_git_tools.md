# Phase 1: 专用 Git 只读工具

## 目标

消除正常 ReAct 模式中高频 git 只读命令的审批摩擦，同时为计划模式提供仓库状态观察能力。

当前 `bash("git status")` 注册为 `risk=RUNS_CODE`，永远触发审批。新增 5 个专用工具，`risk=READS_FS`，零审批、计划模式可用。

> 当前实现说明：本文保留 Phase 1 初始设计记录。实际代码后来演进为
> workspace-bound `GitToolset`：`build_first_party_provider()` 会把 runtime
> workspace 传给 `build_git_provider(workspace=...)`；默认 git root 从当前
> workspace 查找，而不是从进程 cwd 查找。所有 git 工具都支持可选
> `repo_path`；显式传入绝对路径时，可以只读检查 workspace 外的本地
> git 仓库。当前实现还会拒绝 option-like revision 参数，并在传给 git
> 的 revision 前使用 `--end-of-options`，防止 `ref` / `from_ref` /
> `to_ref` 被解析为 `--output=...` 等 git 选项。当前 Bash sandbox 还会将已有仓库的
> Git 元数据设为只读：读取不受影响，但状态变更需通过 `sandbox=false` 或 host 模式；
> workspace 内新建仓库在 macOS Seatbelt 下会失败，在 Linux bwrap 下仍可行。下文关于
> `git init` 的描述是注册策略和历史错误文案，不表示所有 sandbox 平台都可直接执行。

---

## 变更清单

| # | 文件 | 操作 |
|---|---|---|
| 1 | `austere/core/tools/implementations/git/__init__.py` | 新建，导出 `build_git_provider` |
| 2 | `austere/core/tools/implementations/git/provider.py` | 新建，5 个工具的 schema + 注册 |
| 3 | `austere/core/tools/implementations/git/commands.py` | 新建，底层执行 + 解析器 + 5 个实现函数 |
| 4 | `austere/core/tools/assembly/first_party.py` | 修改，新增 `build_git_provider()` 调用 |
| 5 | `austere/tui/tool_renderers.py` | 修改，新增 5 个 `ToolRenderer` 子类（~80 行） |
| 6 | `austere/tui/events.py` | 修改，批处理白名单扩展 + 树形条目解析（~38 行） |
| 7 | `tests/test_git_tools.py` | 新建，初始 34 个测试用例；当前为 47 个 |

代码量约 630 行（核心 430 行 + TUI 120 行 + 测试 80 行），零新增依赖。后续安全修复增加了 option-like revision 拒绝和相关回归测试。

---

## 文件布局

```
austere/core/tools/implementations/git/
├── __init__.py          # from .provider import build_git_provider
├── provider.py           # build_git_provider() — 注册 5 个工具（~170 行）
└── commands.py           # _find_git_root() / _run_git() / 5 个实现函数（~510 行）
```

> 历史设计曾计划无 toolset 类。当前实现使用 `GitToolset` 保存 runtime
> workspace，并由 `build_git_provider(workspace=...)` 注入默认仓库定位
> 起点；底层命令仍集中在 `commands.py`。

---

## 注册集成

**`first_party.py` 修改**：

```python
from austere.core.tools.implementations.git import build_git_provider

def build_first_party_provider(config):
    providers = [
        build_web_provider(),
        build_filesystem_provider(...),
        build_execution_provider(...),
        build_git_provider(),           # 永远注册，不检查 .git
    ]
    return CompositeToolProvider(providers)
```

**关键设计决策**：注册时不检查 `.git` 是否存在。每次都注册 5 个工具（约 1300 token schema 开销，在当前 token budget 中占比约 0.1-0.6%）。调用时才检查仓库存在性。

理由：如果启动时没有 `.git`，用户随后通过 bash 执行 `git init` 创建了仓库，已注册的工具立即可用，无需动态重注册。

---

## 共享基础设施（`commands.py`）

```python
class GitError(Exception):
    """Raised when a git-specific precondition is not met."""

def _find_git_root() -> str:
    """从 cwd 向上查找 .git 目录/文件（含 worktree .git 文件），
    返回仓库根绝对路径。找到返回路径，否则抛 GitError。"""

def _run_git(args: list[str], *, timeout: int = 15,
             cwd: str | None = None) -> str:
    """执行 git 命令，返回 stdout 字符串。
    统一处理 git-not-found / not-a-repo / 超时等错误。"""

def _parse_git_log_output(stdout: str) -> list[dict]:
    """解析 git log 的 NUL 分隔输出为提交字典列表。
    仅被 git_log 使用。"""
```

`_run_git` 是所有工具的唯一 subprocess 调用点，保证超时、环境变量、错误处理一致。

**错误处理矩阵**：

| 异常 | 返回给 LLM 的信息 |
|---|---|
| git 不在 PATH | `Error: git command not found. Install git to use this tool.` |
| 不在仓库中 | `Error: no git repository found in current directory or any parent. Use bash to run 'git init' first.` |
| 无效引用 | `Error: bad revision 'xyz' — check the ref/commit hash.` |
| 超时 | `Error: git command timed out after 15s.` |
| 路径不存在 | `Error: path 'xyz' not found in the repository.` |

---

## 工具 1: `git_status`

### 参数

```json
{
  "repo_path": {
    "type": "string",
    "description": "Optional path to a directory within the git repository. Defaults to automatic detection from current working directory."
  }
}
```

### 底层命令

```
git -C <repo_path> status --porcelain=v2 --branch
```

### 输出（JSON）

```json
{
  "branch": "master",
  "detached": false,
  "ahead": 3,
  "behind": 0,
  "remote": "origin/master",
  "staged": [
    {"path": "cli.py", "status": "M", "orig_path": null}
  ],
  "unstaged": [
    {"path": "AGENTS.md", "status": "M"}
  ],
  "untracked": ["new_file.py"],
  "conflicts": [
    {"path": "merge.py", "ours": "M", "theirs": "U"}
  ]
}
```

### 解析说明

`git status --porcelain=v2 --branch` 输出以行为单位，首字符决定类型：

| 首字符 | 类型 | 解析 |
|---|---|---|
| `# branch.xxx` | 分支信息 | 提取 `branch.oid`, `branch.head`, `branch.ab` |
| `1` | 普通条目 | 解析 XY 状态码为 staged/unstaged。路径为最后一个空格分隔的 token |
| `2` | 重命名 | 路径在 `\t` 之后；orig_path 为 tab 前的最后一个空格 token |
| `?` | Untracked | 提取路径 |
| `u` | 冲突 | 提取 ours/theirs 状态 |
| `!` | Ignored | 忽略 |

### 边缘情况

- 干净仓库 → 所有数组为空，`ahead=0 behind=0`
- detached HEAD → `branch: "(detached)"`, `detached: true`。不泄露文件系统路径
- 解析异常（`# branch.head` 行缺失）→ `branch: "unknown"`，零路径泄露
- 中文文件名 → porcelain v2 默认被引号包裹的路径需 strip 外层引号
- 不在 git 仓库 → `_find_git_root()` 抛 `GitError`，返回友好错误信息

---

## 工具 2: `git_log`

### 参数

```json
{
  "max_count": {
    "type": "integer",
    "description": "Maximum number of commits to return. Default 20, capped at 100."
  },
  "ref": {
    "type": "string",
    "description": "Git revision reference. Default 'HEAD'."
  },
  "author": {
    "type": "string",
    "description": "Filter by author name (substring match)."
  },
  "grep": {
    "type": "string",
    "description": "Filter commits whose message contains this string."
  },
  "since": {
    "type": "string",
    "description": "ISO date string, e.g. '2026-01-01'. Only commits after this date."
  },
  "until": {
    "type": "string",
    "description": "ISO date string. Only commits before this date."
  },
  "path": {
    "type": "string",
    "description": "Only commits that touch this file or directory."
  },
  "all_branches": {
    "type": "boolean",
    "description": "Include all branches. Default false."
  }
}
```

### 底层命令

```
git log --format='%H%x00%h%x00%an%x00%ae%x00%aI%x00%s%x00%b%x00--GITLOG--' \
  -n <max_count> [--author=<author>] [--grep=<grep>] \
  [--since=<since>] [--until=<until>] \
  [--all] --end-of-options <ref> [-- <path>]
```

### 分隔符策略

用 `%x00`（NUL）分隔字段，`--GITLOG--` 分隔条目。避免了空格、换行、引号的解析歧义。解析器按 `\0--GITLOG--\n` 分片后每片 `\0` split。commit body 为空时字段数不足 7 自动补齐。

### 输出（JSON）

```json
[
  {
    "hash": "b8d6531abc...",
    "short_hash": "b8d6531",
    "author": "name",
    "author_email": "email",
    "date": "2026-06-17T10:30:00+08:00",
    "subject": "tweak: add --version flag",
    "body": "full body text..."
  }
]
```

### 安全约束

- `max_count` 硬上限 100
- `since` / `until` 只接受 ISO 日期格式（传入 git 前做正则校验，防止任意字符串注入）
- `ref` 不能为空且不能以 `-` 开头；通过校验后放在 `--end-of-options` 之后，避免被 git 解释为选项

---

## 工具 3: `git_diff`

### 参数

```json
{
  "staged": {
    "type": "boolean",
    "description": "Show staged changes (git diff --staged). Default false."
  },
  "from_ref": {
    "type": "string",
    "description": "Starting ref for diff. If to_ref is empty, diff from this ref to working tree."
  },
  "to_ref": {
    "type": "string",
    "description": "Ending ref for diff. Used with from_ref for git diff <from>..<to>."
  },
  "path": {
    "type": "string",
    "description": "Only show changes for this file or directory."
  }
}
```

### 三种模式

1. `staged=true` → `git diff --staged`
2. `from_ref` 有值 → `git diff --end-of-options <from_ref>..<to_ref>` 或 `git diff --end-of-options <from_ref>`
3. 都不传 → `git diff`（工作区未暂存）

### 输出

**原生 unified diff 文本**，与 `bash("git diff")` 完全一致。不做 JSON 包装、不做 stat 摘要解析。有变更时输出 diff hunk，无变更时输出空字符串。

### 设计决策

- 删除了 `max_size` 参数——上下文窗口已有的 token budget 机制提供系统级保护
- 删除了 `context` 参数——git 默认 3 行上下文，与 bash 行为一致
- 分别校验 `from_ref` 和 `to_ref`，拒绝以 `-` 开头的 option-like 值；这会阻止 `--output=...` 通过只读工具写入文件

---

## 工具 4: `git_show`

### 参数

```json
{
  "ref": {
    "type": "string",
    "description": "Commit hash, branch name, tag, or relative ref like HEAD~1."
  },
  "path": {
    "type": "string",
    "description": "Only show changes for this file or directory."
  }
}
```

`ref` 为必填参数。

### 底层命令

```
git show --stat -p --end-of-options <ref> [-- <path>]
```

`--stat -p` 确保同时输出文件变更摘要和完整 diff。

### 输出

**原生 `git show` 文本**，包含完整 commit 头（hash, Author, Date, message）+ `--stat` 行 + unified diff。与 `bash("git show --stat -p <ref>")` 完全一致。

### 设计决策

- 删除了 `max_size` 参数
- 删除了自定义 NUL 分隔符格式——git 原生 commit 头格式对 LLM 完全可读
- 不使用 JSON 包装——commit 元数据和 diff 按 git 原生顺序排列，LLM 按阅读顺序处理
- `ref` 不能为空且不能以 `-` 开头；通过校验后放在 `--end-of-options` 之后，避免 `--help` 等值改变命令语义

---

## 工具 5: `git_refs`

### 参数

```json
{
  "ref_type": {
    "type": "string",
    "enum": ["branches", "tags", "all"],
    "description": "Which ref types to return. Default 'all'."
  },
  "remote": {
    "type": "boolean",
    "description": "Include remote branches. Default false."
  }
}
```

### 底层命令

```
git for-each-ref --format='%(refname:short)%00%(objectname:short)%00%(HEAD)%00%(upstream:short)%00%(upstream:trackshort)%00' refs/heads/
git for-each-ref --format='%(refname:short)%00%(objectname:short)%00' refs/tags/
```

使用 NUL 分隔符，与 `git_log` 共享解析模式。

### 输出（JSON）

```json
{
  "branches": [
    {
      "name": "master",
      "current": true,
      "tracking": "origin/master",
      "hash": "b8d6531",
      "ahead": 3,
      "behind": 0
    }
  ],
  "tags": [
    {"name": "v0.3.0", "hash": "abc1234"}
  ]
}
```

---

## 输出格式选择原则

| 工具 | 格式 | 理由 |
|---|---|---|
| `git_status` | JSON | 多维度结构（branch + staged + unstaged + untracked + conflicts），文本解析成本高 |
| `git_log` | JSON | 每 commit 7 个字段 × N 条，字段边界清晰有结构价值 |
| `git_diff` | 原生文本 | 核心内容是一个 diff 块，无需中间包装层 |
| `git_show` | 原生文本 | commit 头 + diff，LLM 按 git 原生阅读顺序处理更自然 |
| `git_refs` | JSON | 每分支有 current/tracking/ahead/behind，文本解析 `*` 前缀和颜色码成本高 |

---

## 计划模式行为

所有 5 个工具 `risk=READS_FS`。

```python
# plannable_react.py
_PLAN_ALLOWED_RISKS = frozenset({RiskLevel.SAFE, RiskLevel.USER_INPUT, RiskLevel.READS_FS})
```

Git 工具作为 `READS_FS` 在计划模式中自动可见，并按默认策略零审批；`USER_INPUT`
工具同样允许出现在计划模式，但必须走用户问题回调。

**仓库不存在时的降级**：如果计划模式中仓库不存在，调用时返回 `"Error: no git repository found..."`。语义正确——观察不到的东西如实报错。

---

## TUI 批处理集成

5 个工具全部纳入 read-only batch 机制，成功时不显示任何结果块。

### 事件链

```
LLM → tools: [git_status(), git_log(max_count=5), read_file("cli.py")]
  ↓
TOOL_CALL_STARTED → 3 个工具都在 _READ_ONLY_BATCH_TOOLS → 追加到 batch 列表，无渲染
TOOL_CALL_COMPLETED (ok) → 标记 batch 条目状态，无渲染
  ↓
LLM 产生 thinking/text delta → _flush_read_only_batch()
  ↓
渲染批处理树：

  tools │ read-only │ 3 calls
    git/
    ├─ git_status
    └─ git_log │ n=5
    workspace/
    └─ read_file │ cli.py
```

### Renderer 实现

5 个 renderer 均 `quiet_result_on_ok = True`。只覆盖 `render_call`（提供批处理树用的 call line 格式）和 `render_result`（仅在出错时显示错误块）。

### 批处理白名单

```python
_READ_ONLY_BATCH_TOOLS = frozenset({
    "read_file", "list_directory", "grep", "find_files",
    "file_info", "preview_update_file",
    "git_status", "git_log", "git_diff", "git_show", "git_refs",
})
```

### 树形条目 detail 规则

| 工具 | detail 示例 |
|---|---|
| `git_status` | 无（工具名自解释） |
| `git_log` | `n=5` / `main n=10` / `feat/xxx` |
| `git_diff` | `--staged` / `HEAD~1..HEAD` / `HEAD~1..HEAD cli.py` / `cli.py` |
| `git_show` | `b8d6531` |
| `git_refs` | 无 / `branches` / `tags` |

---

## 测试策略

文件：`tests/test_git_tools.py`（47 个用例）

### 基础设施测试

| 测试 | 验证点 |
|---|---|
| `test_find_git_root_inside_repo` | 在 git 子目录中正确向上查找到 `.git` |
| `test_find_git_root_outside_repo_raises` | 非 git 目录中抛 `GitError` |
| `test_find_git_root_worktree` | worktree 的 `.git` 文件也能被识别 |

### `git_status` 测试

| 测试 | 验证点 |
|---|---|
| `test_git_status_clean_repo` | 干净仓库 → 各数组为空 |
| `test_git_status_modified_file` | 修改文件后 → `unstaged` 包含该文件 |
| `test_git_status_staged_file` | git add 后 → `staged` 中有记录 |
| `test_git_status_untracked_file` | 新建文件 → `untracked` 列出 |
| `test_git_status_detached_head` | detached HEAD → `branch: "(detached)"`, 不泄露文件系统路径 |
| `test_git_status_not_a_repo_returns_error` | 非仓库中返回友好错误信息 |
| `test_git_status_invalid_repo_path` | `repo_path` 指向不存在的目录返回精确错误 |

### `git_log` 测试

| 测试 | 验证点 |
|---|---|
| `test_git_log_default` | 默认返回提交列表（≥2 条） |
| `test_git_log_max_count` | `max_count=1` 返回 1 条 |
| `test_git_log_capped_at_100` | `max_count=500` 被截断到 100 |
| `test_git_log_author_filter` | 作者过滤生效；不存在作者返回空 |
| `test_git_log_path_filter` | 路径过滤生效 |
| `test_git_log_invalid_since_rejected` | 非 ISO 日期被拒绝 |
| `test_git_log_option_like_ref_rejected` | `--help` 等 option-like ref 被拒绝 |
| `test_git_log_no_repo_error` | 非仓库中返回错误信息 |

### `git_diff` 测试

| 测试 | 验证点 |
|---|---|
| `test_git_diff_unstaged` | 工作区未暂存变更输出含 `diff --git` |
| `test_git_diff_staged` | `staged=true` 输出含目标文件名 |
| `test_git_diff_between_refs` | `from_ref` + `to_ref` 模式正确 |
| `test_git_diff_option_like_from_ref_cannot_write_output` | `--output=...` 作为 `from_ref` 被拒绝且不落盘 |
| `test_git_diff_option_like_to_ref_rejected` | `--output=...` 作为 `to_ref` 被拒绝且不落盘 |
| `test_git_diff_path_filter` | path 过滤生效，排除非目标文件 |
| `test_git_diff_no_repo_error` | 非仓库中返回错误信息 |

### `git_show` 测试

| 测试 | 验证点 |
|---|---|
| `test_git_show_head` | 输出含 `commit`, `Author:`, `diff --git` |
| `test_git_show_bad_ref` | 无效 ref 返回错误信息 |
| `test_git_show_empty_ref` | 空 ref 返回 `Error: ref is required` |
| `test_git_show_option_like_ref_rejected` | `--help` 等 option-like ref 被拒绝 |
| `test_git_show_no_repo_error` | 非仓库中返回错误信息 |

### `git_refs` 测试

| 测试 | 验证点 |
|---|---|
| `test_git_refs_branches` | 分支列表包含当前分支标记 |
| `test_git_refs_remote_branches` | `remote=True` 返回远程跟踪分支 |
| `test_git_refs_tags` | 标签列表正确 |
| `test_git_refs_all` | `ref_type="all"` 同时返回 branches 和 tags |
| `test_git_refs_invalid_ref_type` | 无效 ref_type 返回错误信息 |
| `test_git_refs_no_repo_error` | 非仓库中返回错误信息 |

### 注册测试

| 测试 | 验证点 |
|---|---|
| `test_all_five_tools_registered` | 5 个工具在 `build_git_provider().list()` 中 |
| `test_all_reads_fs` | 全部 `risk=READS_FS` |

每个测试在 `tmp_path` 中构建最小 git 仓库：

```python
subprocess.run(["git", "init"], cwd=tmp_path)
subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=tmp_path)
subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path)
subprocess.run(["git", "commit", "--allow-empty", "-m", "init"], cwd=tmp_path)
```

---

## 验收标准

```bash
# 1. 单元测试
uv run pytest tests/test_git_tools.py -v

# 2. 全量回归
uv run pytest

# 3. 静态检查
uv run ruff check .

# 4. 手动验证工具注册
uv run python -c "
from austere.core.tools.implementations.git import build_git_provider
p = build_git_provider()
for d in p.list():
    print(f'{d.name}: {d.risk}')
"
# 期望：5 个工具，全部 risk=READS_FS

# 5. 手动验证 TUI renderer
uv run python -c "
from austere.tui.tool_renderers import get_renderer
for name in ['git_status','git_log','git_diff','git_show','git_refs']:
    r = get_renderer(name)
    print(f'{name}: {type(r).__name__}, quiet={r.quiet_result_on_ok}')
"
# 期望：5 个 ToolRenderer 子类，全部 quiet_result_on_ok=True
```

---

## 已知 Bug 修复记录

| Bug | 修复 |
|---|---|
| `git_refs` 的 `remote=True` 时 `branch_cmd[-1]` 为一个含空格的字符串，导致 git 视为单 pattern → 远程分支丢失 | `branch_cmd[-1:] = ["refs/heads/", "refs/remotes/"]` |
| `_parse_porcelain_v2` 的 `branch` 默认值为 `repo_root`（文件系统路径），detached HEAD 时泄露路径 | `branch` 默认值改为 `"unknown"`，且 detached HEAD 时正确设为 `"(detached)"` |
| `_parse_ref_output` 的 `tag_format` / `branch_format` 末尾 `%00` 产生尾部空 `fields` 元素，缺少防御 | `split("\0")` 后 `pop()` 最后一个空字段 |
| `_run_git` 中 `FileNotFoundError` handler 不区分 cwd 不存在 vs git 不在 PATH | handler 分叉 cwd 检查，`git_status` 增加 `repo_path` 目录验证 |
| `git_log.ref` / `git_diff.from_ref` / `git_diff.to_ref` / `git_show.ref` 直接拼进 argv，`--help` 或 `--output=...` 会被 git 当作选项 | revision 参数拒绝以 `-` 开头的值，并在 revision 前加入 `--end-of-options`；`git_diff --output=...` 回归测试确认不落盘 |
