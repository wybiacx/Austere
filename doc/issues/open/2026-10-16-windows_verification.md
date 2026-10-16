# Windows 历史问题复核与归档报告

- 状态：验证与归档完成，关联问题保留在 `open/` 待修复。本报告汇总验证结果。
- 来源发现日／本次记录日期：2026-10-16。
- 诊断基线：`fa941b7f202aba939a8843eb8270aa0730d2de32`，开始验证时工作区干净。
- 平台：Windows 11 AMD64（10.0.26200），Python 3.12.11，pytest 9.0.3，Rich 15.0.0；默认编码 cp936，Python UTF-8 模式关闭。
- 后端：PowerShell 7.6.6、Windows PowerShell 5.1.26100.9711、cmd；Node.js／npm 不可用，符号链接创建返回 WinError 1314。
- 来源：旧 `issues/` 中全部六份 `windows-*.md`。旧目录已弃用且被 Git 忽略，原文件保留，新记录使用独立链接。
- 本文记录本次诊断；后续行为以[运行时参考](../../agent_reference.md)及其专题为准。

## 结论与来源对应

当前 Windows 环境确认了三类产品问题：输出持久化换行不保真、shell 中文乱码、子代理遗漏 `shell_output` 过滤。此外还复现了 Host 测试阻塞和八类测试兼容性、环境问题。所有问题均待处理，暂无可移入 `closed/` 或 `wontfix/` 的记录。

| 旧来源（相对于旧 issues 目录） | 本次结论与新记录 |
|---|---|
| `windows-output-newline-pagination.md` | 5 个原测试失败，落盘字节和摘要差异复现；详见[输出换行](2026-10-16-windows_output_newline_pagination.md)。旧记录中的 pytest diff 卡顿未重新验证。 |
| `windows-shell-utf8-output.md` | 三个真实后端均出现中文编码错配；详见[shell UTF-8 输出](2026-10-16-windows_shell_utf8_output.md)。当前实现未采用旧文中的包装方案。 |
| `windows-subagent-shell-output-filter.md` | 工具表和直接 invoke 均遗漏 `shell_output`；详见[子代理过滤](2026-10-16-windows_subagent_shell_output_filter.md)。命令执行和跨 run 读取能力未验证。 |
| `windows-host-transport-test-deadlock.md` | 原用例 15 秒超时，工作线程阻塞在 `os.write`；详见[Host 管道测试](2026-10-16-windows_host_transport_test_deadlock.md)。加入消费者后，诊断对照正常结束。 |
| `windows-test-portability.md` | 八类现象均复现，涵盖测试写法、能力缺失和依赖前提；详见[测试兼容性与环境前提](2026-10-16-windows_test_portability.md)。 |
| `windows-test-suite-2026-10-16.md` | 旧全量统计属于 `3b0ece5d`。本报告另列当前基线的定向复测结果。 |

旧方案的历史风险和本次未复测的内容，分别列在各记录的差异说明与未决章节中。

## 当前测试基线

本次运行了 19 个完整关联测试文件，并将 Host transport 的 17 个用例分为正常组和阻塞单例。完整 `uv run pytest` 未运行，旧文的 6204 个全量用例也未重新核对。

| 执行组 | 通过 | 断言／测试失败 | 原有条件跳过 | 准备／清理报错用例 | 外部硬超时 |
|---|---:|---:|---:|---:|---:|
| 19 个关联文件 | 440 | 51 | 10 | 7（14 条 errors） | 0 |
| Host transport 的其余用例 | 16 | 0 | 0 | 0 | 0 |
| Host transport 阻塞单例 | 0 | 0 | 0 | 0 | 1 |
| 本次覆盖合计 | **456** | **51** | **10** | **7** | **1** |

共 525 个用例：`456 + 51 + 10 + 7 + 1`。补充复跑和对照实验单独记录。

第一组实际输出为：

```text
51 failed, 440 passed, 10 skipped, 14 errors in 209.12s (0:03:29)
```

七个超长参数 ID 用例各在 setup、teardown 报一次错误，共 14 条。Host 其余组为 `16 passed, 1 deselected in 0.26s`，唯一 deselected 用例已在独立进程中运行，15 秒后超时。

51 个失败中，5 个来自持久化换行、1 个来自子代理过滤，其余 45 个属于测试兼容性和环境问题。shell 乱码由额外的实机诊断发现。

## 可复现的执行命令

第一条命令运行上述 19 个文件。使用 `--no-sync` 复用现有环境，未安装或同步依赖：

