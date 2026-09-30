"""快照 harness — 确定性钉扎环境、场景执行与产物序列化。

验收协议的前提：同一 commit 下重复生成必须逐字节一致（进程内由 meta-test 守，
进程间由 CLI 双次生成 + ``diff -r`` 守）。

钉扎清单（8 项，全部从外部完成、不碰产品源码）：

1. 快照 console 显式 width/height/truecolor/force_terminal/no_color，杀 Rich
   的终端探测与 ``COLORTERM``/``TERM``/``NO_COLOR`` 泄漏；env 再钉
   ``COLUMNS``/``LINES``（杀 ``adapter._bottom_toolbar`` 的
   ``shutil.get_terminal_size``）。
2. ``layout.text.random`` 换成取首元素的桩（完成词与流式状态词共用同一个
   ``rotate_word`` 原语），并在每个场景前后清事件流状态的 ``last_done_word``
   （它不被 ``reset_turn`` 清掉，是跨场景耦合源）。
3. ``adapter.time`` / ``display.time`` 换成冻结时钟（模块名绑定级替换，不碰
   全局 ``time`` 模块——approval 场景里 asyncio 还要用真时钟）。动画帧一律由
   场景传显式 elapsed 或据冻结值反推 ``_turn_started``。
4. ``TZ=UTC`` + ``tzset()``（杀 ``_format_time`` 的本地时区）。
5. chdir 到临时 workspace + ``HOME`` 指向临时目录；需要路径缩短分支的场景在
   运行期从这两个根派生路径，导出文本与机器无关。
6. 时长/用量一律走事件 payload，不落本地时钟兜底分支（场景纪律，见各场景）。
7. 三处 ``create_input_history`` 换成 ``InMemoryHistory``（与 tests/tui
   conftest 同款）。
8. 每场景前后：``reset_event_stream_v2`` + ``reset_display`` + 换新 console；
   另把 ``sys.stdin`` 换成非 tty 桩，让审批面板走与 pytest 相同的 scrollback
   分支（交互式终端里跑 CLI 也不会弹真菜单）。
"""

from __future__ import annotations

import contextlib
import itertools
import os
import sys
import tempfile
import time as _time
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen, WritePosition
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size

from austere.tui import adapter as tui_adapter
from austere.tui import console as tui_console
from austere.tui import display as tui_display
from austere.tui import stream as tui_stream
from austere.tui.layout import text as tui_layout_text
from tests.helpers.tui_snapshot.registry import Scenario, all_scenarios

#: 冻结时钟。场景把 ``_turn_started`` 设为 ``FIXED_MONOTONIC - 期望 elapsed``
#: 来选动画帧；FIXED_TIME 是 2023-11-14T22:13:20Z（TZ 已钉 UTC，仅作差值与
#: 固定 ts 的格式化基准）。
FIXED_MONOTONIC = 1_000_000.0
FIXED_TIME = 1_700_000_000.0

_FROZEN_CLOCK = SimpleNamespace(monotonic=lambda: FIXED_MONOTONIC, time=lambda: FIXED_TIME)
_FIRST_CHOICE = SimpleNamespace(choice=lambda seq: seq[0])


class _NonTtyStdin:
    """只实现 isatty 的最小桩：场景若意外触到 read()/fileno() 应当响亮地
    AttributeError（暴露场景越界），而不是被一个伪装完整的 stdin 吞掉。"""

    def isatty(self) -> bool:
        return False


@contextlib.contextmanager
def pinned_tui_environment():
    """在钉扎环境内执行场景；退出时恢复 cwd、环境变量与全部补丁。"""
    with tempfile.TemporaryDirectory(prefix="tui-snapshot-") as tmp:
        root = Path(tmp)
        workspace = root / "ws"
        home = root / "home"
        (workspace / "src").mkdir(parents=True)
        home.mkdir()

        saved_cwd = os.getcwd()
        env_keys = ("HOME", "USERPROFILE", "COLUMNS", "LINES", "TERM", "TZ", "NO_COLOR", "FORCE_COLOR")
        saved_env = {key: os.environ.get(key) for key in env_keys}
        os.chdir(workspace)
        os.environ["HOME"] = str(home)
        os.environ["USERPROFILE"] = str(home)
        os.environ["COLUMNS"] = "100"
        os.environ["LINES"] = "40"
        os.environ["TERM"] = "xterm-256color"
        os.environ["TZ"] = "UTC"
        os.environ.pop("NO_COLOR", None)
        os.environ.pop("FORCE_COLOR", None)
        if hasattr(_time, "tzset"):
            _time.tzset()

        patches = [
            mock.patch.object(tui_layout_text, "random", _FIRST_CHOICE),
            mock.patch.object(tui_adapter, "time", _FROZEN_CLOCK),
            mock.patch.object(tui_display, "time", _FROZEN_CLOCK),
            mock.patch("austere.tui.stream.retained.time", _FROZEN_CLOCK),
            mock.patch("austere.tui.stream.read_batch.time", _FROZEN_CLOCK),
            mock.patch("austere.tui.controls.history.create_input_history", lambda path=None: InMemoryHistory()),
            mock.patch("austere.tui.controls.input_app.create_input_history", lambda path=None: InMemoryHistory()),
            mock.patch("austere.tui.adapter.create_input_history", lambda path=None: InMemoryHistory()),
            mock.patch.object(sys, "stdin", _NonTtyStdin()),
            # rich 的超链接 OSC-8 id 来自导入期随机播种、进程内单调递增的
            # 计数器——跨进程随机、同进程两遍不等，两头都破坏逐字节比对。
            # 每次进入钉扎环境都换一个全新 count(1)。
            mock.patch("rich.style._id_generator", itertools.count(1)),
        ]
        try:
            with contextlib.ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                yield SimpleNamespace(workspace=workspace, home=home)
        finally:
            os.chdir(saved_cwd)
            for key, value in saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            if hasattr(_time, "tzset"):
                _time.tzset()


