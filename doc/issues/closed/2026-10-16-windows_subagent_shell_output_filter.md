# Windows 只读子代理过滤遗漏 shell_output

> **结案（2026-10-16）**：已修复并通过 Windows 验证。修复 commit：与本结案说明同一提交（父提交 `67833c06`）。
> 排除名单补齐 `shell_output`，保留原风险范围和正常只读工具；真实工具表及两个平台名称的
> 直接派发拒绝测试通过。Windows 全量为 `6248 passed, 241 skipped`。
> 未读取真实后台任务，也不据此推断历史跨 run 读取能力；POSIX 实机留待后续。原诊断保留如下。

- 状态：已确认，未修复。
- 发现日／记录日期：2026-10-16。
- 诊断基线：`fa941b7f202aba939a8843eb8270aa0730d2de32`；Windows 11 AMD64（10.0.26200），Python 3.12.11，pytest 9.0.3。
- 来源：`issues/windows-subagent-shell-output-filter.md`。旧目录已弃用且被 Git 忽略，原文件保留；以下结果在当前基线重新测得。
- 汇总：[Windows 验证报告](2026-10-16-windows_verification.md)。

## 已测量的事实与影响

`tests/app/test_subagent_executor.py::test_subagent_tool_surface_is_readonly_and_spawnless` 仍在第 238 行失败：模型工具表含本应排除的 `shell_output`。

在临时工作区使用真实 execution provider 和 `SUBAGENT_TOOL_SELECTION` 构造 `FilteredToolProvider`，结果为：

```text
registered ['shell', 'shell_output', 'shell_kill']
filtered ['shell_output']
invoke ok Error: unknown background task 'nonexistent-windows-issue-probe'
```

最后一行来自对不存在任务 ID 的 `invoke('shell_output', ...)` 调用。它穿过了名称过滤，到达后台工具；整个实验没有读取真实任务输出。

过滤遗漏影响工具表和直接派发两条路径。`shell`、`shell_kill` 仍被风险过滤排除，命令执行和跨 run 读取能力未验证。

## 代码证据与根因

- [subagent.py:84–107](../../../austere/app/subagent.py#L84)：注释要求排除后台输出工具；`deny_names` 只包含 `bash_output`，未包含 `shell_output`，允许风险包含 `READS_FS`。
- [shell/provider.py:76–85](../../../austere/core/tools/implementations/shell/provider.py#L76)：Windows 注册 `shell_output`，静态风险为 `READS_FS`。
- [filtered.py:43–66](../../../austere/core/tools/providers/filtered.py#L43)：名称精确匹配，不做平台别名转换。
- [filtered.py:96–107](../../../austere/core/tools/providers/filtered.py#L96)：`invoke` 只拒绝不在过滤后列表中的名称。
- [端到端测试:238–256](../../../tests/app/test_subagent_executor.py#L238)：同时禁止两个平台的后台输出名称。

## 复现方法

```powershell
uv run --no-sync pytest tests/app/test_subagent_executor.py::test_subagent_tool_surface_is_readonly_and_spawnless --assert=plain -q --tb=short
```

直接派发对照：以临时目录调用 `build_execution_provider(mode='host', workspace=[...])`，按上述 selection 包装，打印两层 `list()` 的名称，再 `await filtered.invoke('shell_output', {'task_id': 'nonexistent-windows-issue-probe'})`。保持使用不存在的任务 ID。

## 修复方向与验收建议

补齐 Windows 后台输出名称的排除，保留现有风险范围、只读文件和只读 Git 工具。除端到端工具表断言外，还需验证直接 `invoke` 返回 disabled 拒绝。Windows 与 POSIX 均应覆盖这两条路径。

## 未决问题

补丁尚未实施。跨 run 读取能力和 POSIX 实机结果待验证。

## 2026-10-16 修复进展

排除名单补上 `shell_output`，不改变风险级别及只读工具权限。保留真实子代理工具表验证，并增加两个平台名称的直接 `invoke` 拒绝测试，断言内部 provider 不会收到调用。

与持久化／分页／TUI 输出详情合并定向验证得到 `128 passed in 20.43s`，使用默认断言模式。未读取真实后台任务，不据此推断历史跨 run 读取能力；POSIX 实机仍待验证。最终 Windows 回归结果见[汇总报告](2026-10-16-windows_verification.md#2026-10-16-修复与验收进展)。
