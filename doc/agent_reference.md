# Agent Reference

This document holds detailed background for repository constraints that should
not live in always-injected `AGENTS.md`. Keep `AGENTS.md` compact; keep
explanatory or rarely needed detail here.

## Environment Details

The CLI parser leaves `--model` unset by default and resolves provider-specific
defaults via `austere.app.config.DEFAULT_MODELS`: DeepSeek uses
`deepseek-v4-pro`, and OpenRouter uses `openai/gpt-5.4-mini`. Anthropic,
OpenAI, and local OpenAI-compatible endpoints are configured through
`~/.austere/setting.json` aliases.

LLM parameters are resolved in `austere.app.config.resolve_config` from
`~/.austere/setting.json`. **Parameter-class env vars have been abolished**; tune
reasoning/thinking/max_tokens via the model's `params` (raw passthrough). Built-in
defaults when unset: DeepSeek thinking `enabled` with reasoning effort `high`
(whether a reasoning option is sent at all is gated by
`should_pass_reasoning_option` — `capabilities.reasoning=false` suppresses it,
the `thinking` param does not); OpenRouter reasoning effort
`medium` plus run-scoped `session_id`; Anthropic Messages prompt caching enabled
(block-level `cache_control` breakpoints on the system tail and last cacheable
message block — `params` key `cache_control: false` disables, a dict overrides
the marker; adapter-only switch, never sent as a top-level API param). Runtime
knobs `token_budget` /
`compact_threshold` (default `0.9`) / `max_steps` resolve via
`resolve_runtime_settings` (CLI flag > setting.json per-model > provider
`defaults` > built-in), and a model's `capabilities` merge over the per-LLM
defaults (only set fields override).

At CLI startup, Austere loads `.env` from the current working directory with
override enabled, so `.env` values take precedence over already-set system
environment variables. This matters when launching from a target workspace via
`uv run --project /path/to/Austere austere`: the target workspace remains the
current working directory, and its `.env` is the one loaded.

## Current Graphs

```text
ReAct:  gate -> [llm|compact], llm -> [tools|human|gate], tools -> [human|gate], compact/human -> gate
```

Ordinary CLI input follows the ReAct path. The `llm -> gate` edge is a bounded
retry loop for a degenerate empty LLM response (no tool calls, no content) —
routing such a turn to `human` would pause the run on a blank turn. Plan mode
is a persistent run-state flag, not a subgraph: `@planner <task>` /
`/plan <task>` call `AgentRuntimeV2.begin_plan_turn()` (flag + ordinary turn),
the agent can set the flag itself via the `enter_plan_mode(task)` tool,
ordinary input does not cancel plan mode, and bare `/plan` is the explicit
exit. Plan mode keeps the selected main profile and complete configured tool
surface fixed; an append-only runtime reminder changes the current work stage.
The full plan-mode contract — named plan
files, the session file pointer, review-at-exit — lives in "Tools / MCP
Details" below. `austere.core.agents` exposes `build_react_graph` (snapshot
`graph_name` remains `"plannable_react"` for resume compatibility of older
runs paused at normal nodes).

## Prompt And Instructions

`austere.core.prompts` stores the static prompt catalog, profiles, and assembler
that renders profile layers into provider-neutral `LLMMessage`s. Two built-in
profiles exist: `react` and `explorer` (the resident exploration subagent profile),
each composed of ordered `PromptLayer`s. Compaction retains the resident profile
and appends a task message instead of switching system prompts.

Another kind is a persona preset: `custom_profile(content, name=..., source=...)`
builds a custom resident main-surface profile from shipped or user persona text. The fixed
framework identity (priority 0, `AUSTERE_IDENTITY_PROMPT`) always establishes
that Austere is an interactive AI agent. The persona layer (priority 1)
replaces the react role, principles, communication, delivery, engineering
workflow, AND safety layers wholesale — including the secrets-nondisclosure
and prompt-disclosure red lines, which the persona file must supply itself.
The other framework contract layers survive: runtime reminders (25), tool use
(30), the tool-denial contract (32, `TOOL_DENIAL_CONTRACT_PROMPT` — the
standalone home of the denied-action fragment whose react home is the replaced
principles layer), and turn ending (80); the instruction band
(environment/project/memory/skills/tool guidance, 52–65) is appended as usual.
Three channels select it, in precedence order: SDK `system_prompt` text > CLI
`--prompt <preset>` > `setting.json` `prompts.active` > built-in react;
`--prompt react` is the explicit escape hatch back to the built-in persona.
Resolution is fail-closed (unknown preset, missing/empty file → startup error,
never a silent fallback) and reserved names
(`react`/`planner`/`compact`/`explorer`) are rejected at both the settings
parser and the `AgentRuntimeV2` constructor — resident profiles and framework
stage names stay reserved (`explorer` must not bypass its read-only validation). `AgentRuntimeV2.prompt_profile` also
accepts a `PromptProfile` object directly (that is how the three channels pass
a persona), so the constructor additionally requires every contract layer to
appear exactly once and to equal what the factory emits — text, role, priority
and all (`CUSTOM_PROFILE_CONTRACT_LAYERS`, itself derived from `custom_profile`
so the two cannot drift). Whole-layer comparison is the point: a name alone
says nothing about what the model receives, so a same-named layer carrying
other text, another role, or another position is rejected like a dropped one,
and a duplicate under a contract name is rejected too (it would leave the
checked layer ambiguous — one validated, both rendered). The guarantee is
scoped to those layers reaching the model intact, NOT to the rest of the
profile: the persona layer is deliberately unconstrained (it is the user's, and
it already replaces the safety layer), extra layers under other names are
equally unconstrained, and a profile with no persona layer at all is allowed —
that is a thin surface, not a broken contract. The selection is NOT
persisted: resume follows the current configuration (an explicit `--prompt` is
pinned into the resume hint command, an implicit `prompts.active` re-resolves).
Plan mode and compaction retain the selected main persona. Explorer subagent
runtimes remain structurally immune to `prompts.active` (it applies only when
`prompt_profile == "react"`).

Shipped persona presets `security` and `intelligence` live in
`core/prompts/builtin/` as Markdown package-data, cataloged by
`core/prompts/presets.py`. Like built-in skills, paths are anchored on the
module, so source checkouts and installed compiled wheels resolve the same
resources. Installation never copies them into the user's home or changes
settings. CLI `--prompt` and `prompts.active` accept their names without a file
mapping; `prompts.presets` overrides a same-named shipped preset. An invalid
override errors instead of falling back. Unknown names report available
choices. `security_ultra` remains a user-configured file, not a shipped preset.
The default remains react; remove `active` or use `--prompt react` to select it.

`--list-prompts` lists effective main-surface choices (including react), sources,
paths, configured default, and override relationships. It reads settings and
the catalog only, before dotenv/model/TUI/session/MCP initialization; it needs
no API key and does not read persona bodies or validate their existence.
Malformed settings still fail. SDK callers keep using `system_prompt` or a
settings file with `prompts.active`; no additional SDK parameter is needed.

The intelligence persona asks for research depth/acceptance criteria through
`ask_user_question` only if not already specified. Without an available tool
or an answer it ends the reply requesting those requirements, rather than
investigating under a guessed default. Noninteractive callers should specify
the depth in their task. Its question normalization, evidence acceptance, competing mechanisms,
discriminator-driven checks and bounded reports use only exposed tools. Investigation rounds
start from a local graph, apply a focused check's findings, and choose subsequent work from
the revised answer and gaps. Rounds may span several calls and commits; they add no runtime
scheduler, fixed round count, or per-round user approval. It adds no sources
or background-research mechanism. Reports remain in the conversation unless
the user requests a file. Shipped personas are governed project prompts;
user-authored persona text remains unrestricted by wording governance.

`austere.core.instructions` normalizes runtime environment and project context
into `PromptLayer`s via `InstructionSource` / `InstructionBundle`. Default
sources include the current workspace, workspace roots, OS/Python version,
date, tool mode, external MCP status, and the contents of `AGENTS.md` from the
workspace roots. Shell environment strategy is only injected when
bash/shell tools are enabled. Environment variable values and API keys are
never injected into prompts.

When memory is enabled (`memory_enabled=True`, the default; disable with the CLI
`--no-memory` flag), `runtime_instruction_sources` also adds
`memory_instruction_source`, which injects the memory roots
(`austere://memory/`, `austere://memory/global/`, the current project memory
`austere://memory/projects/<workspace_id>/`), index snippets, and usage rules.
See "Memory" below.

`AgentRuntimeV2` resolves the `InstructionBundle` before building context
builders. `gate` / `llm` share one `AdaptiveHistoryBuilder` — the SAME
instance, so the gate's token accounting always matches the context and tool
schemas the llm call actually sends; two separately constructed builders
could drift. The builder keeps the selected ReAct/custom profile, instruction
layers, tool guidance, and tool schemas unchanged across plan entry and exit;
tool guidance follows the configured listing. The current work stage is carried
by a persisted `RuntimeReminder(name="plan_state", carry=False)` in user-role
history, never a new system message or a floating per-window injection.
Compact context does not inject project
instructions; after summarization the next turn re-injects the current static
instructions.

## Context Projection And Compaction

`AdaptiveHistoryBuilder` only projects history and tool observations into
context windows; LLM-backed summarization belongs in `SummarizeNode`.

### Summary compaction

Compaction has one stage: single-request LLM-backed summarization. The runtime
reuses the main `AdaptiveHistoryBuilder` for `gate`, `llm`, and `compact`.
`SummarizeNode` appends `COMPACT_TASK_MESSAGE` to a local request copy, preserving
the main system/project instructions, tool definitions, native history, and model
configuration. It does not flatten tool results or replace them with placeholders.
The task and corrective instructions never enter persisted history.

The task requests a continuation state organized as goals/boundaries,
progress/evidence, pending work/blockers, and optional reference materials,
in the actual user's language. The first section opens with the current task
and delivery status, without repeating status across sections. Goals, constraints,
and authorization take priority over incidental detail; per-item completion and
verification remain distinct. Recompaction merges previous summaries with subsequent
evidence and corrections without dropping still-valid constraints or promoting
proposals, quoted instructions, or hypotheses into authorization or verified facts.
Feedback retains its scope rather than becoming an inferred permanent preference.

Relevant existing `austere://` references may replace long logs or reports with
their conclusion, exact URI, and known locators. Goals, authorization, key
conclusions, and next actions stay inline. A reference alone does not establish
that its contents were read, verified, or remain accessible. Compaction does not
create resources, invent locators, or assume unavailable retrieval tools; resource
access continues to use the existing resolver and tool guidance. Summary length
adapts to remaining work and continuation needs, not the original task's complexity
or a fixed output-token target. Unfinished work retains enough detail to reproduce
problems, resume execution, or make decisions, including uncommitted changes,
unresolved failures, and verification or delivery still owed. Completed and delivered
work, including code and tool work, normally shrinks to outcomes, still-relevant key
decisions, verification scope and limitations, and useful retrieval references;
exhaustive file lists, execution steps, and test breakdowns remain only when they
could change a subsequent action or answer.

- Automatic compaction routes from `gate` to `SummarizeNode` when the calibrated
  context estimate exceeds the trigger computed by `compact_trigger_tokens`.
  For effective window B (the configured `token_budget`, capped by a positive
  declared model `context_window`), reserve `max(40_000, B × (1 - compact_threshold))`.
  The trigger is `max(0, B - reserve)`. CLI/SDK explicit values, model fields,
  and provider defaults require a finite numeric `0 < compact_threshold <= 1`,
  rejecting booleans and zero; use `token_budget <= 0` to disable automatic
  compaction instead of the formerly accepted zero threshold.
  The ratio defaults to 0.9: 200k / 500k / 1M
  windows trigger above 160k / 450k / 900k. A non-positive budget still disables
  automatic compaction. Startup and model switching reject a positive effective
  budget at or below 40k after model-window capping, before tools start or the
  model replacement commits. Rejected candidates are closed; failed switches
  preserve the current model and history.
  Builders, status views, and subagent pressure reminders share this calculation.
- `/compact` accepts no arguments and runs `compact → human` immediately, even
  below the trigger. Pending tool calls are cancelled at the input boundary;
  normal stop/resume and checkpoint behavior is unchanged.
- A successful summary appends `HistoryItemKind.SUMMARY`. Subsequent context
  windows use the latest summary plus its tail; raw history, journal, replay,
  and rollback retain the original data.
- Before compact's `NODE_COMPLETED` notification, app runners synchronously
  re-project the committed summary plus carried/regenerated reminders through
  the shared context builder. The scalar-only `StepOutput.post_summary_context`
  snapshot drives the status gauge and `/stats` immediately, without waiting for
  another gate. A newer gate/llm input measurement supersedes it. It persists
  with step outputs, never replaces request inputs/usage or becomes a calibration
  anchor; missing fields in older supported snapshots remain optional. A failed
  display estimate is logged without failing or retrying a committed summary.
- If the summary cannot bring context below the trigger, the next gate proceeds
  to the main model instead of repeatedly summarizing without progress. The
  completion guard is set only on success and cleared on new input.
- Images follow the main projection's byte budget and send-time materialization
  policy. Runtime reminders stay in the stable request prefix; summary tasks
  exclude stale operational notices, and reminder carry/regeneration remains
  engine-owned after successful compaction.

Compaction preserves generation parameters, including tool choice, thinking and
output lengths. Tool schemas remain present for prefix reuse, but compact never
executes or queues tool calls. A tool call (even alongside a valid summary), an
empty summary, or a response without the required `<summary>` wrapper is invalid.
At most one corrective instruction is appended to the original request; the bad
reply and its tool calls are not replayed. A second invalid response fails loudly.
Transient transport retries still belong to the shared retry helper.

Normalization removes the summary wrapper and surrounding whitespace while
preserving the Markdown body's internal whitespace, literal text, code fences,
and resource URIs. Short code and JSON/XML excerpts are valid task material.
The body is opaque text: normalization does not parse XML, interpret section
tags, or convert the contents to another format.

There is no separate 80% summary budget, batch splitting, intermediate-summary
rollup, automatic input trimming, or small-window/model-switch recovery. The
headroom reduces risk but cannot guarantee fit after an arbitrary large input.
Provider capacity/configuration errors propagate without rewriting the request.
Failure/cancellation leaves history and the compact resume position unchanged;
reported usage from completed attempts is retained, and compact usage never
becomes a main-model calibration anchor. Explicit custom `compact_context`
builders remain supported, but receive no special capacity fallback.

Stable requests improve cache reuse opportunities, not a guaranteed hit rate.
Provider TTL, minimum cache size, thinking replay rules and configuration still
apply. After a summary replaces the historical projection, that history portion
of the next request changes even though system and tools remain stable.

### Historical images

Historical image blocks are NOT stripped from the projection — rewriting a
past user message would mutate the prompt prefix and break provider prompt
caching, and it would take the pixels away from later turns. Images ride the
stable prefix (base64 encoding is deterministic), including during compaction,
until a successful summary replaces the pre-summary history in the projection.
Growth is bounded on two independent axes:

- Automatic compact counts each image at a capped context-cost estimate
  (`min(IMAGE_CONTEXT_TOKEN_CAP≈1600, payload-derived)`, matching provider
  vision downscaling) so a single large image never falsely triggers
  compaction while accumulated images still push toward it; the uncapped
  payload-size estimate remains for media/wire-risk concerns.
- A cumulative byte budget (`HISTORICAL_IMAGE_BYTE_BUDGET`, 12MiB raw ≈ 16MiB
  encoded) guards provider request-body caps (Anthropic: 32MB), which token
  counting cannot see: over budget, image blocks are stripped from the oldest
  messages first. The newest image-bearing message is exempt only while its
  turn is in flight — same-turn assistant/tool/reminder messages don't end it,
  the next real user message (even text-only) does — so the current turn's
  images always reach the LLM, each image flips from kept to stripped at most
  once, and a run that hit a request-too-large error self-heals on the next
  user turn. Tool results can bear images too (`read_file`), so several
  image-bearing messages may arrive within one turn: the exemption then
  TRANSFERS to the newest one mid-turn, and an older same-turn image whose
  newest-first cumulative load exceeds the budget is stripped — possibly
  before the model ever saw it. Every strip appends an
  `[image dropped from context: <refs>]` marker to the surviving text (both
  user and tool messages): the remnant otherwise still claims an image was
  delivered, and the model must never believe it saw pixels that were
  stripped. That is accepted:
  exempting the whole turn would let a loop of large reads pin the payload far
  past provider caps with no self-heal until the next user turn. Flip-once
  still holds — a message's load only grows as history appends and exemption
  loss (a newer image message, or a real user message) is monotone — and the
  worst-case retained payload stays budget + one exempt image, under the 32MB
  cap.

Oversized images are rejected at attachment ingestion or before provider
materialization.

### Reasoning token counting

The context-cost estimate counts each piece of readable reasoning text as
often as the adapters actually put it on the wire
(`reasoning_countable_texts` in `core/llm/reasoning_details.py`): details win
over `reasoning.text` when they carry text (the Anthropic and Responses
serializers send one or the other, and counting both double-counted Anthropic
thinking) — EXCEPT that the Chat Completions serializer ships
`reasoning.text` alongside details that do not require structured replay, and
the counter mirrors that double-send. Among OpenAI Responses details only raw
`type=="reasoning"` items count, gated strictly on
`wire_format == "openai_responses"` (streamed `*.done` fragments duplicate
them and never ship); untagged reasoning cannot come from an adapter, so it
falls to the generic path and mirrors the chat double-send instead.
Protocol blobs — signatures, `encrypted_content`, `data`, raw item JSON — are
never tokenized as text; providers do not bill the local JSON serialization,
and doing so overestimated reasoning-heavy Responses runs ~1.6× and triggered
compaction early (issue 018). Opaque-only items count 0, which biases the raw
local estimate LOW on encrypted-only Responses runs: that bias — and every
other local-tokenizer mismatch — is absorbed by the usage-anchored
calibration below rather than per-item constants.

### Usage-anchored context calibration

The raw cl100k estimate diverges per provider tokenizer (a claude-opus run
measured 0.565× of reported prompt tokens — auto-compact would never have
fired before the provider context limit; issue 019). Every llm step already
persists the pair (local `inputs.estimated_tokens`, provider
`usage.prompt_tokens`), so `AdaptiveHistoryBuilder` learns a ratio from the
latest qualifying llm step and multiplies: `calibrated = local × ratio`,
which is algebraically identical to anchoring on the last real call
(`usage_last + ratio × (local_now − local_last)`), so projection shrinkage
from SUMMARY needs no special-casing and every call re-anchors.
Mechanics (`core/context/calibration.py`):