def _snapshot_console(width: int, height: int) -> tui_console.AustereConsole:
    return tui_console.create_console(
        file=StringIO(),
        width=width,
        height=height,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
        record=True,
        highlight=False,
    )


def _reset_stream_state() -> None:
    tui_stream.reset_event_stream_v2()
    tui_display.reset_display()
    tui_stream.get_event_stream_state().last_done_word = None


def run_scenario(entry: Scenario) -> dict[str, str]:
    """在全新 console 上执行一个场景，返回 ``{产物文件名: 内容}``。

    必须已处于 ``pinned_tui_environment`` 内（CLI 与 meta-test 都由
    ``run_all`` 统一进入）。
    """
    _reset_stream_state()
    console = _snapshot_console(entry.width, entry.height)
    tui_console.set_console(console)
    try:
        result = entry.run()
        artifacts: dict[str, str] = {}
        if entry.kind == "console":
            artifacts[f"{entry.name}.txt"] = console.export_text()
            artifacts[f"{entry.name}.ansi"] = console.file.getvalue()
            # 捕获点守卫：立即重放收尾 reset，若还有输出落进 console，说明
            # 场景把延迟流（deferred markdown 等）留过了捕获点——那段内容会
            # 从快照里静默消失，而 diff 永远看不见它。响亮失败，逼场景自己
            # 收尾（hide()/RUN_PAUSED/flush_event_stream_v2）。
            _reset_stream_state()
            residue = console.file.getvalue()[len(artifacts[f"{entry.name}.ansi"]) :]
            if residue:
                raise AssertionError(
                    f"scenario {entry.key()} left deferred output past the capture point ({len(residue)} bytes); "
                    "finish the stream inside the scenario (hide()/RUN_PAUSED/flush_event_stream_v2)"
                )
        elif entry.kind == "fragments":
            artifacts[f"{entry.name}.fragments"] = serialize_fragments(result)
            artifacts[f"{entry.name}.txt"] = fragments_plain_text(result)
        else:  # grid
            lines = list(result or [])
            artifacts[f"{entry.name}.txt"] = "\n".join(lines) + "\n"
        return artifacts
    finally:
        # 先重置流状态：display 攥着的延迟输出会在 reset 的 hide() 里落盘，
        # 必须落进即将丢弃的快照 console，而不是还原后的真实 stdout。
        _reset_stream_state()
        tui_console.reset_console()


def run_all(only: str | None = None) -> dict[str, dict[str, str]]:
    """执行全部（或按 family/name 过滤的）场景，返回 ``{key: 产物}``。"""
    results: dict[str, dict[str, str]] = {}
    with pinned_tui_environment():
        for entry in all_scenarios():
            if only and only not in (entry.family, entry.name):
                continue
            results[entry.key()] = run_scenario(entry)
    return results


# ── fragment / 栅格序列化 ────────────────────────────────────────────────────


def _flatten_fragments(result: object) -> list[tuple[str, str]]:
    """把行列表（面板 API）归一成带换行分隔的扁平 fragment 列表。"""
    items = list(result or [])  # type: ignore[arg-type]
    if items and isinstance(items[0], list):
        flat: list[tuple[str, str]] = []
        for index, row in enumerate(items):
            if index:
                flat.append(("", "\n"))
            flat.extend(row)
        return flat
    return items


def serialize_fragments(result: object) -> str:
    """归一化 fragment 文本：一行一个 fragment，``样式\\t文本 repr``。"""
    lines = [f"{style or '-'}\t{text!r}" for style, text in _flatten_fragments(result)]
    return "\n".join(lines) + "\n"


def fragments_plain_text(result: object) -> str:
    return "".join(text for _style, text in _flatten_fragments(result)) + "\n"


class SizedDummyOutput(DummyOutput):
    """固定尺寸的 DummyOutput，供 prompt_toolkit 写屏光栅化用。"""

    def __init__(self, columns: int, rows: int = 40) -> None:
        self._size = Size(rows=rows, columns=columns)

    def get_size(self) -> Size:
        return self._size


def render_app_grid(app, *, columns: int, rows: int) -> list[str]:
    """把一个未运行的 prompt_toolkit Application 光栅化成字符栅格。

    与 ``tests/tui/test_prompt_question_wizard.py`` 的写屏方案同构：不跑事件
    循环，直接 ``write_to_screen`` 后读 data_buffer。尾部空行裁掉，行尾空格
    裁掉，栅格因此对 rows 的取值不敏感。
    """
    from prompt_toolkit.application.current import set_app

    window = app.layout.container
    app.render_counter += 1
    with set_app(app):
        screen = Screen()
        window.write_to_screen(
            screen,
            MouseHandlers(),
            WritePosition(xpos=0, ypos=0, width=columns, height=rows),
            parent_style="",
            erase_bg=False,
            z_index=None,
        )
    lines = ["".join(screen.data_buffer[y][x].char for x in range(columns)).rstrip() for y in range(rows)]
    while lines and not lines[-1]:
        lines.pop()
    return lines
