# Windows VT 输入未合并 UTF-16 代理对，导致消息提交时 UTF-8 编码失败

- 状态：已复现，未修复；用户原窗口的输入后端和粘贴方式尚未确认。
- 记录／发现日期：2026-10-17。
- 诊断基线：`1de93dcf6382e97c98ac3ae6330cb0192043be60`，项目版本 `0.8.261017`。
- 复现环境：Windows AMD64，Python 3.12.11，工作区 `.venv` 中的 prompt_toolkit 3.0.53。
- 问题范围：终端输入、消息提交和历史持久化，与 shell 子进程输出的 UTF-8 解码无关。

## 用户现象与日志证据

用户在另一个 Austere 窗口提交 shell 测试 prompt。文本中含有补充平面表情字符，提交时报错，回合未能正常启动：

```text
'utf-8' codec can't encode characters in position 490-491: surrogates not allowed
```

本机日志 `~/.austere/logs/austere.log` 在 `2026-10-17T00:46:58` 记录了相同的异常位置和原因，调用链如下：

```text
AgentSession._run_turn
  → run_react_v2 → _run_current_react
  → GraphEngine.run:195 → _checkpoint
  → checkpoint_run → save_checkpoint → save_run_projection
  → _encode_run → _history_entity:1450 → _stable_hash:1526
UnicodeEncodeError: 'utf-8' codec can't encode characters in position 490-491: surrogates not allowed
```

首次异常发生在模型节点执行前的 checkpoint；模型和 shell 命令都还没有执行。处理异常时，`_finish_turn` 再次保存同一份历史，仍然失败。`490-491` 指待编码字符串中的位置，不是源码行号，也不能直接对应原始 prompt 的字符偏移。

## 已测量的事实

### 合法字符与代理对对照

直接调用 `_stable_hash({"content": text})`，不写入真实会话，结果如下：

| Python 字符串内容 | 结果 |
|---|---|
| `chr(0x1F600)`：一个合法 Unicode 标量值 | 哈希编码成功 |
| `chr(0xD83D) + chr(0xDE00)`：未合并的 UTF-16 代理对 | `UnicodeEncodeError`，位置 `13-14`，原因 `surrogates not allowed` |

UTF-8 支持表情字符，但不能直接编码 UTF-16 代理码点。这里缺少的是将代理对还原成合法 Unicode 标量值的处理。

### Windows 输入链路对照

复现使用项目已有的 Win32 输入测试 helper，只替换控制台系统调用，保留真实 prompt_toolkit reader、项目 `compatible_input` 适配层和 `Buffer`。各路径输入相同的两个 UTF-16 单元，再将缓冲内容传给 `_stable_hash`：

| 路径 | 缓冲中的码点 | 历史编码结果 |
|---|---|---|
| 原生 `ConsoleInputReader`，代理对位于同一批次 | `0x1f600` | 成功 |
| `Vt100ConsoleInputReader` 普通输入 | `0xd83d, 0xde00` | 同类编码异常 |
| `Vt100ConsoleInputReader` bracketed paste | `0xd83d, 0xde00` | 同类编码异常 |

这组测试向真实 reader 注入模拟控制台事件，没有实测物理终端粘贴，也没有运行完整 GUI 或模型回合。

## 代码证据与机制