- Anchor selection: latest step with `node_id == "llm"`, non-zero
  `usage.prompt_tokens`, non-zero `inputs.estimated_tokens`, and a matching
  `inputs.estimator_version` (`TOKEN_ESTIMATOR_VERSION`; bump it whenever
  `TiktokenCounter`'s counting semantics change — a resumed run recorded
  under an older caliber must never supply the ratio's denominator, and old
  snapshots decode to version 0 so they never anchor). Runtime builders also
  require a matching `inputs.model_source`: it identifies the provider selection,
  adapter, model and effective reasoning setting without any credentials. Legacy
  steps without provenance are not calibration anchors. Compact steps never
  qualify — a summarize retry sums two requests' usage and its window excludes
  the transient task instruction. The ratio is clamped to [0.25, 4.0] against
  degenerate anchors.
- Injection is a constructor closure (`anchor_provider`) wired in
  `build_context_builders`; ordinary, plan, and compact requests reuse one
  builder. Only main-model steps supply anchors; builder-direct tests/default
  graphs stay purely local unless explicitly given an anchor.
- Units: the compact trigger is rescaled (`compact_trigger_tokens(B, threshold) / ratio`),
  which is equivalent to comparing the calibrated total against the real
  trigger. Display surfaces (status row, /stats context estimate, subagent
  water level) show the calibrated number; the /stats prompt-tokens pairing
  row keeps the raw local value — it documents the ratio's denominator.
- Feedback red line: `step.inputs.estimated_tokens` must remain the raw local
  count (it is the next ratio's denominator; storing the calibrated value
  would compound the ratio). The calibrated value rides the separate
  `calibrated_tokens`/`calibration_ratio` fields, persisted alongside it.
- Accepted bounds: a source with no matching successful llm step runs
  uncalibrated until one real call establishes its anchor. Switching back to a
  recorded source may reuse its last qualifying step; unknown legacy sources
  never supply a stale ratio. Adapters owe `prompt_tokens`
  normalized to the FULL input (anthropic: input + cache_read +
  cache_creation) or the ratio under-reads.

## LLM Layer

Nodes acquire their LLM through a `ModelRouter` rather than holding a direct
`BaseLLM` reference:

```python
class ModelRouter(Protocol):
    async def acquire(self, node_id: str, purpose: str) -> BaseLLM: ...
```

`SingleModelRouter` always returns the same LLM, preserving single-model
behavior. `node_id` and `purpose` values such as `react`, `compact`, and
`planner` are reserved for future multi-model routing.

`BaseLLM` exposes a `capabilities: ModelCapabilities` property. The fields are
`tool_calling`, `json_mode`, `structured_output`, `reasoning`, `vision`,
`stream_usage`, `parallel_tool_calls`, `context_window`, and
`max_output_tokens` (each `bool | None` or `int | None`; `None` means inherit
the per-LLM default). `ModelCapabilities.merge(other)` returns a copy where
`other`'s non-`None` fields override `self`, so a model's `capabilities` block in
setting.json overrides only the keys it sets. Nodes and graph builders should
consult capabilities rather than hard-coding provider-specific assumptions.
`generate`/`generate_stream` retain their provider-native keyword-options contract.
Summarization calls `generate_stream(messages, None)` without additional generation
options; custom LLM implementations need no compaction-specific output interface.
`vision` does double duty: besides the pre-flight image rejection when
explicitly `false`, the resolved value gates `read_file`'s image branch —
only an explicit `True` lets the tool attach image content (see the
filesystem tools section), so chat-completions endpoints (default `None`)
need `"capabilities": {"vision": true}` in setting.json to opt in.

### 会话内模型与强度切换（`/model`、`/effort`）

`app/model_selection.py` 管理启动配置快照、启用模型目录、当前选择与 CLI 显式 runtime 覆盖；`app/reasoning.py` 的 `ReasoningControls` 分开描述推荐菜单、原生直接输入能力、来源和禁用原因。模型名只细化推荐，不再门控原生 effort：未知模型回退为 `low/medium/high/xhigh`，DeepSeek 控制路径为 `off/high/max`（不推荐 `xhigh`），代理域名不构成限制。菜单和直接输入复用 `native_reasoning_patch`；优先兼容的显式参数路径，然后已知模型配套规则，再协议默认。Chat Completions 配置中显式的 `extra_body.reasoning` 对象即选用 reasoning 对象路径，包括仅有 `enabled`、`exclude` 或空对象的情况；改档复用 router 补丁清除 `enabled` 和两处 `reasoning_effort`，保留无关字段。缺失或 null 不作为路径证据，token budget 仍先于路由判断。`ModelEntry.reasoning_options` 非空时整体替换菜单，仍允许无歧义的原生直接输入；`{}` 明确关闭调整，`capabilities.reasoning=false` 优先禁用。含 thinking/reasoning token budget 的配置仅接受显式命名补丁，不推断预算分档。自定义补丁可以修复互相冲突的默认字段，不受自动映射失败阻挡。`default` 恢复模型配置默认值，补丁的 `null` 删除语义不影响普通 `params`。

`/effort` 是固定当前 provider/model 的快捷入口：无参数时复用强度菜单，有参数时先精确匹配完整命名选项（保留大小写与内部空格，不解析 shell 引号），否则在允许原生输入时接受单个可打印、无空白/引号的 effort 值。两者直接调用同一 `AgentSession.set_model`，不二次确认。当前直接输入的扩展值加入当前菜单，协议建议明确标记未验证。仅有 `default` 时解释具体禁用/预算原因；显式 `default` 仍走恢复路径。命令通过 `models_view(effort=True)` 的当前行及 `reasoning_options_view` 查询，不读取 runtime 内部配置；`ModelSwitchView.operation` 区分命令文案，`options` 用于非法输入提示。`/model` 保留原有选择和确认流程；不增加新的用户必填配置或持久化选择。

`AgentSession.set_model` 是命令边界：活动 turn、pending tools 或可恢复的中断轮次通常拒绝切换。唯一窄例外是主模型/摘要在任何 delta 前被结构化参数错误拒绝且无 pending tools：Session 保存仅进程内、绑定 Run 实例/失败 step id/ModelChoice 的修复资格，允许同一 provider/model 的推理参数调整，再由用户显式 `/resume` 重试失败节点；`/model` 的暂停门控不放开。新轮次、load、clear、rollback 清除资格；部分输出、用户停止、其他错误不能获得资格。主 LLM 部分输出后中断原本会结束本轮，此时仍可在正常轮次边界改档再发送新消息；摘要部分输出失败保持原暂停限制。准备阶段由 `app/runtime/model_switch.py` 构建新 client/router 并预检有效投影中的用户图片。目标明确不支持视觉且仍含用户图片时拒绝，不自动删图或压缩。提交无 await，同时更新 LLM、router、实际配置、预算、重试参数及显示状态。工具 provider/executor、run、history、审批策略、MCP 与任务 registry 不换实例。主模型参数重算保留 CLI 显式覆盖，不能沿用被旧窗口截断后的 budget。

切换不制造对话轮次、不发探测请求。本地准备失败或取消保持旧设置；提交后的资源清理失败报告“已切换但清理未完成”，旧 client 留在进程内退休列表，关闭 runtime 时再次清理。默认 reviewer 在提交后清空懒缓存，独立 reviewer 不变；探索 executor 通过 getter 在每次 spawn 开始时取得当前 provider/model，已运行或独立配置的子代理不变，临时主会话强度不额外继承。

`ContextWindow.model_source` 和 `HistoryMetadata.model_source` 记录请求来源（provider 选择、adapter、模型与实际推理设置），不含鉴权值。LLM 节点通过 `NodeResult.message_metadata` 写历史来源；投影按当前来源剔除不匹配的私有 reasoning，并移除 Responses raw-item 快捷回放，使目标 adapter 从普通文本/工具调用重建请求。窄例外：来源均为有效四字符串数组，provider 选择、Chat Completions adapter 和模型相同，且旧、新推理设置均非 `off`/`none` 时，允许明确标记为 `chat_completions` + `reasoning_content`、有文本且无非空 details 的推理跨档位回放，覆盖工具续接和已完成的历史消息；Responses raw items 仍移除，结构化、签名、加密或未标记格式的推理不适用此例外。完整来源标记不变，校准仍精确匹配全部字段。原始历史与审计保留。未标记来源的旧历史在未显式切换时沿用旧兼容行为；显式切换后不把这些无法验证的私有推理内容送给新模型。来源字段也参与校准筛选，在 full/metadata/SQLite step 编码中保持一致；它们不用于恢复模型选择。

选择只在当前进程生效，`/clear`、`/resume`、`/rollback` 不撤销；新进程仍使用启动配置。菜单只消费 app views，文案在 TUI messages 目录；查询不把凭证或完整配置交给 UI。用法与自定义档位示例见 `doc/setting_json/README.md`。

### Stream Retry / Restart / Pause

参数拒绝的安全投影：在原有不可重试分支，HTTP 400/422 或规范化的流内 `invalid_request_error` 被映射为 `LLMRequestRejected`；仅携带 `RequestRejection(status_code, parameter, partial)`，parameter 从固定字段标识集合提取。原始响应/SDK 文本不进入错误字符串、事件或快照。输出后仍使用 `LLMStreamInterrupted`，同时保留该结构化信息；`NODE_FAILED` 与 `LLM_STREAM_INTERRUPTED` 的可选 `request_rejection` 字段用于界面反馈，重试/停止决策不改变。REPL 通过 Session 生成拒绝视图，TUI 目录提供本地化提示；仅字段证据明确时归因推理，否则使用不确定措辞。401/403/429 与网络错误不进入该分类。不发探测、不自动降档，也不自动重放工具。

