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
| [windows_input_surrogate_pairs](open/2026-10-17-windows_input_surrogate_pairs.md) | 未修复（2026-10-17）。Windows VT 普通输入和括号粘贴未合并 UTF-16 代理对，保存消息历史时报 UTF-8 编码错误。已复现，原窗口的输入路径尚未确认。 |
| [windows_shift_enter](closed/2026-10-17-windows_shift_enter.md) | 已修复并按用户要求结案（2026-10-17）。物理对照定位输入侧 VT 转换丢失 Shift；保留原生事件及 Kitty 路径，并修正 Ctrl+Shift+Delete 和鼠标松开自动复制。相关测试 361 通过，全量 6519 通过、258 跳过；最终生产版本物理复验及安装产物验证边界保留。 |
| [windows_verification](closed/2026-10-16-windows_verification.md) | 验证任务已结案（2026-10-16）。原关联组 514 通过、26 跳过；Windows 全量 6248 通过、241 跳过。shell 乱码已于 2026-10-17 独立结案，其他约定覆盖缺口保留。 |
| [windows_output_newline_pagination](closed/2026-10-16-windows_output_newline_pagination.md) | 已修复并通过 Windows 验证（2026-10-16）。原文换行与文件字节保真，摘要一致；旧文件不迁移，POSIX 实机待补验。 |
| [windows_shell_utf8_output](closed/2026-10-16-windows_shell_utf8_output.md) | 已修复并通过 Windows 验证（2026-10-17）。独立控制台统一 UTF-8，非法字节明确提示；全量 6361 通过、258 跳过，两种 wheel 安装后检查通过。 |
| [windows_subagent_shell_output_filter](closed/2026-10-16-windows_subagent_shell_output_filter.md) | 已修复并通过 Windows 验证（2026-10-16）。补齐 `shell_output` 排除，工具表及双平台名称的直接派发拒绝测试通过。 |
| [windows_host_transport_test_deadlock](closed/2026-10-16-windows_host_transport_test_deadlock.md) | 已修复并通过 Windows 验证（2026-10-16）。测试增加并发消费者、有界等待和清理，保留原水位与模式断言，不修改生产背压。 |
| [windows_test_portability](closed/2026-10-16-windows_test_portability.md) | 按约定 Windows 验收范围结案（2026-10-16）。修正平台假设；Windows TS 外部验证按用户决定跳过，符号链接安全、POSIX 和物理终端覆盖缺口保留。 |
| [submit_echo_latency](closed/2026-10-16-submit_echo_latency.md) | 已修复（2026-10-16）。长上下文下回车后用户消息延迟上屏：回合在首次 LLM 请求前同步执行三次全量 checkpoint 与两次全量 token 计数。修复为提交时同步重绘、token 计数缓存、checkpoint 实体缓存与 refs 增量写入；160 轮 `pre_llm` 从 314ms 降到 18ms。 |
