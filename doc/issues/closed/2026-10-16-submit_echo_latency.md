# 长上下文下提交消息后回显延迟

> **结案（2026-10-16）**：已修复。修复 commit：与本结案说明同一提交（父提交 `0ab2d94f`）。
>
> - 回显：[`read_submission`](../../../austere/tui/adapter.py) 打印用户消息后立即调用
>   `request_urgent_redraw`，不再等回合首段同步工作结束。
> - token 计数：`TiktokenCounter` 按文本缓存最近一个窗口的分段计数，结果不变。
> - checkpoint：实体编码按对象身份缓存；current refs 只改写变化尾部，marker 的公共前缀
>   从 current refs 以 SQL 复制。契约见[存储与 checkpoint](../../agent_reference.md#persistence-details)。
>
> 复测（同一台机器，方法同下文，160 轮）：
>
> | 轮数 | 修复前 autosave 开 | 修复后 autosave 开 | 修复前 autosave 关 | 修复后 autosave 关 |
> |---|---|---|---|---|
> | 10 | 25.5ms | 12.0ms | 7.9ms | 5.2ms |
> | 40 | 102.6ms | 12.6ms | 31.0ms | 2.3ms |
> | 80 | 194.5ms | 11.3ms | 90.7ms | 4.6ms |
> | 160 | 314.1ms | 18.2ms | 121.4ms | 3.4ms |
>
> 与原诊断的差异：本机基线第 160 轮为 314ms（原文 450ms）；修复后 `pre_llm` 已不随轮数增长。
> 回合本身仍不让出事件循环（心跳 0），回显改由提交时的同步重绘保证；gate 与 llm
> 没有复用窗口，因为第二次计数已命中缓存。首轮冷启动问题仍未定位。

状态：未修复，已诊断。记录日期：2026-10-16。

诊断基线：`984dc66d`，Austere `0.8.261016`，macOS arm64，项目虚拟环境 Python 3.12.13。
本文记录诊断结果与建议方向，不表示已经实施修复，也不改变现有运行契约。

## 现象

上下文较长时，在 TUI 输入消息并按回车，需要等待一段时间这条消息才出现在历史记录里；
上下文越长，等待越久。

## 结论

根因在 app/core，TUI 只是被拖累：

1. 回车后用户消息已同步写入 transcript，但真正绘制要等事件循环空闲。
2. 回合在发出第一次 LLM 请求前有一段**完全不让出事件循环**的同步工作，主要是
   三次全量 sqlite checkpoint（外加一次 checkpoint marker）和两次全量 tiktoken 计数。
3. 这两类工作都对全部历史重复计算，耗时随历史长度线性增长，回显因此被推迟同样长的时间。

TUI 自身的渲染与追加开销不随历史增长（见“已排除的因素”）。

## 机制

### 回显为何要等

- [`adapter.py:250`](../../../austere/tui/adapter.py#L250) 在 `read_submission` 返回前调用
  `print_user_message`，它把消息追加到 `TranscriptStore`，`on_change` 触发
  [`ReplInputController.invalidate`](../../../austere/tui/controls/input_app.py#L355)，只是请求重绘。
- 随后 [`repl.py:152`](../../../austere/app/repl.py#L152) 的 `_run_with_stop` 创建回合任务并 `await`。
- prompt_toolkit 的重绘在事件循环繁忙时先推迟（`Application(max_render_postpone_time=0.01)`），
  之后仍要等当前同步代码段执行完才运行。回合任务的第一段同步执行一直持续到 provider
  发起网络请求，回显就在这之后才出现。

### 首次 LLM 请求前的同步工作

按执行顺序（`autosave=True`，CLI 默认如此；`RuntimeOptions.autosave` 本身默认 `False`）：

1. `turn_start` checkpoint：[`turns.py:142`](../../../austere/app/runtime/turns.py#L142) →
   [`create_run_checkpoint`](../../../austere/app/runtime/persistence.py#L161)，
   先 `save_checkpoint` 写全量投影，再 `save_run_checkpoint_marker` 把 state、历史、artifact、
   step、事件再编码一遍。
2. 进入图之前的 checkpoint：[`engine.py:193-195`](../../../austere/core/orchestration/engine.py#L193)。
3. gate 节点构建上下文窗口：[`engine.py:264`](../../../austere/core/orchestration/engine.py#L264) →
   [`AdaptiveHistoryBuilder.build_window`](../../../austere/core/context/builders/adaptive.py#L222)，
   其中 [`adaptive.py:251`](../../../austere/core/context/builders/adaptive.py#L251) 调用
   [`TiktokenCounter.count`](../../../austere/core/context/token_counter.py#L48)，对窗口内每条消息
   重新 `encode_ordinary`，无逐条缓存。
   gate 节点只读取 `truncation_report.overflow_tokens`
   （[`context_gate_node.py:16-43`](../../../austere/core/orchestration/nodes/context_gate_node.py#L16)）。
4. gate 之后的 checkpoint：[`engine.py:242`](../../../austere/core/orchestration/engine.py#L242)。
5. llm 节点再次构建窗口，再做一次全量计数——`gate` 与 `llm` 映射到同一个 builder
   （[`react.py:92-95`](../../../austere/core/agents/react.py#L92)）。
6. provider 序列化全部消息后才发起网络请求。

每次 `save_checkpoint` 都经
[`save_run_projection`](../../../austere/core/persistence/run_data_store.py#L100)
把全部历史条目、artifact、step、持久事件重新编码（[`run_data_store.py:125-129`](../../../austere/core/persistence/run_data_store.py#L125)），
并对每个实体做 JSON 序列化加 sha256（[`_stable_hash`](../../../austere/core/persistence/run_data_store.py#L1389)）。
绝大多数实体未变化，写入时会被 `ON CONFLICT DO NOTHING` 跳过，但哈希每次都从头计算。

LLM 回复结束后还有若干次同样的 checkpoint，也阻塞事件循环；它影响回复刚结束时输入框的响应，
不影响下一条消息的回显。

## 测量

### 方法

临时脚本（未入库）：用 `AgentRuntimeV2` + `SingleModelRouter` 装一个假 LLM，每轮回复约 6KB 中文文本
（约 7,200 token），`token_budget` 调到 2,000,000 以避免触发压缩，用临时目录下的 SQLite run store。
对同一 `AgentSession` 连续 `submit_message` 160 轮，记录：

- `pre_llm`：从调用 `submit_message` 到假 LLM 的 `generate_stream` 被调用；
- 回合期间一个 2ms 心跳协程的唤醒次数，用来判断事件循环是否被让出。

第 160 轮额外用 cProfile 采样。

### 结果

| 轮数 | `pre_llm`（autosave 关） | `pre_llm`（autosave 开） | 整轮（autosave 开） |
|---|---|---|---|
| 10 | 10ms | 27ms | 40ms |
| 20 | 18ms | 48ms | 71ms |
| 40 | 33ms | 87ms | 127ms |
| 80 | 66ms | 163ms | 242ms |
| 120 | 100ms | 254ms | 362ms |
| 160 | 136ms | 450ms | 695ms |

- 两种配置下心跳在回合期间的唤醒次数均为 0：整个回合（假 LLM 没有真实 IO）没有让出过事件循环。
- 第 160 轮剖析（含 cProfile 开销，比例可参考，绝对值偏大）：
  - `save_checkpoint` 6 次共约 475ms，其中 `_stable_hash` 约 1 万次、约 275ms；
  - `save_run_checkpoint_marker` 1 次约 73ms；
  - `build_window` 2 次约 139ms，几乎全部在 `encode_ordinary`。
- tiktoken `cl100k_base` 单线程吞吐：中文约 15M token/s，代码约 5.8M token/s。
  按此估算，20 万 token 的上下文单次全量计数约 13–35ms，每轮两次。

真实会话的工具输出、推理文本和 tool schema 都更大，序列化与哈希成本随字节数增长；
本测量未在真实会话数据上复测。

## 已排除的因素

- transcript 追加：[`TranscriptStore._insert`](../../../austere/tui/transcript/model.py#L56)
  只深拷贝新块，位置表只更新尾部 ≤2 个块。
- transcript 渲染：[`TranscriptViewport`](../../../austere/tui/transcript/viewport.py) 从底部向上只渲染
  可见行，按 `(block.id, version, width, expanded)` LRU 缓存。
- 状态栏上下文占比：读取已存 step 上的 `estimated_tokens` / `calibrated_tokens`，不重新计数，
  也不遍历历史条目。

## 修复方向（建议，未实施）

按收益排序：

1. **checkpoint 增量化**：按实体 id（及版本）缓存编码结果与哈希，只处理新增或变化的实体；
   合并 `turn_start` 与入图前两次几乎相同的保存；避免 marker 再次全量编码。
2. **token 计数缓存**：按历史条目缓存计数，窗口计数只累加；同一次推进中 gate 与 llm 复用同一窗口。
3. **先让回显上屏**：启动回合前先完成一次重绘（[`input_app.py:362`](../../../austere/tui/controls/input_app.py#L362)
   已有 `request_urgent_redraw`）。只改善感知延迟，事件循环阻塞仍在，回合期间按键和动画同样会卡顿。

修复后应以同样方法复测，确认 `pre_llm` 不再随轮数线性增长，并补充对应的回归测试。

## 未决问题

- 探针第 1 轮固定约 3.2–4 秒，属于首轮冷启动开销，来源未定位。
- 未在真实长会话（大工具输出、图片、推理）上测量绝对延迟。
- 回合前 reminder 注入（`plan_state_reminders`、`task_reminders`）会扫描摘要之后的历史窗口，
  本次剖析中占比可忽略，未单独评估大历史下的成本。