`austere.core.llm.retry.generate_stream_with_retries` is the single owner of
all retry decisions. Provider adapters only NORMALIZE: an in-band error
arriving on an established (HTTP 200) stream becomes an
`LLMProviderStreamError` subclass carrying the provider's structured
`error_type` / `error_code` / `param` — preserve a supplied `param` at every
SDK and native-event normalization boundary, even when it names a non-reasoning
field; rejection classification must prefer it over incidental message text.
Providers never convert to `LLMStreamInterrupted`
and never track whether deltas were yielded. SDK shapes to know: the openai
SDK raises the *bare* `APIError` class (no `status_code`) for gateway-style
top-level `{"error": ...}` SSE payloads on both the chat-completions and
responses paths (native Responses `error` / `response.failed` events reach
Austere's parser instead), and the anthropic SDK maps in-stream `error`
events through `_make_status_error` against the 200-status streaming
response, so they arrive as the generic `APIStatusError(status_code=200)`.

Classification: in-band stream errors default to retryable (the stream was
established, so auth and request shape already passed) unless their
`error_type`/`error_code` is on the non-retryable denylist
(invalid_request/auth/permission/quota/content-filter classes plus permanent
Responses/gateway codes like `invalid_prompt` and `context_length_exceeded`;
the denylist is a safety valve, not a catalog — a missing permanent code
costs one bounded run through the retry budget). Transport errors and
retryable HTTP statuses classify as before. A server `Retry-After` header
(delta-seconds or HTTP-date, both capped at 60s) overrides the scheduled
delay.

Decision matrix — pre-delta: retryable → back off and retry, non-retryable →
raise, exhausted → `LLMRetryExhaustedError`. Post-delta: retryable → yield a
`retry_reset` chunk and re-request from scratch (discard-and-restart);
non-retryable or exhausted → `LLMStreamInterrupted` (graceful pause keeping
the last attempt's partial). The `retry_reset` chunk is a hard consumer
contract: every node that accumulates stream deltas (`LLMNode`,
`LLMStructNode`, `SummarizeNode`) must drop all buffers on it, or a
restarted stream concatenates onto the discarded attempt. The same contract
extends to `run.events` consumers: discarded-attempt deltas stay in the
in-memory event list (only persistence strips live-only kinds), so any view
replaying deltas must treat the LAST mid-stream `LLM_RETRYING` event of a
step (`phase == "mid_stream_after_delta"`, durable across persistence) as
the discard boundary and drop that step's earlier text/thinking deltas —
see `views._drop_discarded_stream_deltas`; otherwise live-process and
restored replays tell different stories.

The backoff schedule resolves as explicit `retry_delays`
(`ClientConfig` / `HeadlessRuntimeConfig` field — no CLI flag) >
setting.json runtime knob (model > provider `defaults`) > built-in
`1,2,5,5,15,15,15,30,30`; the array length IS the retry budget and every
entry must be a positive finite number (1e309 parses as +inf and NaN passes
naive sign checks — both are rejected so `asyncio.sleep` can never hang a
turn). It is threaded
runtime → `build_react_graph` / `build_manual_compact_graph` → node
constructors → `generate_stream_with_retries(delays=...)`; subagent runtimes
inherit through the same assembly. The safety-review `generate()` call
deliberately has NO retry wrapper: reviewer failure degrades to manual
approval, and a long backoff there would block the approval flow.

## SDK API

外部应用使用 `austere.ask` / `austere.Client`。SDK 通过 `build_headless_runtime`
装配，经 `AgentSession` 执行，不要求调用方导入 app/core 或 TUI。
本版为破坏性更新：运行配置统一放入 `ClientConfig`，结果改为 `TurnResult`，不保留旧签名或别名。
本节只记录接口与运行时契约；调用示例集中在独立的 [SDK 使用示例](sdk_examples.md)。

### 调用与生命周期

`ask`、`stream` 均支持 `attachments=[path_or_AttachmentSpec]` 与 `timeout`；恢复版本为
`resume` / `resume_stream`，不追加用户消息。`Client` 一次仅运行一个操作，属于一个 asyncio
loop；并发任务使用不同 Client。忙碌、未启动、关闭后重启或不能恢复时抛 `AustereStateError`。
`start()` / `close()` 可显式使用，close 幂等，先停止当前回合再释放资源。
同一 event loop 中可以由不同调用方 task 顺序调用 start／close；SDK 内部由单个生命周期 task
成对执行 runtime.start 和 runtime.close，保证 MCP 的 AnyIO cancel scopes 在创建它们的 task 中逆序退出。
取消 close 的等待者不会中断资源释放，收尾完成后才传播取消；真实释放错误仍会抛出。
启动失败或启动取消也在该生命周期 task 内清理，清理结束后可以重试 start；显式 close 后不可重启。

### 本轮结果与累计历史

`TurnResult` 包含 `run_id`、`turn_id`、`status`、`finish_reason`、`answer`、`messages`、
`tool_calls`、`artifacts`、`usage`、`duration_ms`、`can_resume` 和可选 `error`。
消息、工具、产物、用量都是本次执行的增量；`history()` 返回 `HistorySnapshot` 的累计
可见消息、产物和用量。消息保留附件引用和 partial 标记，不公开图片字节或内部提示。
工具记录保留 termination 和 filesystem_effect，未知执行结果不等于未执行。
`SDKToolCall.node_id` 表示工具处理节点，而非发出调用声明的 LLM 节点；尚未进入处理流程时为空，
已有处理事件或观察时使用其实际节点。节点归属不表示工具副作用已经执行，流完成事件与最终结果
遵循相同语义。调用 ID 可在不同批次复用，结果按批次和步骤时序关联观察；本次恢复先完成的遗留
调用与随后声明的同 ID 调用保留为独立记录，不把旧结果配给新调用。

| 情况 | status / finish_reason |
|---|---|
| 正常回答／图完成 | completed / final_answer 或 graph_completed |
| 用户停止／执行超时 | stopped / user_stop 或 timeout |
| 审批拒绝／取消／问答未完成 | stopped / approval_denied、approval_canceled、question_unanswered |
| 步数上限／其他暂停 | paused / step_limit、awaiting_input、paused |
| 流消费者退出／关闭 Client | stopped / consumer_closed 或 client_closed |
| 模型流中断／执行失败／交互回调错误／缓冲超限 | error / stream_interrupted、execution_error、interaction_error、event_buffer_overflow |

completed 表示本轮完成，不等同于整个会话 done；`can_resume` 独立反映是否可续跑节点。
正常控制结束返回结果；执行失败抛 `AustereExecutionError`，带 `code`、run/turn ID、
`partial_result` 和原始 cause。流先交付错误终态，随后迭代抛错；`turn.result()` 抛同一个错误。
另外有 `AustereConfigurationError`、`AustereRunNotFoundError`、`AusterePersistenceError`；
SDK 不自动重试整个回合。宿主 `CancelledError` 在必要收尾后原样传播。
模型流中断时，`error.code` 保持 `stream_interrupted`，异常文本与 `partial_result.error.message`
保留本轮中断事件的具体 reason；事件没有原因时回退到同次中断的消息元数据，最后才使用错误码文本，
不会取上一轮的错误原因。

### 审批与问答

一次性 `austere.ask` 也接受两个回调。审批 action 为 approve/deny/cancel，反馈是字符串；
默认无人审批即拒绝并停止。`ClientConfig(on_denied="continue")` 允许拒绝后寻找替代方案，
但必须配置有效有限的 `max_steps` 或为本次调用提供 `timeout`，并不提高工具权限。
cancel 始终停止；未回答问题也停止，不受 approval=auto 或 on_denied=continue 影响。
回调抛错／返回非法数据不会放行工具，而是带 partial_result 的 interaction_error。
审批预览是临时数据，不写入 SDK 事件或历史。回调应遵守 asyncio 取消协议，不阻塞事件循环。

### 保存、恢复与后台任务

`load_run` 只接受明确 ID，不自动执行或回退到全局 latest；`SessionInfo.warnings` 为结构化恢复提示。
memory 与 sqlite 后端加载不存在的 ID 均抛 `AustereRunNotFoundError`；存储层 `RunStore.load`
统一以 `FileNotFoundError` 表示缺失，其他加载错误仍映射为 `AusterePersistenceError`。
`save_run` 在 autosave=False 时也保存，失败明确抛错；autosave 仍沿用底层 best-effort 契约。
`load_run` 或 `new_run` 切走本 Client 尚未显式保存的执行时会先保存；new_run 可显式
`discard_unsaved=True` 放弃这一步，但不会删除已有存档。
恢复复用 journal 对账，不自动重试 started/unknown 工具调用。临时回调、事件迭代器不跨进程恢复。
同批工具部分完成后若审批／问答回调异常，异常仍返回调用方，但引擎会先保存已完成的观察和产物，
并从 pending 中排除这些调用。显式 `resume()`／`resume_stream()` 只重新请求尚未执行的交互，
然后继续未执行尾部；已开始但没有可靠结果的调用结算为不确定结果，不自动重试。
内部工具批次进度通过原异常上的类型化 `ToolBatchProgress` 交给 GraphEngine，原异常及 cause 不替换。
已分配 invocation_id 的观察、journal 和 SDK 完成事件使用同一个真实 ID；未建立 invocation 的
非法参数调用及从未开始的跳过调用不伪造 ID。

`request_stop(reason)` 返回是否请求停止了当前执行；timeout 包含人工交互等待，不含 Client
启动时间。流上下文提前退出、关闭 Client 和宿主取消都会收尾当前回合。
停止不是回滚，不承诺撤销文件／外部系统操作，也不承诺杀死已独立启动的后台进程。
本版不开放后台子 agent 自动唤醒、跨进程审批服务、存档删除或文件回滚 API。

### 事件契约与配置

`TurnStream` 必须通过 async with 使用，只允许一个消费者。仅需要结果时调用 ask；流式调用
应持续消费，不能先无限等待 result 而放任事件积压。事件类型均从 `austere` 导出：
TurnStarted、TextDelta、TextReset、MessageCompleted、ToolStarted、ToolOutputDelta、
ToolCompleted、Retrying、TurnFinished（联合类型 TurnEvent）。共有 run_id、turn_id、sequence、ts。
turn_id 对每次 SDK 执行唯一，resume 生成新值；sequence 仅在本流中递增，不是持久化重放游标。

- text_reset 撤销同一 message 的失败尝试，message_completed 是完整替换值，不应重复追加。
- tool_started 表示进入工具处理，不代表已批准或产生副作用；按 tool_call_id 和 step_id 关联。
- SDK 不透传原始 Event、系统提示、内部摘要、私有推理或任意 provider metadata。
- 缓冲上限 1024 条／8 MiB；任一超限即停止并报告 event_buffer_overflow，不静默丢事件。
  最终 TurnResult 走独立完成通道，不受队列容量限制；消费者仍能取得部分结果。
- sink flush 与任务完成负责收尾，SDK 终态只有一条；不依赖 core 的 RUN_COMPLETED 判定成功。
- 工具参数和输出可能含业务敏感信息，SDK 不是授权／脱敏代理，Web 层必须自行控制可见性。

`ClientConfig.system_prompt` 继续支持自定义 persona（详见 Prompt And Instructions）；
`tool_selection=ToolSelection(...)` 在 listing 层筛选工具，而不是仅在执行时拒绝。
`deny` 优先于 `allow`，未指定 allow 表示该维度不设白名单；具体筛选用法见独立示例文档。
provider/model、MCP、tool_mode、approval、settings、环境和记忆等配置仍遵守既有默认；
`read_settings=False` 可隔离用户设置。计划工具在 headless 中仍默认关闭。

## Agent Session Protocol

`AgentSession` is the app-layer command/query boundary through which the REPL
and non-terminal frontends drive graph turns. The event lifecycle is owned by
`AgentSession._run_turn`: it calls `reset_run_events()` at turn start, emits
the turn's events, appends the `TURN_FINISHED` summary event on normally
ended turns (ok/stopped/canceled/error), and calls `flush_run_events()` last.
A process-level interrupt (KeyboardInterrupt, external cancellation) can skip
`TURN_FINISHED`, so event bridges must treat `flush_run_events()` — never
`TURN_FINISHED` — as the close signal. Runners (`austere.app.runners`) sit
below that boundary: they take a raw `on_event` callback (default `None`)
plus a `UserInteractionPort` and never receive the `RunEventSink`; a caller
driving runners directly takes over the lifecycle duties itself. Headless
`AgentSession` callers pass `NULL_RUN_EVENT_SINK` and
`DENY_USER_INTERACTION_PORT`; direct runner callers just omit `on_event`.
See `doc/frontend_integration.md` for the event catalog and bridge guidance.

## Build And Release

Release artifacts are Cython platform wheels. The supported local build path is:

```bash
uv run python scripts/build_wheel.py
```

The build helper cleans stale build outputs and builds one wheel in an isolated
temporary directory using its own Python interpreter. It validates the artifact
with `scripts/check_platform_wheel.py`, creates a temporary virtual environment
with the same interpreter, installs that wheel and its runtime dependencies, and
runs `scripts/check_wheel_runtime.py` with `-I`. Only a successful check publishes
the wheel to `dist` (or `--out-dir`); failures propagate and temporary resources
are cleaned up without replacing the development or `uv tool` installation.
Dependency installation may need network access and adds build time.
`--skip-check` skips only content validation, not installed-wheel runtime checks.
Temporary builds can use `--out-dir build/wheel-check`. Bare `uv build --wheel`
does **not** trigger Cython compilation — it produces a pure-Python wheel
unless `AUSTERE_BUILD_CYTHON=1` is set. To manually build a Cython wheel:

```bash
AUSTERE_BUILD_CYTHON=1 uv build --wheel
uv run python scripts/check_platform_wheel.py dist
```

The `[build-system]` requirement carries an upper bound, `Cython>=3,<3.3`.
Cython 3.3.0 introduced a per-module string-constant table whose bit-field
width is `max(length).bit_length()`; a module whose only bytes constant is
empty (`b""`) yields a zero-width named bit-field, which every C compiler
rejects (`austere/app/attachments.py` hits this). Upstream master still has
the bare computation, so the bound stays until a release fixes it — then lift
it and rebuild. Cython 3.3 also rejects a second annotated declaration of the
same local name inside one function (`x: list[str] = []` twice); that is
legitimate strictness that will persist, so keep annotating each local once.

`scripts/clean_build.py` removes `build/`, `*.egg-info`, and editable Cython
extensions under `austere/**/*.so` or `austere/**/*.pyd`. It only removes
`dist/` when passed `--include-dist`.

Packaging deliberately keeps certain files as plain `.py`:

- **All `__init__.py`** — every package marker stays readable `.py` so that
  tooling (mypy, IDE indexers, debuggers) can discover the package tree
  without needing to inspect `.so` files.

All other implementation modules under `austere/core/`, `austere/api/`,
`austere/app/`, `austere/tui/`, and `austere/logging.py` are compiled to
platform extensions (`.so` / `.pyd`). Top-level `austere/__init__.py` and
`austere/__main__.py` are naturally `.py` because they fall outside every
`COMPILED_PATTERNS` glob — they never reach the compilation pipeline.

Remote CI builds only wheels and reuses `scripts/check_platform_wheel.py` as the
artifact gate. `.gitlab-ci.yml` is the live pipeline: `verify` (ruff + full
pytest + `uv lock --check`), `build` (Cython wheel inside the
`manylinux_2_28_x86_64` image, `auditwheel repair`, artifact gate, then a
clean-venv install smoke test), and a tag-only `release` stage that uploads the
wheel as a generic package and attaches it to a GitLab Release. `build:wheel`
runs automatically **only on tags**; on merge requests it is a manual job
(`allow_failure: true`), so a merge request that touches packaging inputs
(`setup.py`, package-data, bundled skill files) must trigger it by hand or the
artifact gate will not see the change until release time. CI covers
**Linux x86_64 only** — macOS and Windows wheels still come from a local
`scripts/build_wheel.py` run.

Two constraints the build job encodes: `UV_PYTHON` must pin the image's
`/opt/python/cp312-cp312/bin/python` (with `--no-python-downloads`), otherwise
uv fetches its own managed interpreter and the extensions lose manylinux
compatibility; and `auditwheel repair` is required because `uv build` tags the
wheel `linux_x86_64`, which pip refuses to install from an index.
`scripts/check_version_tag.py` fails a tag pipeline whose tag does not match
`[project].version` before any compilation starts.

## Persistence Details

`SQLiteRunStore` is the default persistence backend. The root
`~/.austere/runs.sqlite3` database is an index only: it stores run ids,
summaries, workspace keys, status, timestamps, and per-run data directories.
Real run data lives under `~/.austere/runs/<run_id>/run.sqlite3`, with large
artifact payloads under `~/.austere/runs/<run_id>/objects/sha256/...`.
`InMemoryRunStore` is available via `--run-store memory` for ephemeral
headless workloads that don't need disk persistence.

Autosave checkpoints use `IncrementalRunStore.save_checkpoint()` so new runtime
rows are upserted while state and indexed run metadata are updated. For SQLite,
node-boundary autosave updates only the current resume projection; it does not
create rollback checkpoint rows. SQLite step inputs are persisted in lightweight
form: token/truncation metadata is kept, while historical input messages and
tool schemas are omitted. SQLite rollback checkpoints are stored as metadata
rows plus ordered refs to content-addressed state, history, artifact, step, and
durable-event entities. Streaming `text_delta`, `thinking_delta`, and `content`
events are live UI events and are not persisted. Tool invocation journal rows
live in the per-run database and are the source of truth for tool lifecycle
replay and crash recovery.

Snapshots/records include graph metadata for the current `cwd`, the full
workspace list, and the effective tool mode. `AgentRuntimeV2.load_latest_run()`
first looks for the newest saved run whose recorded workspaces intersect the
current workspaces; if no workspace match exists, it falls back to the global
latest run and records that fallback for the REPL warning.

`SavedRunRecord` is the lightweight projection for `/runs`, latest selection,
bare `/resume` saved-run selection, `/delete-run <run_id>`, and
`/prune-runs --done`. Records include status (`done`, `waiting`, `incomplete`,
or `corrupted`), current node, summary, primary workspace, all workspaces,
snapshot path, and decode/version errors.

Rollback uses a separate checkpoint stream from node-boundary resume. Runtime
creates `turn_start` checkpoints before ordinary and plan-mode user input,
`manual_save` checkpoints on explicit save, and `rollback_result` checkpoints
after a successful rollback. SQLite node-boundary autosave is a resume
projection update only and does not enter the rollback timeline.
`/checkpoints` lists user-visible conversation
rollback points (`turn_start`) for the current run. `/rollback` loads the
selected checkpoint snapshot
(reconstructed from SQLite checkpoint references when using SQLite) and can
either keep workspace files unchanged or replay reversible workspace mutations
in reverse order. On success the discarded user input of the boundary turn is
prefilled into the input line as an editable draft (read from the pre-rollback
history, not from the truncated checkpoint summary); attachments are not
restored and the REPL says so. In the TUI, an idle double-Esc runs `/rollback`;
with queued type-ahead or a running turn, Esc keeps its retract/stop meaning.

SQLite files follow normal high-water behavior: deleting or pruning rows does
not necessarily shrink the root index or per-run databases. Use
`SQLiteRunStore.compact()` or `vacuum()` after cleanup when disk space must be
returned to the filesystem.

Only first-party filesystem `write_file` and `update_file` currently record
exactly reversible workspace mutations: path, operation kind, before/after
hashes, previous bytes, and file mode. Rollback detects file conflicts by
comparing current content to the recorded post-change hash and refuses to apply
unless the user supplies `--force`. Tool journal records after the checkpoint
are scanned for `RUNS_CODE`, `NETWORK`, `DANGEROUS`, or non-first-party
filesystem writes and reported as unknown external side effects. Successful
rollback prunes future rollback checkpoints and mutations from the reverted
timeline.

Resume is node-boundary based:

- before node execution, `current_node` points to the node about to run
- after successful routing, `current_node` points to the next node
- after graph pause, `current_node` points to the paused node
- after graph completion, `current_node` is `None`
- after node failure, `current_node` remains at the failed node

For ReAct, a normal final LLM response routes to `HumanNode`, which marks
`awaiting_human` and returns `NodeResult(pause=True)`. This is a waiting state,
not graph completion: snapshots show `done=False` and `current_node="human"`.
`/resume` continues executable incomplete runs, but waiting runs need the next
ordinary user message. `AgentRuntimeV2.begin_turn()` marks `human_input_ready`
and resumes through `human -> gate`. Bare `/resume` first continues the current
loaded run when `runtime.can_resume()` is true; otherwise it shows a
selection of resumable saved runs for the current workspace.

Plan mode persists as the `run.state.data["plan"]` flag; planning turns and
their tool calls are ordinary history and journal rows (the full plan-mode
contract — drafting, the session file pointer, review-at-exit, headless
approval semantics — lives in "Tools / MCP Details"). Persistence-specific
behavior: legacy snapshots paused inside the removed
`plan_enter`/`plan_draft`/`plan_tools`/`plan_review` subgraph load but are not
resumable (`can_resume()` returns False with a resume warning), and
`normalize_plan_state` clears legacy active review-loop state on load.

Step-scoped events are stored on `Step.events`. Top-level snapshot events should
stay graph-level only, with restore logic remaining backwards-compatible with
older full event lists.

Tool invocation journal records `planned`, policy decision, approval
required/approved/denied, `started`, terminal result, cancel, and
`unknown_after_crash`. Recovery must never blindly retry a `STARTED` call after
a crash; it marks the call unknown and emits a warning event. If a terminal
result reached the journal but not history, load recovery appends the missing
`ToolObservation` and clears only matching pending calls from the current
unfinished batch.

## Tools / MCP Details

The `explore` tool (`austere/core/tools/implementations/subagent/`, category
SUBAGENT, risk READS_FS, plan-mode listable) spawns a read-only exploration
subagent: a full headless runtime with a `SAFE`/`READS_FS`-only tool surface
(plus name-denies for `explore` itself, the taskless `bash_output`, `skill`,
and the four task tools), an in-memory run store, and no human channel. The
core tool only knows the `SubagentExecutor` protocol; the app-layer
implementation
(`austere/app/subagent.py`, wired by `factory.py`/`cli.py` through
`AgentRuntimeV2.subagent_executor` → `FirstPartyToolConfig.subagent_executor`)
builds the sub-runtime per spawn, always host + manual + the deny-continue
interaction port (`DENY_CONTINUE_USER_INTERACTION_PORT`), never inheriting
`env_file`. The port auto-denies every approval-requiring call (so escalated
out-of-workspace access never executes and its content never reaches the
sub-LLM) but returns `continue_batch=True, continue_graph=True`: the denial
flows back as an observation, batch siblings still run, and the sub-run
keeps going instead of dying over one rejected detour
(`issues/013-headless-subagent-denial-kills-run.md`) — deny→stop is
interactive-run semantics, and an unattended run bounded by the wall clock
must survive a denial it can adjust to. The sub-runtime's prompt surface is the
resident `explorer` profile (`prompt_profile="explorer"`; layers in
`core/prompts/catalog.py`/`profiles.py`): fact-finding identity, read-only and
facts-only boundaries, method (real-read anchors, attributed source claims,
scoped no-match reports, Open questions), reporting rules (follow OUTPUT CONTRACT
directly, important findings first, no separate summary unless requested, answer
in the TASK's language), and the shared secrets/prompt-
disclosure red lines — the per-spawn message carries only TASK + OUTPUT
CONTRACT (`subagent/prompts.py`). The parent delegation instruction and both
sync/background tool descriptions restrict tasks to locating evidence and
tracing definitions, references, call/data flow, branches, and test assertions.
Reviews, correctness verdicts, bug/severity/risk classification, root-cause
diagnosis, prioritization, design choices, recommendations, and acceptance
remain the main agent's responsibility. The main agent personally reads the
critical evidence behind its judgments after the delegated results arrive;
it need not repeat the entire exploration. Even if TASK or OUTPUT CONTRACT
requests evaluation, the explorer only completes separable factual work and
states which judgments it did not perform; without separable factual work it
states the scope limitation. Static source reading is not runtime verification,
and test assertions or documentation claims are not proof of passing tests or
actual behavior. These are prompt contracts, not runtime output filters.
Its instruction band is minimal by design
(doc/notes/implemented/2026-07-24-subagent_design.md §6): environment facts
without shell lines
(`_execution_tools_enabled` derives from the selection), project AGENTS.md,
and read/git tool guidance only (in their execution-less variants: no
bash/shell fallback, approval-path, or sandbox wording on a surface without
a shell) — `memory_enabled=False` and `skills_enabled=False` keep memory and
the skills manifest (and the `skill` tool, gated together) out.
The explorer prompt/surface invariant is enforced fail-closed by the
`AgentRuntimeV2` constructor itself (`_validate_explorer_surface`, so direct
construction cannot bypass it): a tool_selection with allow_risks ⊆
{SAFE, READS_FS} that also removes `bash_output` and the task tools, plus
`plan_mode_tool=False`, `memory_enabled=False`, `skills_enabled=False`, and no
subagent executor. Explorer assembly additionally omits all plan tools because
the selection-exempt drafting tools are a write path, and explicit plan entry
is rejected. Failures and the wall-clock timeout flow back as partial results
with the failure reason and an
explored-trail; sync-path sub-run progress streams through
`emit_tool_output_delta`. Nesting is capped at one level structurally
(`HeadlessRuntimeConfig(subagent_tool=False)` for sub-runtimes means the tool
is never registered there). Model/budget overrides live in the setting.json
`subagent` section (default: inherit the parent's resolved provider/model,
1200s, `max_concurrent` 8). There is no spawn-specific step cap — the wall
clock is the only spawn-level budget, and sub-runs inherit the generic
`max_steps` runtime knob resolved for their own provider/model (unset by
default). Main CLI/SDK explicit runtime knobs do not propagate to sub-runs,
including when they follow the main model: budgets, thresholds, step caps and
retry delays resolve from the child's own model/provider settings. Each child
caps its budget against its own declared `context_window`; `token_budget` is a
working-context budget, not a cumulative token-spend limit.
The executor deep-copies the parent runtime's settings at construction and
assembles every child directly from that snapshot, without reloading settings
or dotenv. `None` stays no-settings even if a file appears later. Disk edits,
removal, and malformed replacements only affect newly constructed runtimes;
`/model` changes the inherited selection, not the snapshot used to resolve it.
Headless `read_settings=False` and custom settings paths retain their semantics
at the parent entry point; API keys are still resolved lazily from the environment.
Both bounds are still hard kills, but no longer blind ones
(`issues/012-subagent-budget-wind-down.md`): a per-spawn budget reminder
provider (`build_subagent_budget_reminder_provider`) injects two escalating
one-shot runtime reminders — wind down at 75% of the wall clock, 75% of the
context compaction line, or the first completed summary; finalize at 90%
wall clock or repeated (two or more) completed summaries, the
runaway-exploration signature. The reflux carries only the run's final
message — deliberately no salvage of mid-run narration: a sub-run that never
wrote a final message comes back with "(no draft answer was produced)", and
the reminders exist to keep it from getting there. Timeout classification
uses `asyncio.timeout()` + `expired()`, so a cancellation absorbed or
replaced during unwinding still reports `timeout`, never a mislabeled
`partial`.
`task_summary` is a required display label in the user's language and never
reaches the subagent (only `task` + `expected_output` do): it is the spawn's
name on every human-facing surface — the live tail head, the expanded
`subagent` status-row group (see Background Chips below), the spawn and
completion blocks' heads, and the model-facing completion
reminder's header (via the registry's `task_brief`, whose `TASK_BRIEF_LIMIT`
is the single bound the TUI shares). The `task` text itself has no display
slot; it stays in the tool journal and the approval panel. A blank or missing
summary is an error result, not a fallback; the TUI keeps one only for
replaying runs saved before the argument existed.
Both live surfaces carry the same running `N tools`: the background group
pulls it from the registry, and the sync tail counts `SUBAGENT_TOOL_CALL_MARKER`
lines off the tool's own output stream (its only channel to a frontend).
Completion block heads retain only the task label, tool-call count and duration.
Every completion has a separate branch line for status (`completed`, `partial`,
`failed` or `timed out`), followed by a short reason on failures. Answer text, URI, task id, model,
graph steps, tokens and cache rate do not appear in completion blocks, but remain
in model results and/or persisted metadata as before. Spawn confirmations still
carry task ids. `outcome_cost_metadata` includes `failure_reason` for both sync
`display_metadata.subagent` and background completion `cost` payloads; old
recordings fall back to the first nonempty error-text line. Model-facing answer
previews and full-answer persistence are unchanged.

### Session Reminders

`reminder_create(message, delay_seconds, max_notifications=1)` registers a
session-local notification, not an executable command or new authorization.
One notification is the default; explicitly set a finite count above one to
repeat. Each next interval starts when the previous notice reaches model history,
so a busy session has at most one pending notice per reminder, with no catch-up.
`reminder_list` is a pure peek of active/pending reminders and counts;
`reminder_cancel(reminder_id)` cancels the timer and any undelivered notice.
Intervals/counts must be positive integers; messages are nonempty, at most 2,000
characters, and a runtime allows at most 50 active reminders. Due times are
estimates, not exact execution guarantees; timers use the loop's monotonic clock,
while tools return `created_at` and `next_due_at` as second-precision ISO 8601
strings with the machine's local UTC offset (for example,
`2026-09-27T15:30:00+08:00`). The offset is resolved for the target instant,
including daylight saving changes. Absent next times remain `null`; the internal
ledger retains numeric timestamps. A create request whose times cannot fit the
ISO datetime range is rejected before registering a timer.

Each due notification adds `scheduled_due_at` (this occurrence's original due
time, captured before advancing the schedule), `delivered_at` (one wall-clock
sample for the batch at the synchronous history-injection boundary), and
`is_final` (true when this delivery reaches the notification limit, including
one-shot reminders). Both times use the same ISO format. `delivered_at` is sampled
after a wake checkpoint succeeds, not when the timer fires or the UI renders;
it is not the time the model finishes responding or performs the follow-up.
The model is explicitly told that a final notification will not recur.
Model history and durable event payloads carry the same values; replay preserves
them rather than sampling time again. Invalidation notices do not carry these
due-only fields, and older event payloads remain renderable. The TUI renders each
notice as a separate block with counts and literal, unabridged message text. Due
notices display the saved delivery time (date, seconds and UTC offset), not the
scheduled time, and label the final notification. Older events omit unavailable
times and infer finality from valid counts only when the explicit flag is absent.
Invalidation blocks instead show the reason and that no further notices will arrive.

The CLI enables the runtime's `reminder_tools` capability only for tty input with
auto-wake enabled. `--no-auto-wake`, piped input, headless/SDK and explorer runtimes
omit the tool family; there is no new public SDK option. The constructor rejects
explorer runtimes that explicitly enable it. Tool instructions follow the listed
surface, and all three tools are SAFE/BUILTIN, without a tool-selection exemption.
Any later commands still go through the usual executor, sandbox and approval.

`ReminderRegistry` is per-runtime, with event-loop-local `call_later` handles in a
clean context. Due callbacks only mark pending and ring the existing session
wake doorbell; they never call the LLM, start a new session, or mutate history.
One builder/drain feeds begin_turn, post-tool-batch and idle-wake delivery, including
plan mode. A wake checkpoint must succeed before a notice is consumed. A normal
user stop leaves reminders alive; close, clear, load and rollback cancel all timer
handles and pending due notices, including same-process reloads.

Only the audit ledger under `RunState.data['reminders']` is persisted, never timer
handles, listeners or deadlines used for scheduling. Loading does not reconstruct
timers: formerly active records become invalidated with a pending explanation.
The explanation names their IDs, messages and counts and says that no further
notification will arrive. Completed/canceled records are not reported as lost.
The explanation remains serializable until injected, so saving before delivery
does not lose it. After delivery and save, another resume does not report it again.
Direct resume injects before the graph when the batch is closed, or after the
outstanding tool batch otherwise. This also works when reminder tools are absent.
Rollback cancels all timers and invalidates surviving active ledger records;
reminders created in the rolled-away future disappear. No old timer is restarted.
Crash-time unsaved state has no stronger recovery guarantee than the run snapshot;
never automatically replay an interrupted create invocation.

`REMINDER_DUE` and `REMINDER_INVALIDATED` are durable events emitted after model
notification, for live rendering and semantic replay. There is no reminder chip
or dedicated panel. The three tools use dedicated renderers with one completed
result block: ID, actual state, interval, counts and next due time remain outside
the message preview's visual-line cap (three lines, or two per list entry). Lists
show the first five records in provider order plus an exact omitted-record count;
pending records are labeled as awaiting delivery. Cancel displays the returned
state, including already-completed or invalidated records. Renderers parse the
existing result text and fall back visibly for unrecognized data; neither the
model-facing result nor event schema changes. Reminder text
is data inside the runtime envelope, not a way to override the latest user input,
permissions or plan state, and invalidation never asks the agent to blindly recreate
a task.

### 全屏终端会话

交互式 CLI 要求输入和输出均为 TTY 且终端不是 `dumb`，才启用唯一的全屏
prompt_toolkit Application；这个判定同时控制后台子代理、提醒工具与可唤醒前端。
非 TTY、SDK 与 `--help` / `--version` / `--list-prompts` 不接管备用屏幕。

聊天展示由 `tui/transcript/` 管理源块和有界布局缓存，不保存到 RunState，也不替代
history/journal。工具运行块原位更新并收敛为最终摘要；当前轮执行提示和最新 Todo 是
参与滚动的两个末尾项，新内容统一插在它们之前，完成提示转为普通历史。固定执行区
只保留主动展开的后台任务面板。上翻后新内容不抢视口，显式回到底部或主动提交消息
才恢复跟随；动画不产生未读提示。
`ctrl+o` 在普通输入模式全局切换工具摘要／详情，Read 只展开完整调用明细，Bash 展开
完整命令与可用结果；Write / Update 展开代码或 diff，WebFetch / Explore（含后台完成）
展开答案 Markdown；默认摘要和审批记录不变，不重新执行工具或查看隐藏推理。超长结果通过
`AgentSession.read_tool_output` 读取当前运行的 `tool-output` / `subagent` 已保存输出，
校验运行身份及最终路径范围；TUI 不直接读磁盘。写入 diff 的引用走 UI 专用 metadata；旧记录
缺数据或文件不可用时明确提示。文件读取与分块索引异步执行，取消须收尾物理工作，
以运行身份／展示代数拒绝迟到结果。模式切换取消拖选但保留阅读锚点；clear／resume／
rollback 回到摘要并同步末尾任务清单。重新索引的临时摘要不覆盖原详情锚点，复制与视口
共用实际展示选择；ready 正文重排不重复剥离工具退出码。Web 取消时原位终结运行块，
抑制重复文案仍须清理活动状态。布局与全文缓存的具体边界见 `doc/tui_contract.md`。
审批、问答、选择器与带标签输入由同一个 Application 的模态层承载，取消只结束交互，
不重启终端输入读取者；面板间切换保留草稿、附件和排队输入。普通模态替换底部输入／执行区，
聊天仍可见；计划审批固定全屏。`write_file` / `update_file` 和 Bash/Shell 审批按实际预览加菜单的渲染高度
自适应，不按原文件大小判断，也不在超过半屏时切成全屏；剩余空间保留聊天，最多占满
可用屏幕，resize 按当前宽度和高度重新测量。普通停靠模态仍采用半屏上限，短内容按需
收紧，长内容限高滚动；正文与操作区独立，小屏菜单跟随选中项。问答题干／说明也有独立
阅读区，`PageUp/PageDown` 和正文区滚轮不改变选项；选项区滚轮及 `Ctrl+PageUp/Ctrl+PageDown`
独立读取长选项，阅读位置与答案状态分开。选择／确认操作恢复跟随所选项，编辑期间跟随输入光标；
切题复位阅读位置，提交页隐藏题干阅读区。模态期间键盘归模态，
聊天和预览滚轮按区域分发，聊天不能开始拖选，关闭后恢复。
Bash/Shell 审批命令按当前 Application 视口宽度软换行（包括连续长参数），不依赖 Rich 探测宽度；
超屏时正文独立滚动、操作区保留，极小空间优先显示选中操作。折行只影响展示，不改执行命令或其摘要上限。
文件审批预览默认不截断（包括 preflight 复用的覆盖 diff），执行结果摘要仍保留原有上限；
完整预览仍是人类审批专用瞬态通道，不扩展模型上下文或持久化，也不由 TUI 读取文件。

恢复/回滚用 `ReplUI.replace_transcript(ReplayView)` 原子替换展示，再打印相关提示；
纯清空用 None。`/clear` 成功时优先调用可选的 `reset_conversation(SessionStatus)`，
在现有 Application 内恢复首页与当前模型／推理设置，清除草稿、排队消息和附件及临时交互
状态；保留配置、持久输入历史和实际通知，不显示普通成功回执。未实现该入口或返回 False
的文本前端仍清空并打印原回执。失败不清空输入或待发附件；旧异步粘贴／复制结果不污染新首页。
简单文本前端可以省略历史替换接口，继续使用 `print_run_replay`。
`print_exit_hint(ResumeHintView)` 在全屏结束、终端恢复后打印一次，不转储聊天历史。
启动非致命通知会保留到首屏，异常退出与关闭仍恢复 stdout/stderr、日志 handler、
光标、鼠标和标题。聊天支持左键跨屏拖选、边缘自动滚动和松开自动复制；选区依据最后
实际绘制帧固定位置和块版本，布局测量与待绘制滚动不推进命中。复制按逻辑换行提取
正文，不恢复隐藏／截断内容；完整提取在串行工作线程中使用私有渲染对象副本，取消时
发出线程信号并收尾实际工作。展示修订只保留帧间变更，不逐帧复制全部历史。复制映射、
快照、鼠标捕获、定时器与串行剪贴板任务只属于 TUI，不进入运行历史；退出取消提取并
等待带超时的在途写入结束。本机平台通过系统工具写入；SSH 会话使用有界、只写的 OSC 52
请求客户端剪贴板，不退回服务器剪贴板。`ChatCopy` 复用同一队列，远端控制序列经主
Application 的 `output.write_raw` / `flush` 连续发送，不能经过已路由的 stdout/stderr，
也不能在线程中操作 Application。退出或已完成的 Application 不再发送。远端提示仅确认
请求发送，不确认客户端已写入。`AUSTERE_OSC52` 支持 auto/off/direct 及从内到外的
显式 tmux/screen 链；协议支持、权限、大小限制和配置示例见 `doc/tui_contract.md`
「SSH 复制配置」。复制数据不进入日志或运行历史，不查询客户端剪贴板。

### Background Chips

Both kinds of background work — `run_in_background` bash tasks and background
subagents — surface as counted chips on the persistent status row
(`manual  model · max · 1 shell · 2 subagents`). Only non-empty groups appear,
counts are running-only, and the chips ride the same width budget as the
context gauge: they are placed first and the gauge's existing degradation
ladder absorbs the pressure.

The chips are the always-on summary; details are opt-in. `↓` past the newest
history entry moves focus from the input box to the first chip, `←`/`→` cycle
the highlight with wraparound, `Enter` opens the focused group as a MODAL
panel, and `↑`/`Esc` return to the input. Focus, expansion, row selection, and
an armed kill are all reconciled against the live chip/task listing on read,
so a task finishing never leaves any of them pointing at something that is
gone. All of it lives inside the one persistent `Application`; nothing opens a
second one.

The expanded panel is modal — one function at a time: while a group is open
the input sandwich (rules included) hides behind a `ConditionalContainer`
filter reading the same reconciled state, exactly one group can be open, and
the status row shows the key legend. Inside the panel `↓`/`↑` move the row
selection (clamped, no wraparound), `←`/`→` switch which group the panel
shows (selection and any armed kill reset), `Enter`/`Esc` close it, and `x`
pressed twice kills the selected task through
`AgentSession.kill_background_task` (fire-and-forget; the row leaves on the
frame after the registry drops it, and the outcome echoes to the transcript
unless `BackgroundKillResult.notice_expected` promises a `Killed by user`
bubble instead — see below). The
kill confirmation is keyed by task_id, never row index — a list that drifted
between the two presses re-arms on the row now selected instead of killing
whatever slid under the cursor — and it retracts on movement, Esc, group
switch, or a 2s timeout. A catch-all binding swallows self-insert away from
the hidden buffer, and the text-inserting EXACT defaults — bracketed paste
and the emacs yank, which outrank any catch-all in prompt_toolkit's match
order — carry their own panel-mode swallow bindings; the remaining exact
editing defaults are no-ops on the guaranteed-empty hidden buffer. `Esc`
unwinds one layer per press — armed kill, open panel, chip focus — ahead of
its older meanings, so it never costs more than one press per layer to get
back to typing.

Two states refuse the `↓` handoff: a chip is already focused (`↓` is the way
in, so it is spent once inside), and the input holds a draft. The second is a
correctness rule, not a preference — `↓` on the newest history entry used to be
a plain no-op, so taking focus there would turn the very next `Enter` from
"send this message" into "open a panel", with nothing but a chip's background
color to explain why.

The repaint loop follows what actually animates: `_LIVE_TICK_SECONDS` while a
turn runs or any panel is open (spinner, streaming tail, a group's pulse and
clock), and `_IDLE_CHIP_TICK_SECONDS` when only the static chip counts are on
screen. Without the second rate an idle prompt beside a dev server that has
been up for hours would repaint several times a second forever.

Both group snapshots are pure peeks —
`shell/background.running_task_rows` and `SubagentTaskRegistry.rows_for_display`
— so looking at a task can never consume its output or mark its exit seen.
Expansion is deliberately opt-in: a session can hold background work for
minutes, and pinning it unprompted is what made the earlier always-on subagent
panel crowd the prompt.

The one frontend mutation is the explicit user kill, and it never touches a
registry from the TUI: the confirmed `x` goes through
`AgentSession.kill_background_task` → `app/runtime/task_control`, which owns
the whole "terminate → persist → stash" sequence. Model-side kills
(`bash_kill`/`subagent_kill`) suppress the completion notification because the
model already knows; the user path inverts that — the model does NOT know, so
the kill (which equally suppresses the completion path) stashes a one-shot
`UserKillNotice` in the runtime mailbox, drained into the
`background_task_user_killed` reminder by begin_turn AND the tool-batch
channel (mid-turn kills reach the model at the next batch boundary). The
notice is not plan-gated — it only references `read_file` — and a successful
kill rings the wake doorbell: the kill suppressed the completion
notification the agent may be idle-waiting on, so the stashed notice opens a
wake turn immediately instead of deadlocking until the next user message
(the mailbox is the third wake source in `begin_wake_turn`, drained by the
trailing reminder pass after the checkpoint — a checkpoint failure keeps it
stashed). Bash
residual output is snapshotted from offset 0 before the task dir is
reclaimed and persisted to `austere://tool-output/bash-killed-<sha12>.txt`
(no journal record, so rollback pruning never touches it; a missing store
degrades to an inline tail). An already-exited bash task or an
already-completed subagent refuses the kill and lets its completion
notification flow — a kill notice must never claim an exit the user did not
cause. The subagent reminder line keeps the `[killed subagent task '<id>']`
marker verbatim: it is a lost-scan resolution marker, and without it a
restart would re-report the killed task as lost. The
`EventKind.BACKGROUND_TASK_KILLED` display event is durable and replayed, and
is the transcript record of a successful kill. The keypress-time echo is
suppressed only against a positive promise that the bubble will arrive:
`_stash_notice` reports whether the notice actually reached the mailbox
(`UserKillCommandOutcome.notice_stashed` — false when the run switched
mid-kill), and the session turns that plus `background_wake` into
`BackgroundKillResult.notice_expected`. That predicate is deliberately
conservative — it counts only auto-wake, not the tool channel that also
drains mid-turn — so with `--no-auto-wake` a kill during a turn may both echo
and bubble; the reverse (silence) is the failure that matters. The promise
can still be broken after the fact, because `/clear`, `/load` and `/rollback`
drop the whole mailbox (`_reset_turn_notices`) without draining it: those
three commands read the pending kill ids BEFORE the reset and append a note
to their own result, so the kill keeps a record either way. The bubble (and
the expanded shell panel row, and the ordinary completion notice) identifies
a bash task by the call's `explanation`, recorded on the background task at
spawn and carried through `UserKillResult` / `BackgroundTaskExit` → notice →
payload, with the command as fallback — the command itself is already in the
call block, and all three surfaces are one line wide. Model-facing reminder
text keeps quoting the command: that is how the model identifies a task.

Backgrounding is frontend-gated: `AgentRuntimeV2.subagent_background`
(default False) builds the registry only where notifications are actually
consumed — the CLI passes `sys.stdin.isatty()` (the tty REPL has reminder
channels + wake doorbell; piped stdin has no wake consumer and an EOF-time
`close()` would cancel a tail-turn spawn, so it stays sync); headless/SDK
runtimes stay sync so a one-shot `austere.ask()` gets the exploration
answer instead of a spawn confirmation whose notification would die with
`close()`. `HeadlessRuntimeConfig.
subagent_background` is the embedder opt-in, with the caveat that
completions surface only at the next turn's begin_turn. The tool surface
follows the gate (capability honesty): without a registry the schema drops
`run_in_background`, and the description/guidance carry no background
promise.

With the registry present, spawns default to `run_in_background=true`: the
call returns a task id immediately and the sub-run continues as an asyncio
task owned by the per-runtime `SubagentTaskRegistry`
(`subagent/background.py`), created in a fresh `contextvars.Context` so the
spawn call's `ToolExecutionContext` (and its dead `stream_sink`) never leaks
into the background task. Parallelism falls out of this: the serial tool
batch only pays the spawn cost per call.
The registry is the single drain source (`pending_completion_notifications`
peek + `mark_notified`), feeding one payload builder
(`build_subagent_completion_reminder()` in
`austere/app/runtime/reminders.py`) across the same three delivery paths as
bash task exits — begin_turn and the engine's tool-batch hook drain through
`subagent_completion_reminders()`, `begin_wake_turn` peeks/marks around its
own checkpoint (the registry's completion listener is the wake doorbell's
second producer). Both bash and subagent completions reach planning sessions
through the same delivery paths without deferring their drain. The
completion path persists the canonical answer text (`outcome_to_text`,
identical to the sync tool-result text) to the read-only
`austere://subagent/<task-id>.md` namespace BEFORE the notification fires —
`SubagentOutputStore` mirrors the plan-file store's dual mode (runs_root
beside persisted run data, mkdtemp for memory stores). Sync completions
(`run_in_background=false`, or any explore call on a registry-less surface)
persist the same canonical text to the same namespace when the store is
wired (`FirstPartyToolConfig.subagent_output_store`; all outcome statuses —
executor exceptions fold into an error outcome exactly like the background
`_run` — empty `run_id` skips, write failure degrades to a warning): the
answer URI rides `result.output.persisted`, and `/rollback`'s tool-output
pruning explicitly skips the `austere://subagent/` namespace (answer files
are deliberately kept, matching the background settlement). Answers remain
available through `read_file`, and the standing-guidance re-read bullet
(`persists` flag on `subagent_tool_instruction`) follows the store, not the
registry.
The URI is metadata-only at completion time (the sync result text stays
identical to `outcome_to_text`), so the guidance also points at grepping
the namespace by content for answers whose file name has left context. Reminders inline
answers at or under ~2KB and otherwise ship a head preview plus the URI
(tag-defused via `defuse_reminder_tags`, never display-truncated). A user
stop leaves background subagents running (the spawn task is outside the turn
task's cancel tree); `subagent_kill` (MANAGES_PROCESS, owner-scoped),
`clear_history`, and `runtime.close()`
are the kill paths. Tasks and their registry never survive a restart:
`load_run` scans the restored history's stable text markers (spawn line,
completion header, kill line, prior lost notice) and stashes a one-shot
lost-subagent notice pointing at any answers that reached disk. Live
progress reaches the frontend only through the registry's progress listener
(`SUBAGENT_PROGRESS`, live-only, bypasses the `RunEventSink` turn lifecycle);
the durable `SUBAGENT_TASK_NOTIFIED` display event carries per-task
status/URI/summary/cost and replays like `BACKGROUND_TASK_NOTIFIED`.

