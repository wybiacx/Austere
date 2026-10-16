# Windows shell 捕获端 UTF-8 与命令输出编码不一致

- 状态：中文乱码已确认，未修复。
- 记录／本次确认日期：2026-10-16；旧来源未注明原始发现日，文件名采用本次确认日。
- 诊断基线：`fa941b7f202aba939a8843eb8270aa0730d2de32`；Windows 11 AMD64（10.0.26200），Python 3.12.11，默认文本编码 cp936、UTF-8 模式关闭。
- 实测后端：PowerShell 7.6.6、Windows PowerShell 5.1.26100.9711、`cmd.exe`。
- 来源：`issues/windows-shell-utf8-output.md`。旧目录已弃用且被 Git 忽略，原文件保留。
- 汇总：[Windows 验证报告](../closed/2026-10-16-windows_verification.md)。

## 已测量的事实

命令输出与捕获端使用了不同编码。下表在 `minimal_env=False` 和 `True` 下结果相同：

| 后端与输入 | 前台 | 后台 |
|---|---|---|
| PowerShell 7：`Write-Output "你好，世界！"` | 乱码，退出码 0 | 未测该输入 |
| Windows PowerShell 5.1：相同输入 | 乱码，退出码 0 | 未测该输入 |
| 两种 PowerShell：`python -c "print('你好，世界！')"` | 乱码，退出码 0 | 乱码，`exited with code 0` |
| cmd：`echo 你好，世界！` | 乱码，退出码 0 | 未测该输入 |

乱码包含 U+FFFD 替换字符。捕获三个后端直接输出的原始字节后，按 cp936 解码均能还原输入，按 UTF-8 解码则失败。这是本机测得的编码，其他 Windows 环境可能不同。

现有 `tests/core/tools/test_shell_server.py` 得到 `18 passed in 1.09s`，未检出上述实机乱码。旧报告使用的路径为 `tests/test_shell_server.py`，其中 31 个 shell 测试、2057 个全量通过的数字属于历史版本。

## 代码证据与根因

- [windows.py:260–276](../../../austere/core/tools/implementations/shell/windows.py#L260)：PowerShell 直接使用 `-Command` 执行原始正文，cmd 使用 `/d /s /c`；未采用旧报告中的 Base64、临时 `.ps1` 或双 PowerShell 包装。
- [windows.py:202–234](../../../austere/core/tools/implementations/shell/windows.py#L202)：构造环境时未统一输出编码。
- [runner.py:118–144](../../../austere/core/tools/implementations/shell/runner.py#L118)：收到的字节固定按 `decode('utf-8', errors='replace')` 解码。
- [runner.py:232–246](../../../austere/core/tools/implementations/shell/runner.py#L232)：向子进程传递输出文件描述符；父侧文件对象的 `encoding='utf-8'` 不会转换子进程写出的字节。
- [windows.py:303–327](../../../austere/core/tools/implementations/shell/windows.py#L303)：后台直接将输出重定向到日志，仅设置 Python 无缓冲；[background.py:29](../../../austere/core/tools/implementations/shell/background.py#L29) 复用同一 UTF-8 解码函数。

## 当前语义与旧方案记录的区别

两种 PowerShell、两种 minimal_env 配置下，本次测到：

| 输入／检查 | 当前结果 |
|---|---|
| `cmd /c exit 7`，前台／后台 | 分别为 `exit code: 1`／`exited with code 1`，没有误报 0 |
| `Write-Error boom`，前台 | 退出码 1 |
| `Write-Output before; exit 7`，前台 | 输出 before，退出码 7 |
| `param($x="ok") Write-Output $x` | 输出 ok，退出码 0 |
| `using namespace System.Text; Write-Output ([StringBuilder]::new("ok").ToString())` | 输出 ok，退出码 0 |
| `$PSScriptRoot`、`$PSCommandPath` 的布尔值 | False / False |
| `Write-Output ok # ` 后追加 25000 个 ASCII 字符 | 输出 ok，退出码 0 |
| `process { Write-Output process }` | 两者退出码均为 0、未报解析错误；7 输出 process，5.1 未捕获到正文 |

cmd 的 `exit /b 7` 在前后台、两种环境配置下均报告退出码 7。

旧报告还记录了几次修复尝试的副作用：注入代码破坏脚本头、Base64 膨胀、双进程 `-File` 误报成功，以及临时脚本改变路径上下文。当前实现未采用这些方案，上表所测场景也未复现相应回归。完整语义矩阵仍有缺项，见“未决问题”。

## 复现方法

1. 创建 `TemporaryDirectory` 作为 workspace，以 Windows shell 实现 `configure(mode='host', workspace=[...], minimal_env=...)` 配置。
2. 分别执行上述命令，通过 `shell(..., timeout=10)` 读取前台结果。
3. 后台使用 `run_in_background=True` 启动，在诊断进程中对任务进程 `wait(timeout=10)` 后调用 `shell_output`；最后调用 `shell_kill` 清理注册和日志。
4. 当前自动选择优先 pwsh。验证 5.1 时，仅在诊断进程替换 `_command_argv` 的可执行文件为 `powershell.exe`，保留原 `-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command` 参数；cmd 同理使用原参数。环境编码、用户正文和产品文件保持不变。
5. 原始字节对照用 `subprocess.run(argv, capture_output=True, timeout=10)`，比较 `stdout.rstrip(b'\r\n').decode(...)` 与中文输入，只报告匹配布尔值。实验未输出敏感环境值，临时脚本不入库。

现有测试复现命令：

```powershell
uv run --no-sync pytest tests/core/tools/test_shell_server.py -q --tb=short
```

## 修复方向与验收建议

统一命令输出与捕获端的编码，同时保持 PowerShell 语法、退出码、执行上下文、长命令和前后台一致性。注入脚本头尾或改用临时 `-File` 都曾引入兼容性问题，需要重点检查。验收应覆盖显式 `exit N`、非终止错误、两种 PowerShell、cmd、minimal_env 和后台增量读取。

## 未决问题

- cmd 的 Python `-c` 探针未捕获到正文，编码验证未完成，命令引用行为仍需排查。
- 未验证 `using module`、`#requires`、全部命名块、相对模块路径、超时／kill 后完整进程树清理，以及用户显式设置不同编码时的兼容性。
- Windows PowerShell 5.1 的 `process` 输入没有正文，原因尚未确认。
- 补丁尚未实施，完整全量及 POSIX 回归待运行。
