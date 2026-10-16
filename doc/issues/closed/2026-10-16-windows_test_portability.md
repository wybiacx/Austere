# Windows 测试平台假设与环境前提不一致

> **结案（2026-10-16）**：按用户确认的 Windows 验收范围完成。修复 commit：与本结案说明同一提交（父提交 `67833c06`）。
> 测试平台假设已修正，原输入规模与行为断言保留；Windows 全量为 `6248 passed, 241 skipped`。
> 与原建议的差异：Windows Node／TS 外部验证按用户决定跳过，纯 Python 生成／结构检查保留，
> 非 Windows 门禁不变；符号链接创建使用已有能力 fixture，不提升权限或扩大错误捕获。
> 符号链接安全实测、POSIX 与物理终端仍是明确保留的覆盖缺口，并非已验证。原诊断保留如下。

- 状态：八类问题已复现，待处理，涉及测试写法、符号链接权限和依赖缺失。
- 发现日／记录日期：2026-10-16。
- 诊断基线：`fa941b7f202aba939a8843eb8270aa0730d2de32`；Windows 11 AMD64（10.0.26200），Python 3.12.11，pytest 9.0.3，Rich 15.0.0；默认 cp936，UTF-8 模式关闭。
- 来源：`issues/windows-test-portability.md`。旧目录已弃用且被 Git 忽略，原文件保留；以下结果在当前基线重新测得。
- 完整命令与覆盖范围见 [Windows 验证报告](2026-10-16-windows_verification.md)。

## 已测量的事实总览

本记录涉及 45 个失败、7 个 setup/teardown 报错用例（14 条 errors）。其余 6 个产品相关断言失败和 1 个管道超时见总报告。

| 类别 | 本次基线结果 | 失败原因或验证进度 |
|---|---:|---|
| 硬编码 POSIX 工具名／命令 | 28 failed | Windows 未注册测试调用的 bash，恢复与审批场景未按预期执行 |
| 超长参数 ID | 7 个用例，14 errors | setup/teardown 写环境变量失败，测试体未执行 |
| 创建符号链接权限缺失 | 11 failed | 创建链接失败，防逃逸断言尚未执行 |
| 在 Windows 使用 POSIX 最小环境 | 2 failed | 测试环境缺少 SYSTEMROOT；Windows 实现的白名单已包含它 |
| UTF-8 源码按默认编码读取 | 1 failed | CLI 创建断言已通过，随后源码扫描解码失败 |
| writer offset 测试字节数假设 | 1 failed | CRLF 比预期多 300 字节；对照读回文本完整 |
| Rich legacy Windows 超链接假设 | 1 failed | link 元数据保留，legacy 模式不输出 URL |
| Node.js／TypeScript 依赖缺失 | 1 failed | 停在依赖检查，尚未执行类型检查 |

<a id="posix-tool-names"></a>
## 1. 硬编码 POSIX 工具名／命令

API 三组测试分别失败 16、4、2 个参数组合，表现为 `counter.txt` 不存在或预期审批异常没有抛出；Host 工具输出用例断言失败。另单独复测四个审批交互用例和一个后台任务用例，得到 `5 failed in 157.08s`，均在等待事件时超过 30 秒。

代码中的平台假设集中在以下位置：