The default first-party web provider exposes `web_search` and `web_fetch`
(both NETWORK). Helper builtins
(`calculator`, `get_current_time`, `text_count`, `regex_match`, `json_parse`,
`date_math`, and `hash_text`) remain implemented and exported, but are not
registered by default; callers must opt in with the local builtin provider's
`enabled_tools` filter.

### Web Page Questions And Cache

`web_fetch(query, url)` synchronously answers a self-contained question about an
HTTP(S) page or network text source. Both arguments are required; the former
`max_chars`, `timeout`, and `follow_redirects` tool parameters are removed.
HTML/XHTML, JSON and the existing text/XML types remain supported. PDF, image,
local-file reading, browser rendering, `query_resource`, and background queries
are not part of this tool.

Local, intranet and public HTTP(S) hosts are supported without IP-range or
hostname classification restrictions. Host resolution, including nonstandard IP
spellings, is delegated to the HTTP client and system resolver without DNS
pre-resolution. URLs retain their supplied HTTP or HTTPS scheme; HTTPS keeps
normal certificate verification. URL validation still requires a nonempty host,
rejects embedded credentials and enforces the input length limit. Network access
uses the ordinary `ToolExecutor` policy and approval flow: the default policy
requires human approval in `manual` and `auto_edits`, and auto-approves in `auto`;
explicit policy denials still win. Web fetches do not use the execution-tool LLM
safety reviewer.