```powershell
uv run --no-sync pytest tests/api/test_regressions.py tests/app/test_output_details.py tests/app/test_repl_compact_transcript.py tests/app/test_subagent_executor.py tests/core/resources/test_skill_resources.py tests/core/resources/test_web_resources.py tests/core/skills/chrome_screenshot/test_cache.py tests/core/skills/chrome_screenshot/test_screenshot.py tests/core/skills/minimax_tts/test_synthesize.py tests/core/skills/research_graph/test_cli.py tests/core/tools/test_bash_output_decoding.py tests/host/test_stdio_interactions.py tests/host/test_stdio_tasks_plan_model.py tests/host/test_stdio_turns.py tests/host/test_typescript_types.py tests/tui/test_ansi_output.py tests/tui/test_console.py tests/tui/test_output_details.py tests/core/tools/test_shell_server.py --assert=plain -q --tb=no -rN
uv run --no-sync pytest tests/host/test_transport.py -k "not test_modes_leave_only_below_half_the_soft_limit" --assert=plain -q --tb=short
uv run --no-sync python -c "import subprocess,sys; subprocess.run([sys.executable,'-m','pytest','tests/host/test_transport.py::test_modes_leave_only_below_half_the_soft_limit','--assert=plain','-q','--tb=short','-o','faulthandler_timeout=5'],timeout=15)"
```

`--assert=plain` 关闭断言重写，避开巨型失败 diff，保留原输入与断言。`--tb=no -rN` 缩短输出，具体失败位置另用局部 `--tb=short` 或临时 pytest hook 采集；后者只输出失败阶段和简短函数名。测试断言、参数及平台条件均未改动，默认参数下的完整套件仍待运行。

## 补充实测与对照

- 两种持久化存储写入 `"中文\n" * 30000` 后，文件中均有 30000 个 CRLF，工具输出摘要与文件字节不符。
- 三个 shell 后端的直接中文输出可按 cp936 还原，按 UTF-8 解码则失败。两种 PowerShell 的 Python 中文输出在前后台、两种 minimal_env 配置下均乱码；现有 shell 测试仍为 `18 passed`。
- 当前 PowerShell 对 `cmd /c exit 7` 返回非零，对 `Write-Error boom` 返回 1，对显式 `exit 7` 返回 7。这些场景未复现历史双 PowerShell 方案的误报成功。
- 子代理过滤后 execution 工具列表为 `['shell_output']`；对不存在任务 ID 的调用穿过名称过滤，到达后台工具。
- Host 管道容量为 4096 字节，消息合计 4476 字节。加入并发消费者后，全部字节在 5 秒上限内传完，模式和 pending bytes 条件保持成立。
- 单独运行超长 ID 三函数时，多触发了一次后续用例 setup 错误。在诊断进程内仅缩短超长 nodeid，保留原参数与断言，结果为 `13 passed`。详细统计见兼容性记录。
- POSIX 最小环境仅补回 `SYSTEMROOT` 后，`import asyncio` 从退出 1、WinError 10106 变为退出 0；实验未记录变量值。
- 独立 CLI 测试开启 `-X utf8` 后得到 `1 passed`。
- writer 对照文件为 150300 字节，含 300 个 CRLF，增量读回文本完整；该对照未加入原压力测试的竞争线程。
- Rich 原生和 Austere console 表现一致：默认 legacy 模式无 URL，显式非 legacy 模式有 URL。链接元数据仍保留。

对照修改仅在诊断进程中生效，产品和测试文件未改动，临时脚本未入库。修复验收需另行运行原测试。

## 后续处理顺序建议

1. 修复原文保真和 shell 编码协议，同时检查退出码、脚本语法与执行上下文，避免重现旧包装方案的兼容性问题。
2. 补齐子代理 Windows 工具名称过滤，验证 schema 和直接调用两条路径。
3. 为 Host 管道测试添加消费者，缩短超长参数 ID，让测试能够正常结束。
4. 修正跨平台测试假设，补齐 Node.js、符号链接权限等前提，保留原安全与行为断言。

## 归档检查

- 六份新记录采用日期＋小写下划线命名，包含状态、日期和提交／平台基线；原索引条目保留。
- 检查六份记录及索引共 7 个文档，67 个本地链接的目标和锚点均有效，代码行锚点未越界。
- 对同 20 个测试文件独立执行 `--collect-only -q`，得到 `525 tests collected in 0.78s`，与分类合计一致。
- `git diff --check` 通过；新增文档无尾随空白，均有末尾换行。

## 覆盖边界

- 本次为定向复测。旧文中的 5923 passed、222 skipped 保留为历史全量结果。
- 本次未安装 Node.js／npm 或依赖，未提升权限、启用开发者模式或改变系统终端配置。严格 TypeScript 检查及相关符号链接安全断言仍待补验。
- 真实物理终端、剪贴板、PTY、OS sandbox、Chromium 和 POSIX 实机均未验证；相关 skip 按覆盖缺口记录。
- shell 完整语义、相对模块解析和进程树清理等缺项见对应记录。
- 本次仅新增六份诊断记录、更新索引，未修改产品代码、测试、依赖或旧来源，未提交 Git。
