# Windows PowerShell 环境下 Shift+Enter 换行失效

> **结案（2026-10-17，按用户要求）**：物理按键对照已定位到 Windows Terminal 控制台输入侧
> VT 转换丢失修饰位；生产实现清除该输入模式位，同时保留现有 VT parser，并补齐原生键盘和鼠标适配。
> 后续复核修正了 Ctrl+Shift+Delete 与鼠标松开自动复制回归。输入与选择复制测试 `361 passed`，
> 全量 `6519 passed, 258 skipped`，Ruff 及补丁检查通过。本轮修复与结案说明同一提交（父提交 `28074acd`）。
> 结案依据为现场对照与源码回归，不将其写成最终生产版本的物理验收；真实剪贴板、非 Windows 及
> 安装产物验证的剩余边界保留在文末。临时探针、原始报告及本轮新增的 wheel 输入检查已按要求删除。
>
> 以下结案说明及原诊断保留为上一轮修复的历史记录，不代表当前处置状态。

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

## 重新打开后的物理对照与修复（2026-10-17）

### 现场证据

用户先确认了两个命令入口不同，随后在 Windows Terminal 中明确运行项目的
`.venv\Scripts\austere.exe`，Shift+Enter 仍直接提交。因此不能以用户级安装陈旧解释此对照。

经用户授权，临时诊断程序使用生产 `ReplInputController`、真实控制台读取和内存历史，分别运行
现有模式与仅清除输入侧 VT 转换位的实验模式。报告记录 Python/模块路径、reader、原始事件、
模式、协议输出及提交内容；使用项目源码和 `prompt_toolkit 3.0.53`，不连接模型。

| 终端与模式 | 实际输入 | 提交结果 |
|---|---|---|
| Windows Terminal，raw mode `1008` | Shift+Enter 到达 reader 时为 `vk=0, modifiers=0, char=CR` | 两条：`A`、`B\nC` |
| Windows Terminal，raw mode `496` | Shift+Enter 保留 `vk=13, modifiers=16, char=CR` | 一条：`A\nB\nC` |
| VS Code，raw mode `1008` | Kitty 查询、push flag 1、确认成功，Shift+Enter 为 `ESC[13;2u` | 一条：`A\nB` |
| VS Code，raw mode `496` | 同样保留 Kitty 编码，同时普通文字和 Enter 可作为原生事件到达 | 一条：`A\nB` |

`1008` 与 `496` 只差 `ENABLE_VIRTUAL_TERMINAL_INPUT`（`0x200`）。四个阶段均为
`Vt100ConsoleInputReader`，报告未丢弃事件且控制台模式正常恢复。VS Code 的 Ctrl+J 被宿主快捷键
截获，故该端改测 `A → Shift+Enter → B → Enter`；不把宿主拦截记为应用回归，也不要求修改用户快捷键。
当时报告为 `terminal-keyboard.json`、`vscode-keyboard.json`，后按用户要求删除；关键事件与结果保留于上表，不提交原始按键记录。

这些事实确认：上一轮只在 Python reader 提取字符前保留 Shift 仍然太晚；Windows Terminal 的
控制台 VT 转换已先把它丢掉。VS Code 能工作是因为扩展编码另行携带了修饰位。

### 本轮生产修改与自动验证

- `controls/input_compat.py` 在当前 Windows VT 输入实例的 raw-mode 生命周期内清除输入侧 VT 位，
  检查系统调用结果，按嵌套顺序恢复原模式。不改变输出侧 VT，不替换输入所有者。
- 保留既有 parser、协议响应隔离及括号粘贴；原生 Shift+Enter 使用独立标记。补齐导航键、修饰键、
  F 键及原生鼠标事件的分发；F 键保持既有 VT 模型的 Shift/Ctrl 命名，不直接照搬原生转换器丢失修饰位的行为。
- `tests/tui/test_input_compat_win32.py` 增加现场最小事件、模式切换及恢复、实际 KeyProcessor、
  粘贴与响应隔离、功能键修饰、鼠标布局处理、Application 暂离/恢复、取消/异常及首次渲染失败回归。
- 全量源码测试曾得到 `6514 passed, 258 skipped`；该次包含后续按用户要求删除的临时探针测试及
  新增的 wheel 输入检查测试。删除这些辅助项后，保留的五个输入测试文件为 `299 passed`，Ruff 和
  `git diff --check` 通过。生产代码在两次验证之间未改变。
- 按用户明确要求，删除临时诊断程序及配套测试，撤回 `scripts/check_wheel_runtime.py` 的 Windows
  input 检查，停止纯 Python/Cython wheel 验证。此次交付不声明安装产物验证完成；用户现有安装未替换。
- 当前运行约束以 [TUI 契约](../../tui_contract.md#主输入框的-shiftenter-与键盘协议)为准。

### 保留的验证边界

实验模式已证明换行机制，但不代表本轮完整生产适配的所有功能已经实测。若进行后续物理复验，可直接运行项目生产入口，
不再依赖临时探针：两端输入 `A → Shift+Enter → B → Enter`，应仅在最后提交一条 `A\nB`；
Windows Terminal 另测 Ctrl+J。还需检查方向键/删除、常用修饰键、多行粘贴、滚轮/选择，以及退出后
PowerShell 输入恢复。最终生产版本的物理验收、非 Windows 实测与安装产物验证仍是明确缺口。

## Review 与鼠标拖选回归复核（2026-10-17）

用户随后反馈 review 指出 Ctrl+Shift+Delete 丢失 Shift，并报告本轮修改导致鼠标选中自动复制失效。
两项均通过新增回归复现，均属于原生事件路径新增后暴露的语义差异：

- `ConsoleInputReader._event_to_key_presses` 的 Ctrl+Shift 表遗漏 Delete；输入 `vk=46, modifiers=0x18`
  得到 `ControlDelete`，而 VT 的 `ESC[3;6~` 得到 `ControlShiftDelete`。适配层补回该映射，并覆盖
  左/右 Ctrl 与 Alt 组合，不再退化为默认删除单词操作。
- `ConsoleInputReader._handle_mouse` 将原生“当前没有按钮按住”的松开记录转换为
  `MOUSE_UP + MouseButton.NONE`。`ChatSelection._handle_drag` 只在 `LEFT/UNKNOWN` 松开时结束选择
  并提交复制，故既不会复制，也不会及时清除选择。先前布局测试只检查事件类型和坐标，漏查按钮语义。
- 输入适配层将此种松开归一为 `MouseButton.UNKNOWN`，沿用既有未知按钮释放的处理；
  `MOUSE_MOVE + NONE` 仍表示在终端外释放并取消选择，不改 UI 的取消判断或剪贴板实现。

新增测试使用真实 Application 绘制和选择状态，将模拟原始鼠标记录送入 reader、KeyProcessor、
布局处理、选择范围和复制队列，仅替换系统剪贴板写入；覆盖同批/跨批拖动松开、单击、右键、
终端外释放后取消，断言复制正文、选择结束、草稿和待提交队列不变。

修复后输入与选择复制相关七个文件 `361 passed`；全量 `6519 passed, 258 skipped in 399.60s`，
Ruff 和补丁空白检查通过。未恢复已删除的临时探针，未执行 wheel 验证。测试证明代码链路到达复制接口，
不替代真实终端和系统剪贴板复验。用户随后要求更新记录、移回 `closed/` 并提交，故按此范围结案，
不将该指示记作新增的物理验收结果。