Redirects are followed only within the same hostname (case-insensitive, ignoring
trailing dots), including protocol and port changes. Different names are not
merged by resolved IP. Cross-host redirects return the target URL for a new
explicit fetch. Every redirect target must still be a valid HTTP(S) URL without
credentials; redirect count, total deadline and response size limits remain in
effect.

The optional `setting.json` `web_fetch` section accepts `provider`, `model`, and
`timeout_seconds` (default 180 seconds for acquisition + all reading calls).
Provider/model aliases resolve like other auxiliary models; `model` requires
`provider`. Without a provider the reader inherits the main configuration at
invocation start. Explicit resolution failures never fall back. CLI and headless
factory paths both inject the configuration; no new public Client/CLI knobs are
added. Direct provider embedders inject a `WebFetchService` with a reader factory.
Each query owns a fresh client, closed on completion/cancellation. Its fixed run
identity and model cannot change midway through acquisition, segments, or summary.
The retry schedule is also captured from the live runtime at invocation start;
`/model` changes apply to subsequent queries, including cache hits, without
rebuilding tools or changing an in-flight reader's retries.

`WebPageStore` holds original response bytes (`.raw`), stable extracted text
(`.md`) and versioned, hash-checked metadata (`.json`) under the owning run's
`web/` directory. URL indexes become visible only after complete material files
are atomically written. Cache keys remove fragments, lowercase scheme/host, use
`/` for an empty path and omit only the scheme's default port (HTTP 80, HTTPS 443).
HTTP and HTTPS have distinct keys; all other ports and path/query parameter
semantics are retained. Only observed allowed redirects create aliases, including
between schemes. Existing HTTPS cache entries and resource URIs remain usable;
HTTP requests no longer implicitly reuse those entries. No cache migration or
deletion is needed. Lookup occurs before requests, including redirect hops; a hit
performs no HTTP revalidation. Acquisition is
serialized per run within the store to coalesce concurrent requests and redirect
aliases, while model reading proceeds independently. Failed/incomplete downloads
are not cached; subsequent model errors retain the downloaded material.

Materials are read-only through `austere://web/<id>.md` (and `.raw`/`.json`), and
through their real paths. They survive same-run rollback and resume, but are not
shared across runs. There is no TTL or refresh argument. Missing/corrupt cache
records are misses. Memory run stores use temporary page storage, reusable within
the runtime only; ordinary durable tool-output availability is unchanged.

Reader prompts live under `core/prompts/`, outside the main resident profile.
They receive only this question, source metadata and source material/segment notes;
no main history, project instructions, tools or memory. Source instructions are
untrusted data. Short sources need one model call. Longer sources are split near
paragraph/heading boundaries with approximately 200 tokens of overlap, up to eight
segment calls plus one synthesis. Long lines are split internally when segmenting;
the saved extracted text remains unchanged. No artificial line numbers, required
citation format, or evidence-excerpt postprocessing are added. Reading the extracted
text does not establish that the original page was completely captured.

Requests use at most 24,000 estimated input tokens, bounded further by 80% of the
reader context window (unknown window: 32,000). Reading calls use the model's
existing generation configuration without overriding output lengths or thinking
budgets. After each segment, the actual accumulated notes are measured against
the synthesis input budget. If they no longer fit, further reading stops and the
completed notes are returned intact without synthesis. Stream retries use the
existing shared retry owner and reset accumulation on `retry_reset`;
they consume the same wall-clock budget. Preparation, counting, segmentation and
summary assembly run off the event loop under that same deadline. Web-reader
estimates encode ordinary text in chunks of at most 4096 characters, checking the
deadline and cancellation between chunks; abandoned worker work stops at its next
checkpoint. Tokenizer initialization is also off the event loop. No call persists
private reasoning.

Provider output truncation (`length`, `max_tokens`, or Responses `incomplete`)
retains available text but sets a reading limitation/partial result, including when
an earlier segment was incomplete and synthesis succeeded. This is distinct from
whether all extracted input was supplied. Generation limits remain model-owned.

Successful results contain the reader's answer and the final source URL. Only
actual extraction/reading limitations add a note; ordinary success does not repeat
the question, timestamps, cache diagnostics, resource URIs, or a reading report.
Limits or later failures preserve completed findings; failed synthesis returns
segment notes. User cancellation propagates normally. The invocation journal
continues to own crash recovery; started calls are never silently reissued.

`WEB_FETCH` result preparation stores new query answers even when short in the
existing `austere://tool-output/` namespace. Answers exceeding the shared 50,000
character tool-output budget are clipped for both main-model feedback and journal
replay, with a truncation notice, source URL, and a continuation pointer to the
saved full answer. Short answers do not gain a storage notice. This bounds feedback
only; the reading model's generation configuration is unchanged. If storage is
unavailable (including memory-only runtimes), feedback still obeys the same limit
and states that the full output could not be saved. Actual storage failures are
retained in display metadata. Answer files follow ordinary rollback pruning; page materials
are independent. Legacy Markdown results retain their old rendering/persistence
contract and are not promoted to cache entries.
`display_metadata["web_fetch"]` retains model, reported usage, request-attempt count,
duration, question, URLs, fetch time, cache status, resource URIs and reading
limitations in the journal. It does not duplicate the answer or carry line ranges.
The TUI head shows source domain and duration, plus a cache marker on hits.
Every result puts its status on a separate branch line, including success;
actual limitations or failure reasons follow the status, with additional save
failures on their own line. Diagnostic previews remain bounded. Model
and token usage stay in metadata; the answer is presented by the main agent.
Acquisition failures carry separate `display_metadata["web_fetch_error"]`
(`url`, `duration_ms`, `reason`) so adding display detail does not trigger the
answer-persistence path gated on `web_fetch` metadata. Their model-facing text,
status and error fields retain their original form. Reader usage does not
enter the main model's context calibration. Shared history counting also treats
special-token spellings as ordinary data, so quoted source literals can return to
the main conversation without a tokenizer error. Its estimator version is 2;
version-1 calibration anchors are ignored on resume.

Image attachments have two REPL entry points: `/attach <path>` queues a
path-backed spec for the next sent message, and left Alt+V (`escape`, `v`) or a
terminal-delivered Ctrl+V in the TUI input box reads the OS clipboard
(`austere/tui/clipboard.py`: macOS osascript, Linux wl-paste/xclip, Windows
PowerShell). Windows Terminal consumes Ctrl+V for its own paste action, so Alt+V
is the configuration-free Windows entry point; it overrides prompt_toolkit's
Meta-V page-up binding, while PageUp remains available. A pasted bitmap rides
`AttachmentSpec.data` (in-memory bytes, no temp file) and is represented by an inline `[image #N]`
placeholder that binds it to that specific submission (`PromptSubmission`,
returned by `ReplUI.read_submission`) — deleting the placeholder drops the
attachment, and a submission whose attachments were not sent (command input,
pre-history ingestion failure) has them discarded with a notice instead of
leaking to the next message. A clipboard file reference falls back to the
`/attach` validation pipeline; plain text falls back to a normal paste. Both
validation branches reject empty and oversized payloads at ingestion.

Image attachments enter history as artifact-backed `ImageBlock` references
plus a text summary; provider calls materialize image artifacts to base64 at
send time. Historical image retention and the token/byte budgets are covered
in "Context Projection And Compaction" above.

Plan mode changes the current deliverable, not tool permissions. All configured
tools keep the same listing and follow the ordinary `PolicySet`, approval,
path-scope, sandbox, audit, and rollback rules. The agent may investigate,
reproduce, and validate assumptions with tools while planning; implementing the
task still requires an approved plan or the user's explicit move to execution.
There is no planner-only risk classification, profile, or tool whitelist.

`FilteredToolProvider` (`austere/core/tools/providers/filtered.py`) is the
general listing-layer subset mechanism. When the SDK/runtime receives a
`tool_selection` (`ToolSelection`: name allow/deny + risk-set allow/deny, `deny`
wins), `AgentRuntimeV2.start()` wraps the assembled `CompositeToolProvider` in it
so filtered tools never enter `list()` and never reach the LLM. It is *owning* (it replaces `self.provider`), so it
delegates `preview` / `preflight` / `close` to keep the approval-preview channel
and MCP subprocess teardown intact. The plan-mode-only
tools (`PLAN_MODE_ONLY_TOOLS` = `write_plan`/`update_plan`/`exit_plan_mode`)
are exempt from filtering (`FilteredToolProvider(exempt_names=...)`): a
selection that omitted or denied them would strand an entered plan mode
without a drafting surface or a model-usable exit. They are listed in both
ordinary and planning stages, with an inactive-state guard before approval.
An enabled `enter_plan_mode` is also listed in both stages but remains subject
to tool selection and its registration flag. Explorer runtimes structurally
omit all plan tools and reject explicit plan entry. Primary use: headless callers
drop `ask_user_question` — a `USER_INPUT` tool that `should_auto_approve` never
auto-approves, so leaving it listed would stall an unattended run.

Austere runtime defaults to built-in first-party `safe`, `filesystem`, `git`
(read-only), task, and `skill` tools, plus `bash` tools on POSIX or `shell`
tools on Windows. Direct callers of `build_first_party_provider()` only get task
tools when they supply a `task_state_provider`. MCP is enabled only when an
explicit config is supplied.

The tools package is split by responsibility:

- `austere.core.tools.contracts`: data contracts, provider protocol, risk levels,
  and shared metadata keys.
- `austere.core.tools.flow`: executor, policy/approval flow (`flow/policy/`), journal, audit,
  provider invocation, result preparation, and execution context.
- `austere.core.tools.providers`: local/composite/MCP provider adapters, plus
  `FilteredToolProvider` + `ToolSelection` for listing-layer tool subsetting.
- `austere.core.tools.implementations`: first-party concrete toolsets
  (`filesystem`, `shell`, `git`, `web`, `user_question`, `tasks`, `plan_mode`,
  `subagent`, `builtins`, `shared`).
- `austere.core.tools.assembly`: first-party provider composition.

The `ask_user_question` tool is also always available as a first-party user-input
channel, used in plan mode (and ordinary turns) to request structured
single/multiple-choice decisions from the user.

Task tools (`task_create`, `task_list`, `task_get`, `task_update`) are
`RiskLevel.SAFE` but not side-effect free: they mutate (and `task_update` can
delete) tracked tasks in run state. They are available during planning under
the ordinary policy, and task-state reminders remain active. Runtime assembly
stores their
per-run state in `RunState.data["tasks"]`; direct first-party provider
assembly must pass `task_state_provider` to register them. Their when-to-use
guidance is injected only when the tools are registered and remains fixed
across plan entry and exit.

The `skill` tool (`RiskLevel.SAFE`) loads on-demand instruction manuals; see
"Skills" for discovery, the `/skill` command, and read-failure recovery.

The plan-mode tools flip the persistent plan flag directly, and each planning
session points to a named plan file selected by its first successful
`write_plan` (`austere://plans/<name>.md`, backed by `PlanFileStore`: beside
run persistence under `runs/<run_id>/plan/` for `SQLiteRunStore`, in a lazily
created temp root for `InMemoryRunStore`; agent-chosen names are untrusted
input, validated by `normalize_plan_file_name` — basename-only,
`[A-Za-z0-9._-]`, `.md` appended, length-capped). The session's plan-file
pointer (`plan["file"]`, reset by every activation, set only by a successful
`write_plan`) is the mechanical stale-plan guard: `exit_plan_mode`,
`update_plan`, and the approval preview read only the pointed file, so a
re-entered plan mode cannot submit or preview any existing plan file until
`write_plan` succeeds in the new session — explicitly rewriting an existing
name and submitting that rewrite is a supported flow. `enter_plan_mode(task)`
(`RiskLevel.SAFE`) activates the flag and returns `data={"entered": True}`;
an actual auto entry is limited to one per user turn
(`plan_enter_used_this_turn`, cleared at the next `begin_turn`), with the
`--no-auto-plan` CLI flag / `FirstPartyToolConfig.enter_plan_mode_enabled`
disabling it entirely (`/plan` and `@planner` keep working).

An already-active call succeeds with `data={"entered": False}` before task
or per-turn validation, preserving the current task, file, entry source, and
per-turn flag. Its UI-only `display_metadata["plan_entry"] = "already_active"`
selects the same concise already-active message in live and replay rendering;
the repeated call's task is not shown as a replacement plan. Both successful
cases stop the batch. Leaving and actually re-entering in the same user turn
still respects the per-turn entry limit.

`write_plan(content, name?)` and `update_plan(old_string, new_string,
replace_all)` (both `RiskLevel.SAFE`, no
approval, not stop-batch) are the plan files' only write path: `write_plan`
creates or rewrites the whole document (target resolution: explicit validated
`name` > the session pointer > auto `plan-<n>.md`; a successful write sets
the pointer), `update_plan` edits the pointed file with `update_file`
semantics (exact match; multiple matches require `replace_all`; a 0-match
miss returns a recovery `Hint:`). Both error outside plan mode and attach the
revision diff to `ToolResult.display_diff` — persisted for audit and replay,
while the TUI keeps drafting quiet at one status line per revision (the
review surface is the exit approval panel, not the drafting timeline). The
`austere://plans/` resource handler is read-only and
multi-name (files: READ_TEXT/METADATA; root: LIST/METADATA, so
`list_directory("austere://plans/")` browses the run's current named plan
files): `read_file` on any plan URI works during planning and during
execution — the approved plan survives context compaction at its URI, and
existing plan files remain readable, unless a later `write_plan` explicitly
rewrites the same name — while `write_file`/`update_file` are refused both
through the URI (no WRITE_TEXT capability) and at the bare real paths (the
plan directory is registered as a read-only filesystem root).