1. Windows VT reader 在 `.venv/Lib/site-packages/prompt_toolkit/input/win32.py:682–685` 读取每个 KeyDown record 的 `uChar.UnicodeChar` 并直接 yield，`:642–643` 再逐个交给 VT parser，没有合并代理对。Windows `WCHAR` 在这里表示 UTF-16 单元，补充平面字符因而可能以两个代理码点进入 parser。
2. 原生 reader 则在同文件 `:268–274` 调用 `_merge_paired_surrogates`，由 `:343–374` 将连续高／低代理合并为合法字符。缓冲只在单次调用中保留，因此本次同批次测试通过，不能说明跨批次输入也正确。
3. 项目的 [input_compat.py:50–84](../../../austere/tui/controls/input_compat.py#L50) 包装了 VT parser；[input_compat.py:131–152](../../../austere/tui/controls/input_compat.py#L131) 直接将 bracketed paste 内容或普通字符交给原 parser，也没有合并代理对。
4. 提交时，[input_app.py:604–621](../../../austere/tui/controls/input_app.py#L604) 用 `buff.text` 构造 submission；[runners.py:23–33](../../../austere/app/runners.py#L23) 先调用 `begin_turn(user_input)`，再运行执行图。
5. [engine.py:192–195](../../../austere/core/orchestration/engine.py#L192) 在首次节点执行前保存 checkpoint。[run_data_store.py:1449–1450](../../../austere/core/persistence/run_data_store.py#L1449) 为历史实体计算哈希时，调用 [run_data_store.py:1525–1538](../../../austere/core/persistence/run_data_store.py#L1525)，以 `ensure_ascii=False` 序列化，再严格编码为 UTF-8。未合并的代理码点在这一步触发异常。

最新提交 `1de93dcf` 的 shell 输出修复没有改动上述输入适配或历史哈希代码。测试 prompt 触发的是另一个输入问题，而非 shell 输出转码失败。

## 复现方法

以下代码可在 Windows 的当前工作区测试环境中执行，复用了 [test_input_compat_win32.py:16–43](../../../tests/tui/test_input_compat_win32.py#L16) 的控制台事件 helper。输入全部由代码构造，不读取剪贴板、不保存会话，也不修改真实控制台模式。诊断时已通过等价的 `uv run --no-sync python -c ...` 命令执行，未创建临时脚本。

```python
from types import SimpleNamespace

from pytest import MonkeyPatch
from prompt_toolkit.buffer import Buffer

from tests.tui.test_input_compat_win32 import _console_reader
from austere.tui.controls.input_compat import compatible_input
from austere.core.persistence.run_data_store import _stable_hash

pair = chr(0xD83D) + chr(0xDE00)
cases = [
    ("native", False, pair),
    ("vt", True, pair),
    ("vt_paste", True, "\x1b[200~" + pair + "\x1b[201~"),
]
for label, vt, payload in cases:
    with MonkeyPatch.context() as mp:
        reader = _console_reader(mp, vt=vt, records=[(c, 0, 0) for c in payload])
        with compatible_input(SimpleNamespace(console_input_reader=reader)):
            keys = list(reader.read())
        buffer = Buffer()
        for key in keys:
            buffer.insert_text(key.data)
        print(label, [hex(ord(c)) for c in buffer.text])
        try:
            _stable_hash({"content": buffer.text})
            print("save encoding: ok")
        except UnicodeEncodeError as exc:
            print(type(exc).__name__, str(exc))
```

原生同批次路径成功；VT 普通输入和括号粘贴均报 `position 13-14: surrogates not allowed`。位置与用户日志不同，是因为复现用的输入和序列化结构更短。

## 临时规避

暂时不要通过故障路径输入或粘贴实际的补充平面字符。测试 shell 输出时，可以输入 ASCII 码点表达式，让子进程生成字符：

```powershell
python -c "print('你好，世界！中文 空格 ' + chr(0x1F600) + ' €')"
```

失败的消息可能仍在当前进程的内存历史中，建议在新会话尝试，不要删除持久化文件。原会话重试和恢复的行为尚未验证。

## 修复方向与验收建议（未实施）

- 在 Windows 输入边界合并合法 UTF-16 代理对，还原为 Unicode 标量值。普通输入、括号粘贴和跨读取批次都需要覆盖。
- 明确未配对高／低代理的处理方式，不让非法文本继续进入历史和模型请求；不要静默丢字符或用 `errors="ignore"` 隐藏错误。
- 仅将历史 JSON 改成 ASCII 转义，不代表输入问题已经修复：缓冲文本仍可能含有非法代理码点，后续 UTF-8 编码也可能失败。
- 补充输入回归测试，检查缓冲和提交文本的实际码点，以及历史能否保存。还需在物理 Windows 终端验证；现有 shell Unicode 输出测试没有经过“粘贴进 Austere 再提交”这条路径。

## 未决问题与验证边界

- 没有捕获原窗口的输入事件，无法确认当时使用的是 VT reader 还是原生 reader，也不清楚具体粘贴方式。原窗口的 Python 环境是否与复现一致，尚未核实。
- 原生 reader 的代理对跨 `ReadConsoleInputW` 批次时会怎样，尚未实测。
- 单独高／低代理、删除／光标操作、停止／恢复，以及其他前端输入路径，均未验证。
- Ctrl+V／Alt+V 显式读取系统剪贴板，与终端注入 bracketed paste 走的是不同路径。本次结果只涉及后者，不能代表所有剪贴板入口。
- 本次核对了日志、追踪了代码，并在内存中复现；没有修改实现、新增正式回归测试或运行全量测试。
