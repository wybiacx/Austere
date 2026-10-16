# Windows PowerShell 环境下 Shift+Enter 换行失效

> **结案（2026-10-17）**：Windows VT 读取路径丢失 Shift 标记的代码缺口已修复并通过 Windows 自动化验证。
> 修复 commit：与本结案说明同一提交（父提交 `c98f7163`）。原始事件到主输入框换行/提交接线及相关测试共
> `238 passed`；全量 `6438 passed, 258 skipped`，Ruff 通过。修复在事件转成字符之前保留 Shift，
> 不改变普通 Enter、Ctrl+J、扩展编码及粘贴行为。用户实际终端的物理按键和非 Windows 实测仍未验证；
> 结案范围是已复现的代码缺口，不代表所有终端链路均支持 Shift+Enter。原诊断保留如下，修复详情见文末。

- 状态：未修复。已复现 Windows VT 读取路径丢失 Shift 标记，用户现场是否走这条路径还需确认。
- 记录日期：2026-10-17。
- 诊断基线：commit `1de93dcf6382e97c98ac3ae6330cb0192043be60`，Windows AMD64，Python 3.12，当前虚拟环境 `prompt_toolkit 3.0.53`。
- 下方原诊断保留当时的代码行号、复现及验证边界；后续进展见文末修复记录。当前输入行为以 [TUI 契约](../../tui_contract.md)为准。

## 现象与影响

用户反馈，在 Windows PowerShell 环境中按 Shift+Enter 无法换行。尚不清楚使用的终端产品和版本，也未确认按键后是提交消息还是没有反应。

复现中，带 Shift 修饰位的 Enter 事件被转换成普通 `ControlM`，没有触发主输入框的换行绑定。这可能把原本要换行的草稿直接提交。暂时可用 Ctrl+J 换行。

## 已验证事实与代码证据

### 两条 Windows 输入路径的行为不同

在当前依赖的 `prompt_toolkit/input/win32.py:80-89` 中，`Win32Input` 根据 `_is_win_vt100_input_enabled()` 选择 `Vt100ConsoleInputReader` 或 `ConsoleInputReader`。检测函数在 `:888-907` 尝试设置 `ENABLE_VIRTUAL_TERMINAL_INPUT`，不按 PowerShell 名称选择路径。