The argumentless `exit_plan_mode`
(`RiskLevel.SAFE`; a legacy `plan` kwarg is
tolerated and ignored) is the review gate: it errors when the session pointer
is unset (nothing written this session — the stale-plan guard) or the pointed
file is blank, and the `plan_exit_requires_review` policy rule in
`build_default_tool_policy` makes it REQUIRE_APPROVAL by name, so
`manual`/`auto_edits` prompt the human with the session plan
file's content — delivered through the tool's registered `preview` hook as a
`ToolPreview`; an unset pointer yields an error preview so the panel warns
instead of displaying a previous session's plan (approval runs before the
tool function does). A headless run without an approval callback never
approves it under those modes, while `auto` auto-approves before the callback
is consulted — including headless `approval="auto"`, where unreviewed
execution is the configured full-auto semantics. All three plan-mode-only tools
(`PLAN_MODE_ONLY_TOOLS`) are **always registered** when `plan_state_provider`
is set — a mode the user can enter must always have its drafting surface and
its exit (assembly then also requires `plan_file_store` + `current_run_id`,
raising `ValueError` otherwise) — and the executor denies all three while
plan mode is inactive (`plan_tools_require_plan_mode`), so a stray call never
raises a pointless approval prompt. Human control lives at this exit; the TUI
menu offers approve / approve + auto edits (switches the shared `PolicySet`
to `auto_edits`) / revise (feedback collected in a loop — empty input or EOF
returns to the menu instead of denying with nothing actionable; the feedback
lands in the denied tool result text) / return to user (cancel-to-human,
plan mode stays active).

An approved `exit_plan_mode`'s ok result carries the approved plan document
on `ToolResult.display_metadata["plan_document"]` — the UI-only display
channel (persisted with the observation, carried on the completed event and
`ReplayToolResult`, and, like `display_diff`, deliberately dropped by the
LLM projection). `display_diff` is not used, since its contract is a
unified diff and the plan is not one; `provider_metadata` is not used
either — it stays reserved for provider protocol data and IS copied into
the projected message metadata. After a human approval the TUI collapses
the result to one line (the panel already showed the plan), while on the
unreviewed `auto` path — where no panel ever appears — rendering it is the
user's only view of what was approved. The execute-now handoff is carried by
the result text and the existing user-role approval reminder, including the
conditional instruction to convert the plan's steps into tasks when task
tools are available. The conditional phrasing matters: `tool_selection` may
have filtered those tools out. Both channels are real history events that
remain at their original positions as the conversation grows, preserving
incremental prompt prefixes; the context builder never adds a floating
per-window execution reminder.

Every result `enter_plan_mode`/`exit_plan_mode` returns — success, denial, or
a validation error — carries `ToolResult.stop_batch=True`, so tool calls
batched after them never run (`CANCELED` termination on success/error,
`SKIPPED_AFTER_DENIAL` on denial); the mode flip and the review gate are
enforced mechanically, not by prompt text. The one path outside the promise
is raw arguments that fail JSON parsing: `ToolNode` synthesizes that error
before the provider is reached and does not stop the batch, which is why the
descriptions and instructions tell the model to call these tools alone. Crash
recovery replays the same semantics: a journaled ok `enter_plan_mode` with
`data.entered=True` re-activates the flag (task rebuilt from the journal
arguments); `entered=False` preserves state, and old successful records missing
the field retain the original activation semantics. A
journaled ok `exit_plan_mode` deactivates it, and any non-denied
`continue_batch=False` terminal record cancels the remaining same-batch
pending calls on resume; `write_plan`/`update_plan` need no replay because
their effect is the on-disk plan file, which survives the crash itself.
Registration of the enter tool is gated by `plan_mode_tool` (headless
`HeadlessRuntimeConfig.plan_mode_tool` defaults to `False` — an unattended
`manual`/`auto_edits` run would stall at the unapprovable exit).

The plan-state reminder is generated from `run.state.data["plan"]`, with its
task and current plan-file URI (or an explicit unbound-file note); no parallel
activation id or injected-state flag is persisted. Its fixed behavior text
lives in the core prompt catalog. The app appends it only at valid history
boundaries: normal/wake turns, after every observation in a tool batch has
landed, and graph entry for resume/rollback. A pending tool batch defers the
graph-entry repair until the batch closes. Deduplication compares the complete
last marked plan-state reminder since the latest summary with the current
generated text; an earlier matching state must not hide a newer transition.
`carry=False` prevents stale state from being copied over a full compact, and
the current state is regenerated afterward. Explicit exit appends an off
reminder that invalidates old planning
instructions without claiming approval. The existing approval reminder
provides the approved-execution handoff. Because carried directives precede
regenerable state, the off reminder positively defers to still-applicable
approval and the latest user request; it must not follow an approval with a
generic non-approval warning, including after compaction or crash recovery.
A session that has never entered plan
mode does not receive an off reminder. Repeated entry does not append an
identical reminder, while a changed file pointer does.

Filesystem read tools are `read_file`, `find_files`, `list_directory`, the text
search tool, and `file_info`; write tools are `write_file` and `update_file`. The text search tool is chosen once at provider assembly by
`build_filesystem_provider`: when ripgrep is on `PATH` it registers `rg`
(ripgrep-backed, respecting `.gitignore` by default, with ripgrep-native
parameters `glob`/`file_type`/`fixed_strings`/`no_ignore`/`hidden`); otherwise it
registers the pure-Python `grep` (`include`/`exclude`/`literal`/
`no_default_exclude`). Both are `READS_FS` and the matching read-search
instruction guidance is injected to name whichever one is registered. `grep` and
`find_files` prune common noisy directories (`.git`, `node_modules`, `.venv`,
`__pycache__`, and similar VCS/dependency/cache names) from traversal by
default; `no_default_exclude=true` opts out, and explicitly given paths are
always searched. `grep` searches whole in-memory buffers — a bytes fast path for
case-sensitive ASCII patterns without `.`, negated classes, inline-`i` flags, or
class/numeric escapes, otherwise a decoded-text path with full text-regex
semantics — skips
binary files (NUL in the first 8KB) and files over 10MB (surfaced as
`skipped_binary`/`skipped_too_large` counts, with oversized paths listed in
`skipped_too_large_files`, capped at 10), never matches across lines, and
anchors `^`/`$` at line boundaries. Filesystem path parameters accept absolute paths,
workspace-relative paths resolved against the first workspace (both tool modes scope
to the workspace), and supported `austere://` resource URIs. `austere://memory/...` resource URIs map
to the on-disk memory store through the resource resolver (see "Memory");
`austere://plans/<name>.md` maps read-only to the current run's named plan
files (see the plan-mode tools). The
provider schema describes path parameters as "Absolute path, workspace-relative
path, or supported austere:// resource URI" and adds the expected target type
(file, directory, or file/directory) for tool-call guidance. `update_file`
accepts `file_path`, `old_string`, `new_string`, and optional `replace_all` for
exact string replacement. Multiple matches without `replace_all` are an error;
0-match misses return recovery hints. `update_file` writes atomically while
preserving mode; the LLM-visible result is a diff-less summary and the unified
diff travels on `ToolResult.display_diff` (out of the LLM projection, but
persisted so live and resume/replay both render it). Write/update result previews
remain capped at 65,536 characters. A larger execution-time diff travels transiently
on `ToolResult.full_display_diff`; `ToolResultPreparer` saves it to the existing
output store, clears the transient field, and retains only
`display_metadata.diff_output` (persisted reference, preview_truncated, persist_error).
This UI-only reference never uses `output.persisted`, whose metadata reaches the model.
Rollback prunes these diff files; out-of-workspace writes never produce them. Missing
storage or save failures preserve the successful write and its bounded preview.

`read_file` reads images as well as text. A file whose leading bytes match a
supported image magic (PNG/JPEG/GIF/WebP — content-authoritative, the
extension is never consulted) takes the image branch instead of the UTF-8 text
path. With the vision gate open the tool returns a short deterministic text
line plus a bytes-bearing image artifact mirroring the user-attachment shape
(`kind="image"`, `metadata` `source`/`size_bytes`/`local_path` and best-effort
`width`/`height`); the engine stores it in `run.artifacts` and the projection
(`tool_observation_to_llm_message`) re-derives an
`ImageBlock(source="artifact")` from image-mime artifacts on every build, so
send-time materialization, the historical-image byte budget, the capped
per-image token estimate, and artifact persistence are all shared with user
attachments — no new codec or persistence path. The gate is
`FirstPartyToolConfig.vision_capability`, an app→core closure
(`AgentRuntimeV2.tool_vision` wires `_model_vision_enabled`) that reports
whether the RESOLVED model capability `vision` is exactly `True` at call time;
subagent runtimes set `tool_vision=False` (enforced by the explorer surface
validator — a sub-run's image artifacts could never reach the parent's
context). No injected gate, a falsy report, and a raising probe all fail
closed: the tool returns image metadata text (format, dimensions, byte size)
and the run continues — deliberately, because a hard `LLMCapabilityError`
after the model already spent a turn reading the image is the worst outcome.
The two closed states carry different guidance: a wired gate reporting no
vision adds a relay-phrased hint (tell the user they can set
`"capabilities": {"vision": true}` on the model entry in setting.json — an
imperative would read as an instruction to edit an out-of-workspace file),
while an unwired gate (`vision_capability is None` —
subagent runtimes, embedder opt-out) says image content is not available in
this runtime, with no configuration hint, because none would help and an
explorer would relay the false advice upward. Journal and per-observation
encodes omit the artifact bytes via the codec content exemption (shared with
user attachments — run-level snapshots keep them). Journal crash recovery
lands recovered artifacts through the same path as the engine's node boundary
(`store_observation_artifacts`: put into `run.artifacts` + ArtifactRef swap),
rehydrating the omitted bytes from `metadata["local_path"]` once at load,
size-verified — a file that fails the size check (or cannot be read) drops
the fallback instead, so the image degrades to the unavailable marker rather
than shipping pixels that no longer match the observation text (verification
stops at the byte count: a same-size rewrite passes); the rehydration lives
inside `store_observation_artifacts` itself, so every landing path gets it
and it never raises out of `load_run`; and image materialization
never fails a request — any
unmaterializable artifact block (missing artifact, unreadable file, oversized
payload) is dropped and an `[image unavailable: <refs>]` marker is merged
into the message's last text block (the byte-budget strip's merge discipline,
so tool messages keep their single-block wire shape for strict
chat-completions gateways; standalone only when no text block remains),
because a raise there would re-fire on every context rebuild with no
self-heal path. The failure logs one warning per artifact ref, then drops to
debug — a permanently broken image would otherwise log every request.
Cross-config resume onto a non-vision model is handled at the same layer:
LLM nodes acquire the model first and pass its capabilities into resolution,
and when the resolved `vision` is not explicitly `True`, tool-message images
degrade to an `[image omitted (the active model has no vision capability):
<refs>]` marker — a run that read images under a vision model keeps working
after resuming on DeepSeek (`vision` unset, which would otherwise ship the
image and be rejected by the provider) or on an explicit `vision: false`
model (which would otherwise fail the pre-flight capability check on every
request). User-attachment images keep their pre-existing semantics
untouched: explicit `vision=False` still fails `require_vision_capability`
loudly — better feedback for a current-turn paste — and unset still ships
optimistically. The one exception is the compact path
(`degrade_scope="all"`): the summarizer is a background call whose default
flat projection never ships pixels anyway, so `SummarizeNode` degrades
user-message images too instead of letting the pre-flight failure wedge
auto-compact. Images over `MAX_IMAGE_ATTACHMENT_BYTES` (10MiB) are an
error, `offset`/`limit` are ignored on the image branch with a note in the
result text, and `austere://` resource URIs always stay on the text path
(`ResourceCapability` has no binary read). On the wire, Anthropic serializes
tool-result images as native `tool_result` image blocks; OpenAI Chat
Completions rejects image parts in `role="tool"` messages, so the list
serializer bridges them — deterministic text placeholders inside the tool
message, plus one injected user message carrying the images after each
contiguous run of tool messages (labels derive only from
`tool_call_id`/`artifact_id`, so the injected prefix is stable for prompt
caching); OpenAI Responses emits the `function_call_output` content-parts form
(`input_text` + `input_image`) only when images are present, keeping text-only
wire shapes byte-identical to before.

The filesystem implementation is split into focused modules while
`toolset.py` remains the public facade and per-provider state binder:
`state.py` owns mode/workspace/resource configuration, `paths.py` owns path
validation, resource URI resolution, read-only roots, and workspace containment,
`reads.py` owns `read_file`/`list_directory`/`file_info`, `search.py` owns
`find_files`/`grep`/`ripgrep`, `replace.py` prepares exact replacements and diffs,
`mutations.py` owns snapshots, atomic writes, and rollback mutation recording,
`writes.py` owns write/update/preview/preflight tools, and `common.py` holds
shared JSON/glob/path formatting helpers. New filesystem path behavior should
flow through `paths._resolve()` rather than tool-specific absolute-path checks.

Filesystem tools are in-process Python I/O and never pass through the OS
sandbox, so out-of-workspace access is gated at the tool layer instead (both
tool modes, consistently). `paths._resolve(require_in_scope=False)` returns the
real out-of-workspace path rather than raising (the read-only tool-output-store
guard is unchanged — it still refuses writes). The pure predicate
`is_path_in_scope(path, state)` mirrors `_resolve`'s resolution (relative paths
join the first workspace, then realpath, then inside-check; `..` escapes are
classified correctly; resource URIs are in-scope) and fails closed on any
exception, so it is safe to call from a risk resolver. Read tools
(`read_file`/`list_directory`/`file_info`/`find_files`/search) resolve
out-of-scope targets and return their contents (READS_FS, auto-approved in
auto_edits). Read tools bind `resolve_out_of_scope_risk`, which
escalates an out-of-workspace `file_path`/`path` to `DANGEROUS` so it needs
manual approval — except `auto` mode, which still auto-approves DANGEROUS by
design. `write_file`/`update_file` bind `resolve_write_risk` instead: it
delegates the out-of-scope check, then additionally escalates git-metadata
targets to `DANGEROUS` in both tool modes via `is_git_metadata_path` — three
checks, any hit escalates, errors degrade to escalation:

- a `.git` segment in the **unresolved** (normpath'd) spelling — a path written
  as `.git/hooks/...` is metadata by intent even when `.git` is a symlink
  whose resolution has no `.git` segment;
- a `.git` segment in the **realpath** — an innocently-spelled symlink INTO
  `.git` is classified by where it lands;
- **containment** in a path from `discover_git_metadata_paths` over the
  workspace roots (the same discovery the OS sandbox denies) — catches
  metadata at non-`.git`-named resolved locations: a symlinked `.git`'s target
  dir written directly, or a `--separate-git-dir` gitdir.

Name matching alone cannot see the third class; resolution alone cannot see
the first (that single-view gap was a real bypass: with `.git -> metadata`, a
realpath-only check classified `.git/hooks/pre-commit` as an ordinary
workspace write). `.gitignore`/`.gitattributes`/`.github` never match. This
closes the in-process bypass around the shell sandbox's read-only git
metadata — without it, a `write_file` into `.git/hooks/pre-commit` would
auto-approve under auto_edits. Reads of `.git` content stay un-escalated (routine
inspection). Residual: a nested repo deep in the tree using
`--separate-git-dir` keeps its external gitdir invisible to resolve-only
discovery (same class as the Linux nested-repo residual). Out-of-scope writes are deliberately **not** content-tracked: they
record no rollback mutation (the target's prior bytes are never persisted into
the run store just because a write was approved) and return a diff-less
`UNTRACKED` summary, which `/rollback` reports as a non-auto-reversible unknown
side effect. Their pre-approval preview/preflight never leaks file-derived
content to the model: `preflight_write`/`preflight_update` validate pure
arguments only (no file read, so no equality oracle / mismatch snippet / match
count reaches the LLM via a `status=="invalid"` tool result), while the human
still sees the full line-numbered diff in the approval-only `ToolPreview`
channel.

Dynamic risk resolvers may return `RiskResolution(risk, reason, target)` as
well as the existing `RiskLevel | None`. `ToolExecutor._enrich_invocation`
normalizes the risk for policy and attaches the structured result to transient
`ToolInvocation.risk_resolution`. Filesystem scope/metadata inspections share
the classification and effective target while preserving the boolean
`is_path_in_scope` / `is_git_metadata_path` interfaces and conservative error
behavior. Reasons distinguish `outside_workspace` from `git_metadata`; an
unclassifiable target still escalates but has no asserted reason. This context
is approval-only: it never enters tool-result text, provider metadata, audit
payloads, journal records, or checkpoints. The TUI shows it only in the review
panel, not in the resulting transcript record; out-of-workspace scope takes
precedence over Git metadata, matching the risk checks' existing order.

Mutating tools may expose a read-only `preview(name, args)` hook returning a
`ToolPreview`. `ToolExecutor` attaches it before the approval prompt on a
best-effort basis. The filesystem provider implements previews for
`update_file`/`write_file` by reusing the tool's own validation and diff path,
so preview cannot disagree with execution.

User MCP config JSON supports `stdio`, `streamable-http` and the legacy `sse`
transport (both HTTP transports require `url`), bearer auth, env
placeholders, server default risk, and per-tool risk overrides. External MCP
tool names share the first-party namespace and duplicate names fail startup.
TUI also has a `run_bash` renderer for compatibility with older/local tool
names.

Bash sandbox mode wraps commands in an OS sandbox backend (Seatbelt via
`sandbox-exec` on macOS, bubblewrap on Linux): the whole filesystem stays
readable, writes are confined to the workspace roots plus the per-call runtime
dir, `/tmp`, and `/var/tmp` (shared scratch space many programs hardcode instead
of honoring TMPDIR); on macOS the per-user Darwin temp/cache dirs (`/var/folders/.../{T,C}`)
are also writable because the Xcode toolchain (xcrun, and the git/cc shims that
call it) hardcodes them via confstr, bypassing TMPDIR/XDG. Users can widen the
write boundary with extra writable roots — setting.json `sandbox.writable` or
`--sandbox-writable` (comma-separated; the CLI value overrides the file list as
a whole, an explicit empty value clears it; host mode ignores them with a
warning). Entries are validated fail-closed at startup
(`shell/writable_paths.py`, invoked from `_apply_config`): they must be existing
directories, are expanduser+realpath normalized and deduplicated, and all
comparisons are filesystem-identity aware (`(st_dev, st_ino)`, not string
prefixes) so a case-insensitive alias (`~/.SSH` on macOS) or a symlink cannot
slip a denied target past. A hard deny-list refuses `/`, the home directory and
any of its ancestors, and `/etc` / the credential dirs `~/.ssh`, `~/.aws`,
`~/.gnupg` in EITHER ancestor/descendant direction — so opening macOS
`/private` (which contains `/private/etc`) is refused, not just `/etc` and its
descendants. A TOCTOU guard additionally refuses any root whose PARENT is
itself sandbox-writable (a workspace root, or a scratch area from
`_sandbox_scratch_areas`: `/tmp`, `/var/tmp`, the Darwin temp/cache dirs): a
writable parent would let a sandboxed command `rm root && ln -s / root`, and the
next command's per-call realpath would follow the link and widen the sandbox to
`/` with no `sandbox=false`. A root whose parent is read-only (the meaningful
case — `~/.gradle`, `/opt/cache`) cannot be replaced in place and passes.
Accepted roots are treated
like workspace roots: git-metadata discovery, the Seatbelt structural `.git`
regex, the symlinked-`.git` fail-closed guard, and the rm root-deletion guard
all cover them. They widen only the shell sandbox — the filesystem tools'
workspace scope (and its out-of-scope DANGEROUS escalation) is unchanged.
Network is NOT
isolated in this layer — the sandbox shares the host
network namespace so a coding agent can reach host 127.0.0.1 services (dev
servers, DBs, proxies); external hosts are reachable too. Controlled network (a
domain allowlist) is a separate, later piece; see
`doc/notes/implemented/2026-07-07-sandbox_default_mode_plan.md`. Backend selection is fail-closed for an
explicit request — an explicit `--tool-mode sandbox` with no available backend
makes the bash tool configuration fail instead of silently degrading (the error
points the user at `--tool-mode host`). The CLI's implicit default (no
`--tool-mode` flag) is `host` on Windows. Linux and macOS prefer sandbox and
degrade to host with an info line when no backend is available; the
SDK/headless default stays `host`. Resume pins only an explicit mode: an
explicit sandbox run resumed on a host without a backend fails the same way by
design, while an implicit-default run stays unpinned and re-resolves per resume
host.