- [API 测试:18–36](../../../tests/api/test_regressions.py#L18)、[216–233](../../../tests/api/test_regressions.py#L216)、[313–319](../../../tests/api/test_regressions.py#L313) 使用 `bash`、`printf` 和 POSIX 引用。
- [Host 交互输入:8](../../../tests/host/test_stdio_interactions.py#L8) 及 [第 33–37 行断言](../../../tests/host/test_stdio_interactions.py#L33) 固定使用 `bash`；其余失败等待位置为第 71、114、128 行。
- [Host 后台任务输入:10–17](../../../tests/host/test_stdio_tasks_plan_model.py#L10) 为 `bash` + `sleep 30`，第 44 行等待 `task.started`。
- [Host 输出测试:52–64](../../../tests/host/test_stdio_turns.py#L52) 同样输入并断言 `bash`。
- [provider.py:20–27,51–97](../../../austere/core/tools/implementations/shell/provider.py#L20) 在 Windows 注册 `shell`；[composite.py:32–36](../../../austere/core/tools/providers/composite.py#L32) 对不存在的原名返回 `unknown tool 'bash'`。

复现命令：

```powershell
uv run --no-sync pytest tests/api/test_regressions.py tests/host/test_stdio_interactions.py tests/host/test_stdio_tasks_plan_model.py::test_list_and_kill_a_background_task tests/host/test_stdio_turns.py::test_tool_turn_maps_tool_events --assert=plain -q --tb=short
```

修复时需要一起适配工具名、命令语法、引用和相关断言，让 Windows 真正执行恢复、审批和任务生命周期场景。

<a id="long-nodeids"></a>
## 2. 超长参数 ID 超过 Windows 环境变量上限

七个 nodeid 长度分别为 40102、40105、40107、60069、100085、90085、100093，setup 和 teardown 都出现 `ValueError: the environment variable is longer than 32767 characters`。

[compact 参数:37–39](../../../tests/app/test_repl_compact_transcript.py#L37)、[TTS 参数:220–224](../../../tests/core/skills/minimax_tts/test_synthesize.py#L220)、[ANSI 参数:260–274](../../../tests/tui/test_ansi_output.py#L260) 直接使用大字符串参数，未指定短 `ids`。pytest 9.0.3 的本机 `_pytest/runner.py:198–210` 将完整 nodeid 写入 `PYTEST_CURRENT_TEST` 时触发了上限。

```powershell
uv run --no-sync pytest tests/app/test_repl_compact_transcript.py::test_manual_compact_always_summarizes_full_tool_results tests/core/skills/minimax_tts/test_synthesize.py::test_invalid_text tests/tui/test_ansi_output.py::test_decoder_checks_cancellation_inside_large_inputs --assert=plain -q --tb=no -rN
```

单独执行这三个函数时，还在下一个 TTS 短 ID 用例的 setup 阶段出现了 `previous item was not torn down properly`，结果为 `5 passed, 15 errors`。这次选择顺序多触发了一条错误；超长 ID 仍有七个，完整关联文件运行仍按 14 errors 统计。

对照实验用临时 pytest 插件，在 collection 后为长度超过 32700 的 nodeid 换上短标签。原参数和断言不动，三个函数得到 `13 passed in 3.20s`。

建议为大参数提供短而稳定的 `ids`，保留边界输入，并检查 setup/call/teardown 均能完成。

<a id="symlink-privilege"></a>
## 3. 符号链接创建权限

11 个用例均在创建链接时遇到 WinError 1314，尚未执行对应安全或读取断言。

| 测试位置 | 数量 | 代码证据 |
|---|---:|---|
| 应用输出详情的四个 symlink 测试函数 | 7 | [test_output_details.py:44–77](../../../tests/app/test_output_details.py#L44)、[第 146 行](../../../tests/app/test_output_details.py#L146) |
| skill resource 的两个防逃逸场景 | 2 | [test_skill_resources.py:114](../../../tests/core/resources/test_skill_resources.py#L114)、[第 142 行](../../../tests/core/resources/test_skill_resources.py#L142) |
| web resource 越界链接 | 1 | [test_web_resources.py:52](../../../tests/core/resources/test_web_resources.py#L52) |
| 截图输出预检的 symlink 参数 | 1 | [test_screenshot.py:456](../../../tests/core/skills/chrome_screenshot/test_screenshot.py#L456) |

已有的 [create_symlink fixture:38–50](../../../tests/conftest.py#L38) 会处理明确的能力缺失，以上测试却直接调用 `symlink_to`。

运行总报告中的相应文件即可复现，也可单独运行 `tests/app/test_output_details.py::test_subagent_reader_rejects_escape_and_missing_reads_do_not_create_store`。

建议统一使用能力检查，并在具备符号链接权限的 Windows 环境补跑安全断言。本次未提升权限或启用开发者模式。

<a id="minimal-environment"></a>
## 4. 截图缓存测试使用 POSIX 最小环境

`test_documented_check_survives_distinct_runtime_cleanup` 的 `linux_default-True` 和 `custom-True` 失败，Playwright 导入链报 WinError 10106。

[test_cache.py:12](../../../tests/core/skills/chrome_screenshot/test_cache.py#L12) 直接导入 POSIX 实现，[第 57–67 行](../../../tests/core/skills/chrome_screenshot/test_cache.py#L57) 用其最小环境启动 Windows 子进程。Windows 自身白名单 [windows.py:168–205](../../../austere/core/tools/implementations/shell/windows.py#L168) 已包含 `SYSTEMROOT`。

对照使用相同的 POSIX 最小环境运行 `python -c "import asyncio"`：`SYSTEMROOT` 未设置时退出 1、出现 10106；仅补回该变量后退出 0。实验只记录变量是否存在。

复现命令为 `uv run --no-sync pytest tests/core/skills/chrome_screenshot/test_cache.py --assert=plain -q --tb=short`。

建议分别测试 POSIX 文档示例和 Windows 原生缓存场景，保留最小环境限制，以及跨 runtime 清理后缓存仍然存活的断言。

<a id="default-encoding"></a>
## 5. 独立 CLI 测试使用默认文本编码

`test_standalone_copy_create_help_and_no_runtime_dependency` 报 `UnicodeDecodeError: 'gbk' codec can't decode byte 0xae in position 382`；开启 UTF-8 模式后，同一测试得到 `1 passed in 0.29s`。

[test_cli.py:31–49](../../../tests/core/skills/research_graph/test_cli.py#L31) 已通过 help、创建和文件存在断言，随后使用未指定编码的 `p.read_text()` 扫描 UTF-8 源码，在此处失败。

```powershell
uv run --no-sync pytest tests/core/skills/research_graph/test_cli.py::test_standalone_copy_create_help_and_no_runtime_dependency --assert=plain -q --tb=short
uv run --no-sync python -X utf8 -m pytest tests/core/skills/research_graph/test_cli.py::test_standalone_copy_create_help_and_no_runtime_dependency --assert=plain -q --tb=short
```

读取源码时应显式使用 UTF-8，避免依赖用户的全局编码设置或忽略解码错误。

<a id="writer-byte-count"></a>
## 6. writer offset 测试的字节数假设

原用例在文件大小断言失败。对照保留了 300 行、每行 499 个 `x` + LF 的 Python 文本输出与增量读取：文件实际为 150300 字节，含 300 个 CRLF，比预期 150000 字节多 300 字节；读回文本完整等于原文。该对照没有加入原测试的竞争线程。

[test_bash_output_decoding.py:126–158](../../../tests/core/tools/test_bash_output_decoding.py#L126) 使用子进程文本 stdout，却按每行 500 字节断言大小；[runner.py:137–174](../../../austere/core/tools/implementations/shell/runner.py#L137) 按字节偏移读取，并将 CRLF 正常归一化。

运行 `tests/core/tools/test_bash_output_decoding.py::test_foreground_incremental_reads_do_not_move_the_writers_offset` 可复现。

建议明确压力测试输入的字节表示，保留竞争条件、文件大小和完整内容断言。与[持久化换行缺陷](2026-10-16-windows_output_newline_pagination.md)相比，这里的问题出在测试预期，读取端已完整返回文本。

<a id="rich-terminal-mode"></a>
## 7. Rich legacy Windows 终端模式

原测试第 156 行要求 URL 与 Home 序列时失败。对相同链接 Segment，原生 Rich `Console` 和 Austere `create_console` 默认都检测为 `legacy_windows=True`，输出没有 URL；显式设为 False 后，两者都有 URL。

[test_console.py:146–157](../../../tests/tui/test_console.py#L146) 未指定 legacy 模式，却无条件断言 URL。此前的 Style 等值、身份、link/meta 和缓存不污染断言均已通过。Rich 15.0.0 本机 `rich/style.py:712–717` 只在非 legacy 模式输出链接控制序列。

运行 `tests/tui/test_console.py::test_console_serialization_preserves_source_segments_and_style_data` 可复现。

建议明确终端模式，分别检查两种模式的预期输出。物理 Windows 终端的超链接行为仍待实测。

<a id="node-dependency"></a>
## 8. Node.js 与 TypeScript 依赖缺失

PATH 中 Node.js、npm 均不可用，严格检查停在 `Install Node.js to check the Host TypeScript example.`。本地 `node_modules/typescript/bin/tsc` 和 `node_modules/@types/node/package.json` 也不存在；两个 Node 运行测试按既有条件 skip。

[test_typescript_types.py:48–72](../../../tests/host/test_typescript_types.py#L48) 要求严格检查必须运行，Node 运行测试则允许在缺少环境时跳过。

复现命令为 `uv run --no-sync pytest tests/host/test_typescript_types.py --assert=plain -q --tb=short`。

需要先准备 Node.js，再按 [Host TypeScript 验证说明](../../host_protocol.md#host-typescript) 安装锁定依赖、执行检查。本次未安装依赖、改变 PATH 或调整 skip 条件，类型检查尚未运行。

## 统一未决问题与验收边界

本次只复核旧记录，产品、测试断言、参数和跳过条件均未改动；临时对照单列，不计入基线通过数。后续需在符号链接权限、Node.js 和真实终端等条件齐备的 Windows 环境补验，并运行 POSIX 回归。修复应保留原有输入规模和断言，避免用删减测试或无条件 skip 掩盖失败。

## 2026-10-16 修复进展

- API／Host 改用共享的 Python 脚本命令辅助设施，适配平台工具名与调用语法；保留真实执行、恢复、审批、后台任务及通知断言。
- 三个大输入参数化测试添加短 ID，不改变输入规模。
- 符号链接创建统一使用已有能力 fixture，未扩大错误捕获；本机缺少能力的安全断言仍未执行。
- POSIX 文档缓存环境测试与 Windows 原生测试分开；Windows 覆盖 LOCALAPPDATA、home 回退、自定义缓存及最小环境开关，不修改产品环境白名单。
- 源码扫描显式 UTF-8；writer 压力测试输出固定 LF 字节，保留竞争线程与文件大小／完整内容断言；Rich 序列化显式覆盖 legacy 和非 legacy。
- 按用户决策，Windows 跳过严格 TS 检查与两个 Node 运行测试；三个纯 Python 生成／结构测试仍运行，非 Windows 门禁不变。此项是验收策略调整，不是 TS 检查通过。

API／Host 与命令辅助设施定向验证为 `54 passed in 42.53s`；缓存、资源、分页、writer、Rich 和符号链接 fixture 等关联文件为 `197 passed, 22 skipped in 12.66s`。这些组与其他记录有交集，不能相加为唯一用例数。

全量另发现三处同类平台假设：通知测试硬编码 POSIX Path 字符串，审批框两个别名用例使用本机分隔符却固定预期 POSIX 结果。已补充修复 `tests/app/test_notices.py` 和 `tests/tui/test_approval_frame_body.py`，后者显式验证两种平台路径语义，不增加跳过或修改产品逻辑。最终 Windows 全量为 `6248 passed, 241 skipped in 335.48s`。

本轮未安装 Node／npm、调整权限或使用 WSL。符号链接安全实测、POSIX 与物理终端仍待补验；完整结果见[汇总报告](2026-10-16-windows_verification.md#2026-10-16-修复与验收进展)。
