# Windows 输出持久化转换换行，分页结果不保真

> **结案（2026-10-16）**：已修复并通过 Windows 验证。修复 commit：与本结案说明同一提交（父提交 `67833c06`）。
> 工具输出写入与摘要相同的 UTF-8 字节；子代理原子写关闭换行转换，不通过修改分页读取掩盖差异。
> LF、CRLF、裸 CR、混合换行、跨页字符、摘要及原子写失败清理测试通过；默认断言模式下
> Windows 全量为 `6248 passed, 241 skipped`。旧输出文件不迁移，POSIX 实机留待后续。原诊断保留如下。

- 状态：已确认，未修复。
- 发现日／记录日期：2026-10-16。
- 诊断基线：`fa941b7f202aba939a8843eb8270aa0730d2de32`；Windows 11 AMD64（10.0.26200），Python 3.12.11，pytest 9.0.3。
- 来源：`issues/windows-output-newline-pagination.md`。旧目录已弃用且被 Git 忽略，原文件保留；以下结果在当前基线重新测得。
- 汇总：[Windows 验证报告](2026-10-16-windows_verification.md)。

## 已测量的事实

工具输出和子代理答案落盘时，LF 被转换成 CRLF。分页读取保留了新增的 CR，导致拼接结果与原文不同，工具输出摘要也与实际文件字节的 SHA-256 不符。

以下原有测试在 `--assert=plain` 下均失败，输入和断言未改动：

| 测试节点 | 失败位置 |
|---|---|
| `tests/app/test_output_details.py::test_subagent_pages_preserve_utf8_and_are_run_scoped` | 第 27 行，所有页拼接不等于原文 |
| `tests/app/test_output_details.py::test_output_pages_preserve_utf8_and_all_content` | 第 99 行，同上 |
| `tests/tui/test_output_details.py::test_legacy_web_fetch_details_keep_notice_after_loading_saved_markdown` | 第 246 行，详情 chunks 不等于保存前正文 |
| `tests/tui/test_output_details.py::test_saved_background_details_keep_status_and_complete_output` | 第 476 行，`bash_output` 和 `shell_output` 两个参数组合均失败 |

与子代理工具表用例一起重跑得到 `6 failed in 3.45s`，其中本问题占 5 个。

另在自动清理的临时目录中，分别调用两种存储写入 `"中文\n" * 30000`：

| 项目 | 工具输出 | 子代理答案 |
|---|---:|---:|
| 输入字符数 | 90000 | 90000 |
| 预期 UTF-8 字节数 | 210000 | 210000 |
| 实际文件字节数 | 240000 | 240000 |
| CRLF 数 | 30000 | 30000 |
| 将 CRLF 转回 LF 后等于输入 | 是 | 是 |
| 保存的摘要等于文件字节摘要 | 否 | 不适用 |

旧报告使用了 155535 字符的输入，分页数和字节测量应分别对照各自的数据规模。

## 代码证据与根因

- [tool_outputs.py:48–52](../../../austere/core/persistence/tool_outputs.py#L48)：对原文 UTF-8 字节计算摘要，却使用未指定 `newline` 的 `Path.write_text` 落盘。
- [subagent_outputs.py:121–136](../../../austere/core/persistence/subagent_outputs.py#L121)：原子替换前使用 `os.fdopen(fd, "w", encoding="utf-8")`，同样发生 Windows 文本换行转换。
- [output_details.py:53–60](../../../austere/app/output_details.py#L53)：分页以二进制读取、UTF-8 增量解码，偏移按消耗的实际字节计算，保留文件中的换行。
- [应用分页测试:14–27](../../../tests/app/test_output_details.py#L14) 与 [工具输出分页测试:86–99](../../../tests/app/test_output_details.py#L86) 要求原文严格保真。

这五个失败指向写入端的换行转换；本次没有发现分页死循环。

## 复现方法

```powershell
uv run --no-sync pytest tests/app/test_output_details.py::test_subagent_pages_preserve_utf8_and_are_run_scoped tests/app/test_output_details.py::test_output_pages_preserve_utf8_and_all_content tests/tui/test_output_details.py::test_legacy_web_fetch_details_keep_notice_after_loading_saved_markdown tests/tui/test_output_details.py::test_saved_background_details_keep_status_and_complete_output --assert=plain -q --tb=short
```

字节测量方法：在 `TemporaryDirectory` 下创建 `ToolOutputStore` 和 `SubagentOutputStore`，写入上述输入；用 `read_bytes()` 统计长度和 `b"\r\n"`，将文件 SHA-256 与 `StoredToolOutput.sha256` 比较。临时脚本不入库。

## 修复方向与验收建议

写入时保持原文换行，并保留子代理答案的原子替换语义。读取端若无条件归一化 CRLF，会改坏原本就含 CRLF 或裸 CR 的输入。测试应覆盖 LF、CRLF、裸 CR、多字节字符跨页，以及摘要与落盘字节一致性，保留现有严格相等断言。

## 未决问题

本次使用 `--assert=plain` 避开旧报告中的 pytest 大文本 diff 卡顿，未重新验证默认断言模式。补丁尚未实施，POSIX 和修复后全量测试也待验证。

## 2026-10-16 修复进展

工具输出改为写入用于摘要计算的 UTF-8 字节；子代理临时文件写入关闭换行转换，原子替换不变。新增 LF、CRLF、裸 CR、混合换行、摘要和原子写失败清理测试；分页测试增加换行矩阵，保留大输入与多字节跨页断言。

使用默认断言模式运行两个持久化测试文件、两个分页函数、完整子代理执行器及 TUI 输出详情文件，得到 `128 passed in 20.43s`（该组同时覆盖子代理过滤修复）。旧文件不迁移，POSIX 实机未验证；最终 Windows 回归结果见[汇总报告](2026-10-16-windows_verification.md#2026-10-16-修复与验收进展)。