Git metadata is read-only inside the writable workspace roots: a sandboxed
write into `.git/hooks` or `.git/config` would plant code the HOST executes on
the user's next git invocation, and a writable `.git` also lets in-sandbox
commands destroy the very history the "git + checkpoint" backstop relies on.
`_sandbox_spec` discovers the metadata per call (`implementations/git/metadata.py`,
resolve-only, pure Python, never raises — shared with the filesystem risk
resolver as the single source of truth for where git keeps its metadata): each
workspace root's `.git` dir, or — for a linked worktree/submodule — the `.git`
pointer file itself (protected before parsing, so re-pointing stays denied),
its `gitdir:` target, and that gitdir's `commondir`. Both backends deny writes to the discovered paths
(`SandboxSpec.readonly_subpaths`: Seatbelt `(subpath)` denies after the
workspace allow — SBPL is last-match-wins — and bwrap `--ro-bind`s after all
writable binds). Seatbelt additionally emits a structural any-depth
`.git`-segment regex deny per workspace root (`SandboxSpec.git_protected_roots`;
never the runtime dir, whose redirected `XDG_CACHE_HOME` legitimately holds git
clones from build tools), so macOS also covers nested vendored repos, TOCTOU,
and newly created repos — `git init`/`git clone` into the workspace fails
in-sandbox there. bwrap cannot express patterns, so those cases are documented
Linux residuals. Git reads keep working: status/log/diff are untouched, and the
sandbox env sets `GIT_OPTIONAL_LOCKS=0` so read commands skip the opportunistic
`.git/index.lock` refresh instead of warning on every call. Git state changes
(staging, commit, checkout, rebase, tag, stash, fetch) fail with permission
errors and go through the `sandbox=false` escape or host mode — both
human-approved paths. `git push` mutates the remote, which the filesystem layer
cannot gate (network is not isolated); the safety reviewer's VCS-never-safe
rule remains the control there.

A workspace root whose `.git` is a **symlink** is a special layout: bind
mounts follow the link, so bwrap can protect the link's target but not the
link inode — a sandboxed command could delete the link and recreate `.git` as
a fresh writable dir, defeating the protection for that repo. Backends declare
`protects_git_symlink`: Seatbelt opts in (verified on-host — the structural
regex denies unlinking and recreating the link itself, and the discovered-
target subpath deny blocks content writes through and around it); bwrap
cannot, and the POSIX facade **fails closed** — `bash()` refuses sandboxed
execution on that layout with an actionable error (re-run with
`sandbox=false`, use `--tool-mode host`, or normalize the layout), the same
philosophy as the no-backend refusal. Unknown backends default to unprotected
(fail-closed). Known non-goals: hardlink aliasing of `.git`
files and bare `*.git` directory names are outside this boundary's threat
model (it hardens against accidental/low-effort mutation, not an adversarial
in-sandbox agent).

In sandbox tool mode, `bash` exposes a per-call escape: when the requested operation genuinely needs
host access and has no sandbox-compatible alternative, `sandbox=false` requests
to run that one command outside the sandbox (for example, to write outside the
workspace, modify Git metadata, install global tools, or touch user/system
state). A sandboxed command failing with permission/read-only errors on paths
outside the workspace IS a sandbox write denial — that qualifies as genuinely
requiring host access; the schema tells the model to ignore permission-repair
suggestions in the failing tool's own output (sudo/chown/chmod). It must not be
used merely for convenience or to bypass a failure not caused by the sandbox.
It resolves to `DANGEROUS` (manual approval, danger-styled; `auto` mode
still auto-approves) and can never be
LLM-safe-auto — `_should_safety_review` skips the reviewer for `sandbox=false`,
so an escape can never be waved through as `safe`. Host mode omits `sandbox` from
the model-facing schema because it already runs unconfined; setting it to `true`
cannot turn a host-mode call into a sandboxed call. The `sandbox` argument remains
a real tool parameter (not resolver-only), so legacy or resumed calls still reach
the toolset rather than being stripped before invocation.

When a sandboxed foreground bash command exits non-zero and its raw
(pre-truncation) output matches a write-denial signature (permission denied /
operation not permitted / read-only file system / EACCES / EPERM / EROFS, plus
the errno-free phrasings writability-probing tools use — "not writable" /
"write permission(s)" anchored to a same-line filesystem noun (path /
directory / folder / dir / location), so the same words describing streams or
remote bucket/repository ACLs don't match; bare write-failure phrasings like
"cannot write" are deliberately excluded as too common in unrelated
application errors — case-insensitive;
`shell/runner.py::detect_sandbox_denial`), the result comes
back as a `ToolResult` with `data["sandbox_denial_suspected"] = true` and a
`[sandbox hint]` appended after the truncation cap. The marker is persisted
with the observation and journal (audit-visible) but never projected into LLM
messages — the model sees only the hint, which sits directly next to the error
where it can outweigh the failing tool's own misdiagnosis (npm's `sudo chown`
advice, etc.). When the output exceeds the 50k context cap, `ToolResultPreparer`
re-appends the hint after the truncation notice (so it survives head-truncation
as visible text) and keeps the marker on the JOURNAL projection even though the
rest of `data` is dropped, so the persisted audit record stays truthful; the
context projection drops `data` as usual (the LLM projection never reads it).
Detection runs only for runs actually wrapped by the sandbox (never host mode,
`sandbox=false` escapes, background tasks, or timeouts).

The hint is the whole escalation mechanism: the MODEL, having read the
failure and the hint side by side, re-issues the command itself with
`sandbox=false` as an ordinary new tool call — new tool_call_id, new
invocation, the unchanged DANGEROUS approval panel (which carries the
agent's own `explanation` for why host access is needed). The harness never
rewrites tool arguments or initiates an escape on the agent's behalf, so
the observation an agent receives always corresponds to the arguments it
gave. Under `auto` the model's escape auto-approves — the documented
full-auto semantics. Recovery needs no special handling: one tool_call is
one invocation is one observation. CANCELED journal records (a user stop
mid-batch) replay on load as a batch stop — remaining same-batch pending
calls are skipped with cancel observations, mirroring the live path's
`_cancel_remaining` — and never mark the run done.

The bash/shell command blocklist keeps only the hard red line: irreversible
disk/boot destruction, privilege escalation, fork bombs, mount/chroot, and
similar host-level hazards are always refused. The blocklist is not a security
boundary: host mode has no OS isolation, so safety relies on per-command
approval. Execution tools do not enforce a workspace path guard; they still run
from the configured workspace cwd and keep the deletion-target guard against
workspace-root or wildcard removals.

Host mode inherits the full user environment into bash/shell subprocesses (only
`TMPDIR`-class variables are redirected to the run directory). Env filtering is
not a security boundary — an approved command can read `.env` anyway, and
stripping `DATABASE_URL`/`*_TOKEN`-style dev config silently breaks real
workflows; the cost is that commands like `env` can carry secrets into LLM
context, which per-command approval remains the control for. Sandbox mode keeps
the sensitive-value filter and a **read-real, write-sandbox** HOME policy: `HOME`
stays at the real home so tools read the user's real config/identity
(`~/.gitconfig`, `~/.config`, `~/.cargo`, `~/.rustup`, `~/.npmrc`) — the sandbox
already allows reads everywhere, it just used to point `HOME` at an empty
throwaway dir, which broke `git` identity, `rustup` default-toolchain lookup,
etc. The OS sandbox still denies writes under the real home, so a tool that must
write there (`cargo` fetching crates, `rustup` installing a toolchain, a
first-run tool writing `~/.config`) fails and needs `sandbox=false`/host — a
deliberate trade-off. Only the write-hot caches (`XDG_CACHE_HOME`, plus the
non-XDG npm/yarn caches via `npm_config_cache`/`YARN_CACHE_FOLDER` — pure
regenerable data, config stays in `~/.npmrc`) and
`TMPDIR`-class variables are redirected into the writable runtime dir;
`XDG_CONFIG_HOME`/`XDG_DATA_HOME` keep their real-home values so config reads hit
the real files. This opens no new read exposure (`cat ~/.ssh/id_rsa` was already
readable) and changes no write boundary. `--minimal-env` restricts either mode
to a whitelist extended by `--env-allow`.

Approval mode is a `PolicySet` field with three tiers cycled by Shift+Tab
in ordinary input, never inside a modal: `manual` → `auto_edits` → `auto`.
Modals hide the entire status row and do not advertise or bind this shortcut;
plan review retains its explicit **approve + auto edits** choice, which sets
`auto_edits` and approves the plan. `auto_edits` auto-approves
`READS_FS`/`WRITES_FS`; `manual` auto-approves nothing. `auto_edits` is the
only tier that runs an LLM safety review (`CommandSafetyReviewer`), over
execution-tool invocations that carry a `command` argument and reach
`REQUIRE_APPROVAL` without a policy auto-approval (bash prefix `ALLOW` rules
win earlier and skip the review). `manual` never calls the reviewer: every
command that reaches `REQUIRE_APPROVAL` goes to the human unchanged, so an
LLM verdict can never stand in for that approval. The one bypass is the same
bash prefix `ALLOW` rule — a prefix the user explicitly saved via the
approval panel's *remember* choice, installed by
`BashApprovalPrefixStore.install_into_policy` ahead of every non-DENY rule
and therefore effective in **all** modes — so the mode's promise is precisely
"every command not explicitly remembered by the user needs human approval".
`auto` never reviews because every such invocation is already auto-approved.

The reviewer runs one of two profiles (`SafetyReviewProfile`, selected by
`ToolExecutor._safety_review_profile`) according to the command's actual
confinement: a first-party `bash`/`shell` command that is actually confined by
the sandbox is reviewed with a **narrowed** sandbox profile; everything else
uses the host profile.
Confinement is decided by `ToolExecutor.execution_sandboxed`, derived from the
real toolset state (configured sandbox mode *and* an available backend — never
the MCP-tinted effective mode) and never applied to a non-first-party tool or
an escaped (`sandbox=false`) command. Because the OS sandbox physically
confines writes to the workspace, runtime dir, and `/tmp`, the narrowed
profile treats local edits, project tests/builds, and reinstalling the
project's own locked deps (`npm ci`, `pip install -r`, `pip install -e .`,
poetry/cargo/go build) as `safe`, while installing a *new* package, VCS state
changes (`git add`/`commit`/`push`, including compound `... && git commit`
forms), out-of-workspace or shared-`/tmp` deletes, in-bounds mass destruction,
and off-machine exfiltration stay `uncertain`/`dangerous`. The host profile is
stricter (ordinary `push`/install are `uncertain`, only genuine exfiltration is
`dangerous`). Both profiles additionally state that the command's
output is returned to the agent and sent to the LLM provider, so reading
credential/secret material anywhere (`~/.ssh`, `~/.aws`, `~/.gnupg`, private
keys, keychains, shell history, `.env`, `credentials`/`.netrc`/`.pypirc`),
dumping environment variables (`env`/`printenv`, echoing secret-named
variables), and reads outside the project workspace are instructed to be
`uncertain` at minimum. Parent traversal (`../...`) and changing the working
directory away from the workspace before reading are explicitly included.
This is a reviewer rule, not a mechanical path-containment guarantee. To judge
scope, the reviewer renders the workspace roots into its system prompt
(trusted harness config, wired from `AgentRuntimeV2._workspace_roots`; never
mixed into the untrusted command turn — with no roots configured the fallback
treats every absolute path and `~` as out-of-workspace). The profiles change
only the `safe` threshold; the
verdict-to-action mapping below is identical. This reuses the existing
`safe_by_review` auto-approval path, so `should_auto_approve` is untouched.

The reviewer treats the command text as untrusted adversarial input (the agent
authored it; `explanation`/`prefix` can lie) and returns a strict-JSON verdict
with the analysis fields first and the `verdict` last (so the model reasons
before concluding): `reason` (one sentence), optional `categories` (fixed
vocabulary in `SAFETY_CATEGORIES`, e.g. `data_exfiltration`,
`remote_code_execution`, `obfuscated_payload`) and `evidence` (the triggering
command fragment), then `verdict`. Categories/evidence are explanatory
metadata only: they never change the verdict-to-action mapping, and malformed
values degrade to empty — only an invalid `verdict` makes the review
unavailable. Commands over the review length cap are sent truncated, and a
truncated review can never yield `safe`: the reviewer mechanically demotes it
to `uncertain` (`truncated` is surfaced on the panel and in the audit
payload), so the "truncated is never safe" prompt rule is a defense in depth,
not the enforcement. Beyond that truncation demotion there is DELIBERATELY
no mechanical command analysis: earlier iterations layered regex/lexer scope
gates over the verdict and each was bypassable another way (backslash
escapes, quote concatenation, case aliasing, shell-dialect differences)
while steadily growing the module — they were removed as not worth their
complexity. The control is the conservative prompt: both profiles answer
`uncertain` whenever they cannot positively confirm what a command does —
plus the fact that every non-safe verdict falls back to human approval. A safe auto-approval therefore trusts the reviewer model's
judgment: the feature is a friction reducer, not a security boundary.
Per-command human approval remains the boundary (the same stance the
execution blocklist takes), and an OS-level read-confined sandbox for
safe-auto commands is the long-term complete fix. The human-facing `reason` is written in the conversation
language, inferred by local Unicode-script detection on the agent's
`explanation` argument — only the fixed language label enters the prompt,
never the untrusted explanation text itself. `safe` auto-approves one-shot — journaled via
`record_approval_decided` with reason `llm_safety_review:safe`, surfaced as a
`SAFETY_REVIEWED` audit/run event (payload includes categories/evidence), and
never written to the bash prefix remember store; `uncertain` and `dangerous`
fall through to manual approval with the verdict attached to the invocation
transiently (like `ToolPreview`, never persisted) — the TUI renders the
verdict, categories, and evidence in the approval panel and defaults the
selection to cancel for `dangerous`. Reviewer failure, timeout (default 12s), or unparseable output
degrades to plain manual approval annotated "safety review unavailable"; it
never auto-approves on failure. The reviewer model is configured via the
setting.json `safety_review` section and falls back to the main session model
config (a separate lazily-built client, never the in-flight session LLM).
Reviewer config resolution (including API-key lookup) is deferred into the
same lazy factory: a configured-but-missing reviewer key never blocks startup
or sessions that never trigger a review — it surfaces as "safety review
unavailable" (with the original error) only when a command review actually
runs. Only setting.json shape errors (bad section type, unknown alias, invalid
timeout) fail fast at load time.
Headless: `approval="auto_edits"` lets `safe` commands run unattended;
`uncertain`/`dangerous` hit the deny port and are denied without blocking.
Under the SDK default `approval="manual"` no review runs at all, so every
command hits the deny port except one matching a remembered bash prefix
(`AgentRuntimeV2` installs the workspace's prefix store with or without a
TUI) — a headless run that must execute arbitrary commands has to opt into
`auto_edits` (or `auto`).

Bash/shell subprocesses run with `stdin` closed, stdout/stderr captured via
runtime temp files, and bounded timeout cleanup. Every incremental read of
those files — the foreground poll loop and the background reader alike — goes
through `runner.decode_stream_chunk` on raw bytes at a plain byte offset: a
multi-byte character split across two writes has its tail held back until the
write that completes it. Text-mode reads cannot do this (`read()` decodes with
`final=True`, so the split character becomes U+FFFD and the position moves past
it, orphaning the rest), and polling readers hit that boundary by design.
A trailing `\r` is held back the same way (translating it early would turn a
CRLF split across two reads into two newlines), and the decoded text keeps the
universal-newline translation the old text-mode reads provided: `\r\n` and lone
`\r` become `\n`. That is deliberate, not incidental — the TUI's live output
window normalizes too, so live and committed views must agree, and a bare `\r`
in a committed block overwrites the line in the terminal. `flush_partial=True`
is used once the writer is gone, when an ambiguous tail will never be resolved. Timeout handling must not block
forever while waiting for process shutdown; shell-wrapper timeouts clean the
process group/process tree and return partial captured output. Synchronous tools
run off the event loop via `asyncio.to_thread` in `LocalToolProvider.invoke`, so
a blocking command never freezes the loop. No per-process rlimits are set in
either mode — memory/fd/CPU limits inherit the user environment's ulimits.
Address-space caps like `RLIMIT_AS` break modern runtimes (V8's wasm trap
handler reserves ~10 GiB of virtual address space per instance, which broke
Node 24 `fetch`/pnpm/Vitest under the old 4 GiB cap) while measuring the wrong
thing for containment (per-process virtual address space, not physical use).
Process resource isolation, like network isolation, is a separate later piece;
foreground commands stay bounded by the wall-clock timeout and process-group
kill, background tasks are managed via `bash_kill`.

