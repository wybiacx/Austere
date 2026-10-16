# 问题记录与索引

本目录保存缺陷、性能问题和异常行为的诊断记录：现象、复现方法、证据、根因分析与修复方向。
它与[设计笔记](../notes/README.md)互补——笔记记录“打算怎么做”，这里记录“哪里出了问题、为什么”。
记录是诊断当时的快照，**不作为当前行为权威**；当前行为以[运行时参考](../agent_reference.md)及其专题链接为准。

## 目录与状态

| 目录 | 含义 |
|---|---|
| `open/` | 已确认、尚未修复的问题；包括已有诊断但未实施修复的。 |
| `closed/` | 已修复并验证的问题。 |
| `wontfix/` | 决定不修、无法复现、重复或不属于本项目的问题；顶部写明原因与跳转。 |

目录位置表示问题的处置状态，不保证文中每条建议都已实施或仍然成立。

## 约定

- 文件名为 `<发现日>-<主题>.md`，主题用小写下划线；结案移动目录时不改文件名。
- 正文开头写状态、记录日期和诊断基线（commit、版本、平台），使测量可对照复现。
- 区分**已测量的事实**、**代码证据**（带 `文件:行号` 链接）和**推断/建议**；未验证的内容放进“未决问题”，不写成结论。
- 记录复现方法（脚本思路、参数、数据规模），而不是只给数字；临时脚本不入库。
- 结案时把文件移入 `closed/` 或 `wontfix/`，在顶部追加结案说明（修复 commit、验证方式、与原诊断的差异），
  原诊断正文不改；同时更新下方索引。
- 修复改变了运行契约时，契约更新写进其所属文档，这里只链接过去。

## 全部问题

| 文件 | 状态与摘要 |
|---|---|
| [windows_verification](open/2026-10-16-windows_verification.md) | 已复核归档，问题待修复（2026-10-16）。定向运行 525 个用例：456 通过、51 失败、10 跳过、7 个准备／清理报错、1 个硬超时；全量测试待运行。 |
| [windows_output_newline_pagination](open/2026-10-16-windows_output_newline_pagination.md) | 已确认，未修复。Windows 落盘转换换行，分页内容偏离原文，摘要也与文件字节不符；5 个原测试失败。 |
| [windows_shell_utf8_output](open/2026-10-16-windows_shell_utf8_output.md) | 已确认，未修复。三个 Windows shell 后端均出现中文乱码；记录同时核对了旧包装方案的兼容性问题。 |
| [windows_subagent_shell_output_filter](open/2026-10-16-windows_subagent_shell_output_filter.md) | 已确认，未修复。Windows 子代理遗漏 `shell_output`，影响工具表和直接派发；命令执行和跨 run 读取能力未验证。 |
| [windows_host_transport_test_deadlock](open/2026-10-16-windows_host_transport_test_deadlock.md) | 已确认，未修复。水位测试向无人读取的 4096 字节管道写入 4476 字节，写满后阻塞。 |
| [windows_test_portability](open/2026-10-16-windows_test_portability.md) | 待处理。八类测试兼容性和环境问题已复现，共 45 个失败、7 个报错用例，涉及测试写法、符号链接权限与依赖缺失。 |
| [submit_echo_latency](closed/2026-10-16-submit_echo_latency.md) | 已修复（2026-10-16）。长上下文下回车后用户消息延迟上屏：回合在首次 LLM 请求前同步执行三次全量 checkpoint 与两次全量 token 计数。修复为提交时同步重绘、token 计数缓存、checkpoint 实体缓存与 refs 增量写入；160 轮 `pre_llm` 从 314ms 降到 18ms。 |