- 原生路径：Austere 在 [`input_compat.py:85-106`](../../../austere/tui/controls/input_compat.py#L85) 包装 `_event_to_key_presses`，从原始事件的虚拟键码和 `ControlKeyState` 提取 Shift，生成 `NativeShiftEnter`。
- VT 路径：依赖的 `Vt100ConsoleInputReader._get_keys`（`prompt_toolkit/input/win32.py:664-685`）只提取 `UnicodeChar`，不保留虚拟键码和修饰位。事件字符若是 `\r`，进入 VT parser 时就已经丢失了 Shift 信息。
- Austere 在 [`input_compat.py:57-85`](../../../austere/tui/controls/input_compat.py#L57) 为 VT parser 适配扩展序列。这个分支与原生修饰位适配互斥，不会补回丢失的 Shift 信息。
- [`input_keyboard.py:100-102`](../../../austere/tui/controls/input_keyboard.py#L100) 能识别独立的扩展 Shift+Enter 编码，但不能从单独的 `\r` 判断是否按了 Shift。
- 主输入框在 [`input_keys.py:318-329`](../../../austere/tui/controls/input_keys.py#L318) 检查 Shift 标记，有标记才插入换行；普通 Enter 不会触发这条绑定。

依赖行号对应本次安装的 3.0.53，不是仓库内源码链接。

### 最小复现

在 Windows 的项目虚拟环境中运行以下代码，用模拟的 `INPUT_RECORD` 调用实际依赖的转换函数。代码不读取物理键盘，也不调用真实控制台读取 API：

```python
from ctypes.wintypes import DWORD
from types import SimpleNamespace

from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.input.win32 import ConsoleInputReader, Vt100ConsoleInputReader
from prompt_toolkit.win32_types import INPUT_RECORD

from austere.tui.controls.input_compat import compatible_input, is_shift_enter

records = (INPUT_RECORD * 1)()
records[0].EventType = 1
event = records[0].Event.KeyEvent
event.KeyDown = 1
event.VirtualKeyCode = 13
event.ControlKeyState = 16
event.uChar.UnicodeChar = "\r"

reader = Vt100ConsoleInputReader.__new__(Vt100ConsoleInputReader)
keys = []
reader._vt100_parser = Vt100Parser(keys.append)
data = list(reader._get_keys(DWORD(1), records))
print("VT extracted:", repr(data))
with compatible_input(SimpleNamespace(console_input_reader=reader)):
    for chunk in data:
        reader._vt100_parser.feed(chunk)
    reader._vt100_parser.flush()
print("VT Shift+Enter recognized:", [is_shift_enter(key) for key in keys])

native = ConsoleInputReader.__new__(ConsoleInputReader)
with compatible_input(SimpleNamespace(console_input_reader=native)):
    print(
        "Native Shift+Enter recognized:",
        [is_shift_enter(key) for key in native._event_to_key_presses(event)],
    )
```

实测结果：

```text
VT extracted: ['\r']
VT Shift+Enter recognized: [False]
Native Shift+Enter recognized: [True]
```

### 既有测试及覆盖缺口

本次运行：

```powershell
uv run --no-sync pytest -q tests/tui/test_input_compat_win32.py tests/tui/test_input_compat.py tests/tui/test_input_shift_enter.py tests/tui/test_input_keyboard.py tests/tui/test_input_terminal.py --tb=short
```

结果：`177 passed in 1.26s`。

[`test_input_compat_win32.py:46-60`](../../../tests/tui/test_input_compat_win32.py#L46) 验证了原生 reader 能保留 Shift，但 [`test_input_compat_win32.py:70-76`](../../../tests/tui/test_input_compat_win32.py#L70) 的 VT 用例直接注入编码好的扩展序列。它没有测试 VT reader 收到字符为 `\r`、虚拟键为 Enter、修饰位含 Shift 的原始事件，所以这些测试通过不代表 Windows 物理按键可用。

## 原因分析与修复方向

Windows VT 路径在把事件转成字符时丢失了修饰位，而 Austere 保留 Shift 的处理只在原生路径生效。如果终端没有产生独立的扩展序列，Shift+Enter 就会被当成普通 Enter。这个机制已复现，但用户现场是否还有其他原因，尚未确认。

修复应在 Windows VT 事件转成字符之前保留还未丢失的 Shift+Enter 信息，并补上这条路径的回归测试。普通 Enter、Ctrl+J、扩展序列、粘贴和其他修饰键的行为都应保持不变。只改输入框绑定无法恢复丢失的信息；如果修饰位在更早的终端链路中就已丢弃，仍需终端发送可区分的编码，不能从普通 `\r` 猜测按键。

## 未决问题与验证边界

- 还需确认用户的终端产品、版本、Austere 启动方式和实际使用的 reader，并捕获现场 Shift+Enter 的原始事件或编码。
- 本次工具子进程检测到 `stdin.isatty() == True`，但 `_is_win_vt100_input_enabled() == False`，不能据此判断用户交互终端的情况。上面的复现直接调用了 VT 转换函数，没有实测现场输入路径。
- 目标终端是否支持扩展键盘协议、协商是否成功，均未确认。仅凭 PowerShell 或终端名称无法判断。
- 现有 [`keyboard_probe.py:28-32`](../../../tests/playground/keyboard_probe.py#L28) 要求 POSIX VT 输入，不能直接用来验证 Windows 物理按键。
- 本次只运行了最小复现和 177 项相关测试，未运行全量测试，也未修改生产代码。

## 修复记录（2026-10-17）

本节是后续修复进展；上文的“本次”及代码行号仍指原诊断基线。

### 修改

- `austere/tui/controls/input_compat.py` 在现有 VT 适配中为 Windows VT reader 增加实例级 `_get_keys` 包装，在字符提取之前识别带 Shift、无 Ctrl/Alt 的 Enter 按下事件（字符为 `\r`），发出 `NativeShiftEnter`，不重复发送普通回车。
- 按原 reader 的逐项读取顺序处理事件，发出标记前清理普通待决输入并保留协议响应隔离；括号粘贴内仍传递原字符，未增加合成转义序列。其他事件继续交给原提取器；退出、取消、异常及嵌套使用恢复原实例挂钩。
- 原生 reader、主输入框绑定、扩展序列 decoder 和终端协议协商均未改动。
- `tests/tui/test_input_compat_win32.py` 增加原始事件回归、修饰位及事件过滤、同批/跨批顺序、粘贴边界分片、待决输入及协议响应隔离、挂钩恢复和主输入框 KeyProcessor 接线测试。测试调用真实依赖 reader，只替换控制台系统调用，不读取物理键盘。
- 当前行为边界补充到 [TUI 契约](../../tui_contract.md#主输入框的-shiftenter-与键盘协议)。

### 验证与剩余边界

- 修复前新增回归按预期失败：只有普通 `ControlM`，没有 `NativeShiftEnter` 标记；同文件既有 17 项测试通过。
- 修复后，原诊断列出的五个相关测试文件共 `238 passed`，包括新增的 Windows 原始事件到主输入框换行/提交接线。
- 全量 `uv run pytest -q --tb=short`：`6438 passed, 258 skipped in 394.74s`。保留原有平台和能力跳过条件，未为本次修改新增跳过规则。
- `uv run ruff check .` 通过，`git diff --check` 通过。
- 尚未验证用户实际终端的物理按键，也未在非 Windows 平台重新运行测试。现场仍需确认终端产品、版本、启动方式及实际输入路径；不能以模拟事件测试替代现场验收。
- 现场验收输入 `A`、Shift+Enter、`B`、Ctrl+J、`C`，应在最后按 Enter 前保持草稿，随后提交一条 `A\nB\nC`；另检查多行粘贴。若事件进入应用前已经丢失 Shift 信息，仍使用 Ctrl+J 回退。