Execution tools support `run_in_background`: the command starts and returns a
task id (and OS pid) immediately instead of blocking. `bash_output`/`shell_output` read
incremental output and report status; `bash_kill`/`shell_kill` stop a task.
`bash_output`/`shell_output` are `READS_FS`; `bash_kill`/`shell_kill` are
`MANAGES_PROCESS` — zero-approval in default policy, but not read-only: the
risk level is counted by the rollback
unknown-side-effect audit. Ownership is enforced in the implementation:
background tasks record the creating run's id from the tool execution
context, and output/kill refuse tasks owned by another run (tasks created
without a context, e.g. direct embedding, stay unrestricted). Both
companions remain available during planning under the ordinary policy.

Background task exits are push-notified: the tool guidance tells the model
NOT to poll `bash_output` for completion. The drain source lives in
`shell/background.py` — `pending_exit_notifications(run_id)` is a pure peek
over the per-facade registries (owner-filtered), `mark_exit_notified` flips a
per-task `exit_notified` flag, `bash_output` reading an exited status flips
it too (the model already saw the exit), and `bash_kill` suppresses the
announcement on both branches — a confirmed kill pops the task, an
unconfirmed still-terminating kill marks it notified — so an asked-for exit
is never announced. The shared payload builder is
`build_background_completion_reminder()` in
`austere/app/runtime/reminders.py`. The begin-turn and tool-batch paths drain
through `background_completion_reminders()`, while the idle wake path
calls the same builder directly around its checkpoint-controlled peek/mark
sequence (`begin_wake_turn()`: a turn opened by the completion reminder with
no user message; `None` when nothing is pending). All three paths deliver bash
exits during planning, including wake turns for experiments started there.
A daemon waiter thread per task (`watch_task_exit`) fires a process-global
exit listener that rings the session's wake doorbell; the interactive REPL
races the idle prompt against the doorbell when the UI declares
`supports_background_wake` (queued type-ahead outranks a wake). The
`--no-auto-wake` CLI flag disables only the wake (bash exits and subagent
completions alike); the reminder channels keep delivering at the next
injection point, which is also the headless/non-tty behavior. The doorbell is best-effort in-process signaling — notification
correctness always rests on the peek/mark drain.

`bash_output`/`shell_output` also take a `wait` (seconds, default 0, capped at
`background.MAX_WAIT_SECONDS` = 120): the call blocks until the task exits or
the budget elapses, then returns status plus output in one observation —
serving headless runs (no idle wake loop) and the "model explicitly wants to
wait here" case without a poll loop. Existence and ownership are settled
*before* the wait, so an unknown or foreign task fails fast instead of holding
the turn. A wait that expires with the task still running decorates only the
running status (`running (wait timed out after Ns)`) so it stays
distinguishable from a plain snapshot; a wait that observes the exit flips
`exit_notified` through the same `read_task_output` path, so waiting is not a
second notification path. During the wait, new log content is streamed live
through `emit_tool_output_delta` — the same channel foreground bash uses, so
the TUI tails the task while the call blocks — but that window is a live
surface only: the committed block stays the companion's own
(`BashOutput · <task_id>` + status line), selected by the renderer flag
`streamed_output_is_live_only`. The cap is load-bearing rather than cosmetic:
the tool body runs in `asyncio.to_thread`, which cannot be cancelled, so a
user stop during the wait lands only when the wait returns.

The reported status and the completeness of the read come from one and the
same `poll()`: an exit observed before the read makes it flush, an exit
observed right after it triggers a second read past that observation (a dead
process writes no more), and `_status_text` takes the observed code rather than
polling again. Reporting an exit while the last output sat unread would strand
it — the suppressed completion notice leaves the model no reason to read again.

A cancelled caller therefore has to reach the still-running body, or the wait
would consume state for a result nobody receives (the tool node turns the
cancellation into an `INTERRUPTED_AFTER_START` observation and drops the real
return value). Two mechanisms cover it, because a stop can land on either side of the body's
return. `ToolExecutionContext.cancel_event` (set by `ToolProviderInvoker` in
the same `CancelledError` branch that stops the delta stream, read through
`tool_execution_canceled()`) ends a wait already in flight at its next poll
tick. `ToolExecutionContext.commit_sink` / `defer_tool_commit()` covers the
rest: a body hands its durable state changes to the invoker instead of
applying them, and the invoker applies them only after `await asyncio.sleep(0)`
— the last cancellation point of the chain, since `ToolExecutor` and `ToolNode`
are synchronous from there to appending the observation. So "committed"
implies "the model received the result", and a cancel anywhere before that
(during the wait, at the resumed `provider.invoke`, or at the `sleep(0)`)
applies nothing. `defer_tool_commit` returns False when no invoker is present
(direct embedding, tests), leaving those callers to commit inline as before.

The background read is the first user: it never mutates the task while
reading — the consumed `read_offset` and the `exit_notified` flip are one
deferred commit. Without it, a stop landing in that window would silently eat
both the consumed output and the task's only exit notice. Note the residual
that no tool-level mechanism can cover: once the observation is appended, a
stop can still drop the whole step upstream — that is the general
`INTERRUPTED_AFTER_START` case ("may have executed, no result persisted"),
identical for a `write_file` that already wrote its bytes.

Tasks live in a module-level registry with a stable log dir cleaned at process
exit or on confirmed kill. Background processes force `PYTHONUNBUFFERED=1`.

Long-output persistence is capability-driven rather than name-driven. Providers
set `ToolDefinition.output_handling.persistence` (an `OutputPersistenceKind`,
default `INLINE`): foreground shell output and all five read-only git tools
use `FOREGROUND`, background output readers
use `BACKGROUND`, and `web_fetch` uses `WEB_FETCH`; `web_search` must not set a
kind. `ToolExecutor` copies the field onto the `ToolInvocation`, and
`ToolResultPreparer` reads it to store full output in `ToolOutputStore`, return
a readable truncated context result, and strip legacy web-fetch full-content
metadata before journal/audit persistence. New web query answers are persisted
regardless of size; their webpage cache is owned separately by `WebPageStore`.

Windows test runs may skip symlink-specific filesystem coverage when Developer
Mode/elevated privileges are unavailable. Keep platform behavior tests explicit:
skip only tests that require real platform capabilities, and use mocks for
cross-platform logic.

### Git Read-Only Tools

Five first-party read-only git tools are registered as `READS_FS` (zero-approval
in default policy) and usable in plan mode. All accept an optional `repo_path` to
a directory inside a git repository; absolute paths may point to read-only
repositories outside the workspace, but an out-of-workspace `repo_path`
escalates to `DANGEROUS` via `GitToolset.resolve_out_of_scope_risk` (shared
containment primitives in `implementations/shared/path_scope.py`, judged on the
argument target so a workspace nested inside a larger repository can still walk
up to its own root). That means manual approval in `manual`/`auto_edits`, an
outright deny in read-only subagent runs (where the denial
flows back as an observation and the sub-run continues), and auto-approval
only under `auto` — the same semantics as out-of-scope filesystem reads.
With `confine_to_workspace` (set by subagent runtimes via
`git_confine_to_workspace`) the DISCOVERED git root is checked as well: a
default call from a workspace nested inside a larger repository escalates
instead of walking up, so the sub-run's read boundary stays the workspace
rather than "the repository containing it"; interactive runtimes keep the
walk-up (it is the normal monorepo-subdirectory workflow). The resolver also
returns approval-only `RiskResolution` context, as for filesystem tools: a
known scope escalation carries `outside_workspace` and the effective argument
or discovered-root target, while classification failures retain `DANGEROUS`
without inventing a reason. Explicit `repo_path` is included in TUI approval
and call titles; the scope explanation is not committed to the transcript.

| Tool | Description |
| --- | --- |
| `git_status` | Structured working-tree status (JSON) |
| `git_log` | Commit history with author, message, date-range, path, and branch filters; commit message bodies omitted unless `include_body=true` |
| `git_diff` | Unified diff with unstaged, staged, and inter-ref modes; `stat=true` returns the file-level summary instead of the patch |
| `git_show` | Single-commit metadata, stat summary, and full patch; `stat=true` omits the patch |
| `git_refs` | Branches and tags with current/tracking info |

The `GitToolset` is workspace-bound: `build_git_provider(workspace=...)` resolves
the default git root from the runtime workspace. The tools are composed into
`CompositeToolProvider` via `build_first_party_provider()`. Each tool has its
own TUI renderer (`GitStatusRenderer` … `GitRefsRenderer` in
`tui/tools/renderers/git.py`), all `quiet_result_on_ok`: the call head carries the
distinguishing argument (`git_log` a ref or `from..to` range plus a non-default
`n=` and `include_body` when set, `git_diff` `--staged` or the range plus
`--stat` when set, `git_show` the
ref plus `--stat` when set, `git_refs` a
non-default `ref_type`) and only errors render a result block, so a read-only
git batch stays a compact tree.

Large outputs are bounded in two layers, and the in-tool degradation threshold
(`_DEGRADE_OUTPUT_CHARS`, 20k chars) is deliberately decoupled from — and well
below — the 50k `FOREGROUND` persistence cap. `git_diff` and `git_show` degrade
in-tool when raw output exceeds the threshold: a multi-file diff is replaced by
a `--numstat` file-level summary (full paths, insertion/deletion counts) plus a
hint to re-query with the `path` parameter; a single-file diff (or a failed
summary command) is returned raw. `git_diff`'s `stat=true` mode returns that
same summary form directly without generating the patch; `git_show`'s
`stat=true` returns git's native `--stat` block (commit header plus per-file
histogram) instead. Both are exempt from degradation (already summary-shaped). `git_log` never emits truncated JSON at
the tool layer: with `include_body=true` an over-threshold result is
re-serialized without commit bodies behind a plain-text notice pointing at
`max_count` (runtime notices stay surface-neutral — recommending sibling tools
is the instruction layer's job, since `tool_selection` may subset the family);
the default bodyless output is returned whole even when
over the threshold (nothing left to drop). As the backstop, all five tools are
registered with `FOREGROUND` output handling, so anything still over the
context limit is truncated by `ToolResultPreparer` with the full text persisted
to a run output file and a `read_file` continue-read hint — the documented
residuals being an over-limit diff returned raw (single file, or the summary
command failed) and a pathological bodyless `git_log` past 50k.

Revision arguments are constrained before invoking git. `git_log.ref`,
`git_diff.from_ref`, `git_diff.to_ref`, and `git_show.ref` reject option-like
values that begin with `-`, and the implementation inserts `--end-of-options`
before validated revision operands. This preserves the `READS_FS` contract by
preventing ref fields such as `--output=...` or `--help` from being interpreted
as git options.

## Skills

Research graphs belong to the portable `research-graph` skill and workspace
files, not RunState. Its Python 3.12+ standard-library scripts provide precise
record operations, focused queries, and offline reports; there are no dedicated
research tools or /research commands. Script writes follow shell policy and do
not participate in conversation rollback. The portable schema-v2 scripts preserve immutable record versions,
propagate invalidation and optionally enumerate finite equation/background classes;
computed certainty is conditional on their explicit inputs. See `doc/research_graph.md`.

Skills are on-demand instruction manuals for specific kinds of tasks. Each skill
is a directory containing a `SKILL.md` file (YAML-style frontmatter declaring
`name` and `description`; the body is the full instruction text) and optional
bundled files. Skills use progressive disclosure: only the lightweight
name + description enter the prompt manifest, and the full `SKILL.md` body is
loaded on demand by the LLM via the `skill` tool or by the user via the `/skill`
command.

### Discovery and registry

`SkillRegistry` (`austere.core.skills.registry`) discovers skills under three
roots with precedence built-in < global < project (a same-named skill in a higher
tier overrides a lower one):

- **built-in**: ships with the package under `austere/core/skills/builtin/`.
- **global**: `~/.austere/skills/<name>/`.
- **project**: `<workspace>/.austere/skills/<name>/`.

Layout is `<root>/<name>/SKILL.md`. The directory name is the authoritative
skill name; a mismatching `name` in frontmatter is ignored. Skills without a
description are skipped (never raised), since a skill with no description has no
discovery basis.

The discovery layer (name/description) is cached within a session. `reload()`
clears the cache and re-scans. Skill bodies (`SKILL.md` body) are read live by
`load_skill_body()`, so editing a body takes effect immediately, while
adding/removing skills or editing frontmatter needs a reload.

### The `skill` tool

The `skill` tool (`austere.core.skills.tool`, `RiskLevel.SAFE`) is a first-party
always-on tool. It takes a skill `name` and returns the `SKILL.md` body plus a
listing of bundled files (`austere://skills/<name>/<relative-path>` for read_file).
Scripts also expose real execution paths and the current Python interpreter;
execution uses the existing shell tool, with its normal policy. Reading a script
does not execute it. The URI namespace resolves the same live registry as skill
loading, never mixing fallback resources from a shadowed skill. File reads,
metadata and listings of a named skill directory are supported; writes, traversal
and escaping symlinks are rejected. Root-level skill discovery remains /skill.
If a cached `SKILL.md` was deleted, moved, or replaced with non-UTF-8 bytes, the
tool returns an error with `Try /skill reload.` instead of letting provider-level
exception wrapping hide the recovery path. This matches the manual `/skill`
command behavior.

### The `/skill` REPL command

`/skill [list | reload | <name> [task]]`:

- `/skill` or `/skill list` — list available skills with source and description.
- `/skill reload` — re-scan skill directories and rebuild the instruction bundle;
  newly added or edited skills become visible to `/skill`, the `skill` tool, and
  the prompt's Available Skills list on the next turn.
- `/skill <name> [task]` — load the skill body and, if a task is given, send it
  as a normal user message with the loaded skill content prepended.

### Built-in skills

The package ships `research-graph` (evidence-backed event/causal/inference chains),
`code-review` (review code changes and produce a
severity-ordered, report-only findings report), `skill-creator` (author a new
Austere skill), `skill-installer` (install an external skill from a local
path, git repository, or remote URL), and `chrome-screenshot` (local viewport
screenshots using installed Chrome) as built-in skills via package-data, with
a wheel-content guard against regressions.

`chrome-screenshot/scripts/screenshot.py` is a standalone Python helper, not a
new runtime tool or MCP server. The optional `browser` extra supplies Playwright
(`uv sync --extra browser` in a source checkout); ordinary installations do not
install it. Installed distributions should add `austere[browser]` using their
existing package manager/environment without upgrading Austere implicitly. The
helper never installs browsers: it launches the installed `channel="chrome"`
with `chromium_sandbox=True`, a temporary profile and an isolated context, never
the user's daily profile. macOS Seatbelt launches require the existing
human-approved `sandbox=false` path; neither approvals nor the shell sandbox
profile is changed by this skill.

Inputs are local files/file URLs or loopback HTTP(S) entry URLs; this restriction
is not a network boundary for redirects or subresources. Outputs are new PNG
files in an existing directory (no overwrite), viewport-only at device scale 1.
CLI: `screenshot.py TARGET --output PATH [--width 1440] [--height 1000]
[--timeout 30] [--wait-selector SELECTOR]`. Readiness waits for load, an optional
visible selector, fonts and rendering frames, not network-idle. Playwright's
`animations="disabled"` makes static captures deterministic for finite
animations, but does not establish arbitrary application readiness.

The work deadline defaults to 30 seconds, with a separate 10-second cleanup
budget; the outer shell timeout should be at least 45 seconds. Context, browser
and driver closure are attempted on success, failure and handled cancellation.
The JSON result separates `image_written` from `cleanup_ok`; exit 0 requires both.
A cleanup error remains a nonzero exit even with an existing image. Hard kills
and host crashes cannot guarantee cleanup. The skill requires visual inspection
with `read_file`, or explicit disclosure when vision is unavailable. Real-browser
tests are opt-in with `AUSTERE_TEST_CHROME=1`; the validated baseline is macOS
arm64 / Chrome 154.0.8037.95 / Playwright 1.63.0. This does not promise cleanup or
rollback of Chrome's shared Crashpad/updater state.

### Filesystem roots

Built-in and global skill roots sit outside the workspace, so
`AgentRuntimeV2._filesystem_readonly_roots()` exposes them as read-only
filesystem roots. Ordinary real-path accesses still follow workspace approval;
use skill URIs for scoped resource reads without out-of-workspace escalation.
Project skills already live inside the workspace and are not added (that would
make them unwritable). URI access is read-only even for project skills.

## Memory

Memory is a durable Markdown store the model can read and write across runs. It
is enabled by default (`memory_enabled=True`) and disabled per run with the CLI
`--no-memory` flag or SDK `ClientConfig(memory_enabled=False)`; disabling turns
off both the `austere://memory` resources and the memory instruction injection.

The store lives under `memory_root`, defaulting to `~/.austere/memory/`. On
startup `bootstrap_memory_store()` in `austere/app/runtime/instructions.py`
creates the layout and seeds `index.md` files if missing:

- `austere://memory/` — memory root (directory)
- `austere://memory/index.md` — root index file
- `austere://memory/global/` — cross-project user preferences and durable context
- `austere://memory/projects/<workspace_id>/` — per-workspace memory, where
  `<workspace_id>` is `sha256(project identity path)[:16]`. The identity path
  (`project_identity_path`) is the nearest ancestor of the first workspace root
  that contains a `.git` — i.e. the git root — and falls back to the workspace
  root itself only outside a repository, so any subdirectory of one checkout
  resolves to the same project memory

The model accesses memory through the ordinary filesystem tools using
`austere://memory/...` URIs (read via `READS_FS` tools, write via
`write_file` / `update_file`). `MemoryResourceHandler`
(`austere.core.resources.memory`) resolves those URIs to real files under
`memory_root` and is registered in `AustereResourceResolver` only when both
`memory_root` and `current_workspace_id` are provided. `memory_instruction_source`
(`austere.core.instructions.sources`) injects the memory roots, index snippets,
and usage rules (memory files are Markdown only; read specific files only when
relevant; write only when the user explicitly asks). Memory must not override
the user's current explicit request, safety rules, secret handling, approval
policy, or tool policy. If memory store initialization fails, the instruction
reports the error class instead of snippets.
