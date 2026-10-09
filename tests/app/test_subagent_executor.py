from __future__ import annotations

import asyncio
import json

import pytest

from austere.app.interactions import HEADLESS_AUTO_DENY_REASON
from austere.app.settings_file import load_settings
from austere.app.subagent import (
    DEFAULT_SUBAGENT_TIMEOUT_SECONDS,
    SUBAGENT_TOOL_SELECTION,
    build_subagent_spawn_executor,
)
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.tools.assembly.instructions import GIT_TOOL_NAMES
from austere.core.tools.implementations.subagent import (
    SUBAGENT_TOOL_NAME,
    SubagentRequest,
)
from tests.helpers.git_tools import _init_repo
from tests.helpers.llm_messages import llm_text


@pytest.fixture(autouse=True)
def isolate_default_settings_path(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "austere.app.settings_file.DEFAULT_SETTINGS_PATH",
        tmp_path / "missing-setting.json",
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")


def _request() -> SubagentRequest:
    return SubagentRequest(task="map path handling", expected_output="file:line anchors")


def _executor(settings=None, **overrides):
    kwargs = dict(
        settings=settings,
        parent_provider="deepseek",
        parent_model=None,
        workspaces=["."],
    )
    kwargs.update(overrides)
    return build_subagent_spawn_executor(**kwargs)


class _ReadThenAnswerLLM:
    """First call: read a file. Second call: final answer with cache usage."""

    def __init__(self):
        self.count = 0
        self.captured_tools: list = []
        self.seen_messages: list = []
        self.closed = 0

    async def generate_stream(self, messages, tools=None):
        self.captured_tools = list(tools or [])
        self.seen_messages.extend(messages)
        self.count += 1
        if self.count == 1:
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_id="call-read",
                tool_name="read_file",
                tool_args=json.dumps({"file_path": "pyproject.toml"}),
            )
            yield StreamChunk(delta_type="done", usage={"total_tokens": 10})
            return
        yield StreamChunk(delta_type="text", text="anchors: pyproject.toml:1 project metadata")
        yield StreamChunk(
            delta_type="done",
            usage={
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "total_tokens": 110,
                "cache_hit_tokens": 60,
                "cache_miss_tokens": 40,
                "cache_write_tokens": 5,
            },
        )

    async def close(self):
        self.closed += 1


class _NeverFinishesLLM:
    """Keeps calling the same read tool forever (a runaway exploration loop)."""

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(
            delta_type="tool_call",
            tool_index=0,
            tool_id="call-loop",
            tool_name="read_file",
            tool_args=json.dumps({"file_path": "pyproject.toml"}),
        )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class _SlowLLM:
    def __init__(self):
        self.closed = 0

    async def generate_stream(self, messages, tools=None):
        await asyncio.sleep(30)
        yield StreamChunk(delta_type="text", text="too late")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    async def close(self):
        self.closed += 1


class _AbsorbsCancelLLM:
    """Swallows the deadline cancellation and finishes normally — the path
    wait_for silently reported as 'completed' (then downgraded to partial)."""

    def __init__(self):
        self.closed = 0

    async def generate_stream(self, messages, tools=None):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            pass
        yield StreamChunk(delta_type="text", text="absorbed partial conclusions")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    async def close(self):
        self.closed += 1


class _RaisesOnCancelLLM:
    """Replaces the deadline cancellation mid-unwind — the path where the
    RuntimeError fell into wait_for's partial arm and misreported the status."""

    def __init__(self):
        self.closed = 0

    async def generate_stream(self, messages, tools=None):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise RuntimeError("connection reset during unwind") from None
        yield StreamChunk(delta_type="text", text="unreachable")

    async def close(self):
        self.closed += 1


class _LoopsUntilReminderLLM:
    """Keeps exploring until a budget reminder arrives, then wraps up."""

    def __init__(self):
        self.seen_text = ""

    async def generate_stream(self, messages, tools=None):
        self.seen_text = "\n".join(str(getattr(m, "content", m)) for m in messages)
        if "<runtime-reminder>" in self.seen_text and "Budget notice" in self.seen_text:
            yield StreamChunk(delta_type="text", text="wind-down: pyproject.toml:1 project metadata")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
            return
        yield StreamChunk(
            delta_type="tool_call",
            tool_index=0,
            tool_id="call-loop",
            tool_name="read_file",
            tool_args=json.dumps({"file_path": "pyproject.toml"}),
        )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_executor_success_end_to_end(monkeypatch, tmp_path):
    llm = _ReadThenAnswerLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    execute = _executor(workspaces=[str(tmp_path)])
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    outcome = await execute(_request())

    assert outcome.status == "completed"
    assert outcome.answer == "anchors: pyproject.toml:1 project metadata"
    assert outcome.steps > 0
    assert outcome.tool_call_count == 1
    assert outcome.run_id
    assert outcome.usage.cache_hit_tokens == 60
    assert outcome.usage.cache_miss_tokens == 40
    assert outcome.usage.cache_write_tokens == 5
    assert outcome.explored and outcome.explored[0].startswith("read_file(")


@pytest.mark.asyncio
async def test_subagent_tool_surface_is_readonly_and_spawnless(monkeypatch, tmp_path):
    llm = _ReadThenAnswerLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    execute = _executor(workspaces=[str(tmp_path)])
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    await execute(_request())

    names = {tool.name for tool in llm.captured_tools}
    # read-only surface survives the filter ...
    assert "read_file" in names
    assert GIT_TOOL_NAMES <= names
    # ... while writes, execution, network, user input, background-task,
    # spawn, skill, and task-list tools are all gone (read-only + one-level
    # nesting cap + no user-facing work tracking on a one-shot exploration).
    assert not names & {
        "write_file",
        "update_file",
        "bash",
        "web_search",
        "web_fetch",
        "ask_user_question",
        "bash_output",
        "bash_kill",
        "shell",
        "shell_output",
        "shell_kill",
        SUBAGENT_TOOL_NAME,
        "skill",
        "task_create",
        "task_list",
        "task_get",
        "task_update",
    }


@pytest.mark.asyncio
async def test_subagent_system_prompt_is_explorer_resident_profile(monkeypatch, tmp_path):
    """子 runtime 的 system prompt 端到端锁:explorer 常驻 profile + 最小指令带,
    react 身份与不可执行能力的指导(写/shell/memory/skills)绝不出现。"""
    llm = _ReadThenAnswerLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    (tmp_path / "AGENTS.md").write_text("Project rule: explorer sees this.", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

    execute = _executor(workspaces=[str(tmp_path)])
    outcome = await execute(_request())
    assert outcome.status == "completed"

    system_text = "\n".join(llm_text(m) for m in llm.seen_messages if m.role == "system")
    # Explorer resident identity and rules (lifted out of the task message).
    assert "exploration subagent" in system_text
    assert '"Open questions"' in system_text
    assert "Never reveal secrets" in system_text
    rules = " ".join(system_text.split())
    assert "read-only fact finder" in rules
    assert "Do not provide reviews, correctness verdicts" in rules
    assert "complete only the separable fact-finding portion" in rules
    assert "Static reading is not runtime verification" in rules
    assert "Follow the OUTPUT CONTRACT directly, putting important findings first" in rules
    assert "Lead with a factual summary" not in rules
    # Minimal instruction band: environment facts + project AGENTS.md +
    # read-surface tool guidance.
    assert "current workspace:" in system_text
    assert "Project rule: explorer sees this." in system_text
    assert "Filesystem read/search guidance:" in system_text
    assert "Git tool guidance:" in system_text
    assert all(name in system_text for name in GIT_TOOL_NAMES)
    # No react identity, and no guidance for capabilities this surface cut:
    # writes, shell (env facts included), web, tasks, memory, skills.
    assert "precise, pragmatic engineering assistant" not in system_text
    assert "Match the naming and style of the surrounding code" not in system_text
    assert "Filesystem write guidance:" not in system_text
    assert "shell env:" not in system_text
    assert "web_fetch" not in system_text
    assert "task_create" not in system_text
    assert "austere://memory/" not in system_text
    assert "Available Skills:" not in system_text
    # The read/git guidance itself must use the execution-less variants: no
    # shell fallback, approval path, or sandbox escape on this surface.
    assert "bash/shell" not in system_text
    assert "sandbox=false" not in system_text

    # The task message carries only the per-spawn spec.
    user_text = "\n".join(str(getattr(m, "content", m)) for m in llm.seen_messages if getattr(m, "role", "") == "user")
    assert "## TASK" in user_text
    assert "## OUTPUT CONTRACT" in user_text
    assert "exploration subagent" not in user_text


@pytest.mark.asyncio
async def test_executor_runaway_loop_is_bounded_by_timeout(monkeypatch, tmp_path):
    # With no spawn-specific step cap, the wall clock is the ONLY thing that
    # stops a sub-run stuck in a tool loop — and what it explored before the
    # kill still flows back. The window is deliberately loose: on a loaded
    # machine the first cancellable point can be slow to reach. The old
    # misclassification this file was bitten by (a cancellation absorbed
    # mid-unwind reporting "partial", issues/012 § 墙钟取消的 status 语义) is
    # now pinned by expired()-based classification and the dedicated
    # _AbsorbsCancelLLM/_RaisesOnCancelLLM tests below. The step budget's own
    # contract is covered deterministically by the sibling knob test.
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _NeverFinishesLLM()))
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(json.dumps({"subagent": {"timeout_seconds": 2}}), encoding="utf-8")
    settings = load_settings(settings_path)

    execute = _executor(settings=settings, workspaces=[str(tmp_path)])
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    outcome = await execute(_request())

    assert outcome.status == "timeout"
    assert outcome.failure_reason == "wall-clock limit 2s"
    assert outcome.explored
    assert outcome.steps > 0


@pytest.mark.asyncio
async def test_executor_inherits_generic_max_steps_knob_and_refluxes_partial(monkeypatch, tmp_path):
    # The subagent section has no step cap of its own; the documented escape
    # hatch is the generic max_steps runtime knob under the subagent's OWN
    # provider/model. Overrunning it must still reflux as a partial with the
    # engine's reason — this is the only deterministic (non-wall-clock) path
    # into the executor's RuntimeError arm.
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _NeverFinishesLLM()))
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(
        json.dumps(
            {
                "providers": {
                    "cheap": {
                        "type": "chat_completions",
                        "base_url": "https://example.invalid/v1",
                        "api_key_env": "DEEPSEEK_API_KEY",
                        "models": {"mini": {"model_name": "mini-model", "max_steps": 6}},
                    }
                },
                "subagent": {"provider": "cheap", "model": "mini"},
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(settings_path)

    execute = _executor(settings=settings, workspaces=[str(tmp_path)])
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    outcome = await execute(_request())

    assert outcome.status == "partial"
    assert "max_auto_steps" in outcome.failure_reason
    assert outcome.explored
    assert outcome.steps > 0
    # The reflux carries only a delivered final message — deliberately no
    # salvage of mid-run narration. A run that never wrote one comes back
    # empty, and the reflux renders "(no draft answer was produced)".
    assert outcome.answer == ""


@pytest.mark.asyncio
async def test_executor_timeout_returns_timeout(monkeypatch, tmp_path):
    llm = _SlowLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(json.dumps({"subagent": {"timeout_seconds": 0.2}}), encoding="utf-8")
    settings = load_settings(settings_path)

    execute = _executor(settings=settings, workspaces=[str(tmp_path)])
    outcome = await execute(_request())

    assert outcome.status == "timeout"
    assert outcome.failure_reason == "wall-clock limit 0.2s"
    assert llm.closed == 1  # finally closed the sub-runtime


@pytest.mark.asyncio
async def test_timeout_swallowed_cancellation_still_reports_timeout(monkeypatch, tmp_path):
    # The deadline's expired() flag classifies the outcome even when the
    # sub-run absorbs the cancellation and returns normally. Deliberate
    # semantics, not a bug: an answer that overran the wall clock is STILL a
    # timeout — the label stays honest and the answer still flows back.
    llm = _AbsorbsCancelLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(json.dumps({"subagent": {"timeout_seconds": 0.2}}), encoding="utf-8")
    settings = load_settings(settings_path)

    execute = _executor(settings=settings, workspaces=[str(tmp_path)])
    outcome = await execute(_request())

    assert outcome.status == "timeout"
    assert outcome.failure_reason == "wall-clock limit 0.2s"
    assert outcome.answer == "absorbed partial conclusions"
    assert llm.closed == 1


@pytest.mark.asyncio
async def test_timeout_exception_replacement_still_reports_timeout(monkeypatch, tmp_path):
    # If unwinding replaces the deadline's CancelledError (here: an except
    # arm raising RuntimeError), the exception reaches the executor's
    # RuntimeError arm — expired() must classify it as a timeout, and the
    # failure reason must be the wall clock's, not the impostor's.
    llm = _RaisesOnCancelLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(json.dumps({"subagent": {"timeout_seconds": 0.2}}), encoding="utf-8")
    settings = load_settings(settings_path)

    execute = _executor(settings=settings, workspaces=[str(tmp_path)])
    outcome = await execute(_request())

    assert outcome.status == "timeout"
    assert outcome.failure_reason == "wall-clock limit 0.2s"
    assert llm.closed == 1


@pytest.mark.asyncio
async def test_budget_reminder_drives_wind_down_end_to_end(monkeypatch, tmp_path):
    # Deterministic firing: the provider reads the tier-1 threshold through
    # the module global AT CALL TIME (pinned by a comment in subagent.py), so
    # zeroing it makes the very first tool batch trigger the wind-down
    # reminder — no real waiting, no flaky wall-clock coupling.
    monkeypatch.setattr("austere.app.subagent._BUDGET_TIER1_FRACTION", 0.0)
    llm = _LoopsUntilReminderLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    execute = _executor(workspaces=[str(tmp_path)])
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    outcome = await execute(_request())

    assert "<runtime-reminder>" in llm.seen_text
    assert "Budget notice" in llm.seen_text
    assert outcome.status == "completed"
    assert outcome.answer == "wind-down: pyproject.toml:1 project metadata"


@pytest.mark.asyncio
async def test_executor_cancellation_propagates_and_closes(monkeypatch, tmp_path):
    llm = _SlowLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    execute = _executor(workspaces=[str(tmp_path)])
    task = asyncio.create_task(execute(_request()))
    await asyncio.sleep(0.3)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert llm.closed == 1


@pytest.mark.asyncio
async def test_executor_settings_override_and_config_hygiene(monkeypatch, tmp_path):
    captured_configs = []
    llm = _ReadThenAnswerLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    import austere.app.factory as factory_module

    real_build = factory_module._build_headless_runtime

    def capturing_build(config, *, settings):
        captured_configs.append(config)
        return real_build(config, settings=settings)

    monkeypatch.setattr(factory_module, "_build_headless_runtime", capturing_build)

    settings_path = tmp_path / "setting.json"
    settings_path.write_text(
        json.dumps(
            {
                "providers": {
                    "cheap": {
                        "type": "chat_completions",
                        "base_url": "https://example.invalid/v1",
                        "api_key_env": "DEEPSEEK_API_KEY",
                        "models": {"mini": {"model_name": "mini-model"}},
                    }
                },
                "subagent": {"provider": "cheap", "model": "mini"},
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(settings_path)

    execute = _executor(
        settings=settings,
        parent_model="some-parent-alias",
        workspaces=[str(tmp_path)],
    )
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    await execute(_request())

    [config] = captured_configs
    # settings override wins, and the parent's model alias does not leak
    # into the overriding provider.
    assert config.provider == "cheap"
    assert config.model == "mini"
    # No spawn-specific step cap: the sub-run inherits the generic max_steps
    # runtime knob (unset here) instead.
    assert config.max_steps is None
    # hygiene: the negative list that keeps sub-runs isolated.
    assert config.env_file is None
    assert config.subagent_tool is False
    assert config.run_store == "memory"
    assert config.tool_selection == SUBAGENT_TOOL_SELECTION
    assert SUBAGENT_TOOL_NAME in config.tool_selection.deny_names
    assert config.git_confine_to_workspace is True
    # prompt surface hygiene: the explorer resident profile with the minimal
    # instruction band (environment + project files only).
    assert config.prompt_profile == "explorer"
    assert config.memory_enabled is False
    assert config.skills_enabled is False


@pytest.mark.asyncio
async def test_subagent_reads_git_history_inside_workspace(monkeypatch, tmp_path):
    _init_repo(tmp_path)

    class _GitThenAnswerLLM:
        def __init__(self):
            self.count = 0
            self.seen_messages = []

        async def generate_stream(self, messages, tools=None):
            self.seen_messages.extend(messages)
            self.count += 1
            if self.count == 1:
                assert GIT_TOOL_NAMES <= {tool.name for tool in tools}
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="call-git",
                    tool_name="git_log",
                    tool_args=json.dumps({"max_count": 1}),
                )
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return
            yield StreamChunk(delta_type="text", text="The repository has an initial commit.")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = _GitThenAnswerLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    outcome = await _executor(workspaces=[str(tmp_path)])(_request())

    assert outcome.status == "completed"
    observations = [llm_text(message) for message in llm.seen_messages if message.role == "tool"]
    assert observations
    assert any('"subject": "init"' in text for text in observations)
    assert any(entry.startswith("git_log(") and not entry.endswith("[denied]") for entry in outcome.explored)


@pytest.mark.asyncio
async def test_subagent_out_of_workspace_git_read_is_denied(monkeypatch, tmp_path):
    """越界 git 读的泄漏回归锁:repo_path 指向 workspace 外仓库时,resolver
    升级 DANGEROUS → 需审批 → deny-continue 端口拒绝,外部仓库内容绝不能到达
    子 LLM;但拒绝以 observation 回流,run 继续并交出最终答案(issues/013)。"""
    import subprocess

    workspace = tmp_path / "workspace"
    outside_repo = tmp_path / "outside_repo"
    workspace.mkdir()
    outside_repo.mkdir()
    sentinel = "SENTINEL-CONTENT-DO-NOT-LEAK"
    subprocess.run(["git", "init"], cwd=outside_repo, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=outside_repo, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=outside_repo, capture_output=True, check=True)
    (outside_repo / "secret.txt").write_text(sentinel, encoding="utf-8")
    subprocess.run(["git", "add", "secret.txt"], cwd=outside_repo, capture_output=True, check=True)
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-m", "secret"],
        cwd=outside_repo,
        capture_output=True,
        check=True,
    )

    class _EscapingLLM:
        def __init__(self):
            self.count = 0
            self.seen_messages: list = []

        async def generate_stream(self, messages, tools=None):
            self.seen_messages.extend(messages)
            self.count += 1
            if self.count == 1:
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="call-escape",
                    tool_name="git_show",
                    tool_args=json.dumps({"repo_path": str(outside_repo), "ref": "HEAD"}),
                )
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return
            yield StreamChunk(delta_type="text", text="conclusion: outside repo is out of scope")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = _EscapingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    execute = _executor(workspaces=[str(workspace)])
    outcome = await execute(_request())

    # The denial flows back as an observation and the run continues to a
    # final answer; the sentinel never reaches any message the sub-LLM saw.
    assert outcome.status == "completed"
    assert outcome.answer
    assert sentinel not in outcome.answer
    seen_text = "\n".join(str(getattr(m, "content", m)) for m in llm.seen_messages)
    assert sentinel not in seen_text
    assert HEADLESS_AUTO_DENY_REASON in seen_text
    # trail 必须标出这次调用被拒,而不是读成一次成功的读取。
    assert any(entry.startswith("git_show(") and entry.endswith("[denied]") for entry in outcome.explored)


@pytest.mark.asyncio
async def test_subagent_nested_workspace_git_walk_up_is_denied(monkeypatch, tmp_path):
    """严格 git scope 的回归锁:workspace 是更大仓库的子目录时,缺省(无
    repo_path)的 git 调用会上溯到外层 root——confine_to_workspace 必须把它
    升级拦下,外层仓库内容(哨兵)绝不能到达子 LLM;拒绝回流后 run 继续。"""
    import subprocess

    outer = tmp_path / "outer"
    workspace = outer / "packages" / "ws"
    workspace.mkdir(parents=True)
    sentinel = "OUTER-REPO-SENTINEL-DO-NOT-LEAK"
    subprocess.run(["git", "init"], cwd=outer, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=outer, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=outer, capture_output=True, check=True)
    (outer / "secret.txt").write_text(sentinel, encoding="utf-8")
    subprocess.run(["git", "add", "secret.txt"], cwd=outer, capture_output=True, check=True)
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-m", "secret"],
        cwd=outer,
        capture_output=True,
        check=True,
    )

    class _WalkUpLLM:
        def __init__(self):
            self.count = 0
            self.seen_messages: list = []

        async def generate_stream(self, messages, tools=None):
            self.seen_messages.extend(messages)
            self.count += 1
            if self.count == 1:
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="call-walkup",
                    tool_name="git_show",
                    tool_args=json.dumps({"ref": "HEAD"}),
                )
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return
            yield StreamChunk(delta_type="text", text="conclusion: no git history within the workspace")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = _WalkUpLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    execute = _executor(workspaces=[str(workspace)])
    outcome = await execute(_request())

    assert outcome.status == "completed"
    assert outcome.answer
    assert sentinel not in outcome.answer
    seen_text = "\n".join(str(getattr(m, "content", m)) for m in llm.seen_messages)
    assert sentinel not in seen_text
    assert any(entry.startswith("git_show(") and entry.endswith("[denied]") for entry in outcome.explored)


@pytest.mark.asyncio
async def test_subagent_denied_call_does_not_cancel_batch_siblings(monkeypatch, tmp_path):
    """deny-continue 的 continue_batch=True 端到端语义:同批里排在越界调用
    之后的界内读必须照常执行,其内容到达子 LLM,run 继续并交出答案。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = "IN-SCOPE-MARKER-CONTENT"
    (workspace / "notes.txt").write_text(marker, encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = "OUTSIDE-SENTINEL-DO-NOT-LEAK"
    (outside / "secret.txt").write_text(sentinel, encoding="utf-8")

    class _MixedBatchLLM:
        def __init__(self):
            self.count = 0
            self.seen_messages: list = []

        async def generate_stream(self, messages, tools=None):
            self.seen_messages.extend(messages)
            self.count += 1
            if self.count == 1:
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="call-escape",
                    tool_name="read_file",
                    tool_args=json.dumps({"file_path": str(outside / "secret.txt")}),
                )
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=1,
                    tool_id="call-inscope",
                    tool_name="read_file",
                    tool_args=json.dumps({"file_path": "notes.txt"}),
                )
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return
            yield StreamChunk(delta_type="text", text="anchors: notes.txt:1 marker note")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llm = _MixedBatchLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    execute = _executor(workspaces=[str(workspace)])
    outcome = await execute(_request())

    assert outcome.status == "completed"
    assert outcome.answer
    seen_text = "\n".join(str(getattr(m, "content", m)) for m in llm.seen_messages)
    # 越界读被拒(observation 带自动拒绝说明、内容不泄漏),界内兄弟调用照常执行。
    assert HEADLESS_AUTO_DENY_REASON in seen_text
    assert sentinel not in seen_text
    assert marker in seen_text
    # trail 区分两笔调用的结局:被拒的带标记,执行成功的不带。
    assert any(entry.endswith("[denied]") for entry in outcome.explored)
    assert any(entry.startswith("read_file(") and not entry.endswith("[denied]") for entry in outcome.explored)


@pytest.mark.asyncio
async def test_subagent_guidance_reaches_react_and_plan_surfaces(monkeypatch, tmp_path):
    """进入规划前后指导均跟随 explore 是否注册，不随阶段变化。"""
    from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _ReadThenAnswerLLM()))

    def surface_layer_names(runtime) -> tuple[set[str], set[str]]:
        llm_context, _compact = runtime.build_context_builders()
        react = {layer.name for layer in llm_context.instruction_layers}
        runtime.begin_plan_turn("Investigate the implementation")
        plan_context, _ = runtime.build_context_builders()
        plan = {layer.name for layer in plan_context.instruction_layers}
        for context in (llm_context, plan_context):
            for layer in context.instruction_layers:
                if layer.name == "instructions.subagent_tool":
                    guidance = " ".join(layer.content.split())
                    assert "Scope both task and expected_output to fact collection" in guidance
                    assert "After results arrive, personally read the critical evidence" in guidance
        return react, plan

    enabled = build_headless_runtime(HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory"))
    await enabled.start(approval_callback=None)
    try:
        react, plan = surface_layer_names(enabled)
        assert "instructions.subagent_tool" in react
        assert "instructions.subagent_tool" in plan
    finally:
        await enabled.close()

    disabled = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", subagent_tool=False)
    )
    await disabled.start(approval_callback=None)
    try:
        react, plan = surface_layer_names(disabled)
        assert "instructions.subagent_tool" not in react
        assert "instructions.subagent_tool" not in plan
    finally:
        await disabled.close()


def test_default_timeout_is_far_above_intuition():
    # The wall clock is the only spawn-level budget, so it must be generous
    # enough for a real exploration
    # (doc/notes/implemented/2026-07-24-subagent_design.md §9).
    assert DEFAULT_SUBAGENT_TIMEOUT_SECONDS >= 600


@pytest.mark.asyncio
async def test_background_spawn_completes_and_notifies_next_turn(monkeypatch, tmp_path):
    """集成:真实 executor 后台跑完 → 答案落盘 → 下一 turn 的 reminder 送达。"""
    from austere.app.runtime import AgentRuntimeV2
    from austere.core.instructions import InstructionBundle
    from tests.helpers.llm_messages import llm_text

    llm = _ReadThenAnswerLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
        subagent_executor=_executor(workspaces=[str(tmp_path)]),
        subagent_background=True,
    )
    assert runtime.subagent_registry is not None

    task_id = runtime.subagent_registry.spawn(_request(), owner_run_id=runtime.run.id, task_brief="map path handling")
    await runtime.subagent_registry.tasks[task_id].handle

    # 完成路径先落盘:reminder 引用的 URI 在通知可见前就已可读。
    persisted = runtime.subagent_output_store.read_text(runtime.run.id, f"{task_id}.md")
    assert persisted == "anchors: pyproject.toml:1 project metadata"

    runtime.begin_turn("hello")
    reminder = llm_text(list(runtime.history.items())[-1].content)
    assert f"subagent task '{task_id}' (map path handling) finished: status=completed" in reminder
    assert "anchors: pyproject.toml:1 project metadata" in reminder
    assert runtime.subagent_registry.tasks[task_id].notified is True


@pytest.mark.asyncio
async def test_sync_explore_persists_through_runtime_wiring(monkeypatch, tmp_path):
    """集成:sync-only surface(无 registry)的 explore 经真实
    executor.execute 全链路落盘 —— assembly 把 subagent_output_store 接进
    provider,ToolExecutionContext.run_id 决定落盘目录,resource resolver
    能解析结果上的恢复 URI。"""
    from austere.app.runtime import AgentRuntimeV2
    from austere.core.instructions import InstructionBundle
    from austere.core.resources.model import ResourceCapability
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.policy import PolicyDecision

    llm = _ReadThenAnswerLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
        subagent_executor=_executor(workspaces=[str(tmp_path)]),
    )
    assert runtime.subagent_registry is None
    await runtime.start(approval_callback=None)
    try:
        outcome = await runtime.executor.execute(
            ToolInvocation(
                tool_name=SUBAGENT_TOOL_NAME,
                arguments={
                    "task": "map path handling",
                    "expected_output": "file:line anchors",
                    "task_summary": "path handling",
                },
                run_id=runtime.run.id,
                node_id="tools",
                step_id="step_1",
                tool_call_id="call_1",
            ),
            policy_result=PolicyDecision.ALLOW,
            invocation_id=f"{runtime.run.id}:step_1:call_1:1",
        )
        result = outcome.result
        assert result.status == "ok"
        assert result.text == "anchors: pyproject.toml:1 project metadata"

        persisted = result.output.persisted
        assert persisted is not None
        name = persisted.uri.removeprefix("austere://subagent/")
        assert persisted.path == str(runtime.subagent_output_store.output_path(runtime.run.id, name))
        assert runtime.subagent_output_store.read_text(runtime.run.id, name) == result.text
        assert result.display_metadata["subagent"]["uri"] == persisted.uri

        # 完成通知指向的恢复通道真实可用:URI 经 resolver 解析为只读文件。
        resolved = runtime.resource_resolver.resolve(persisted.uri, ResourceCapability.READ_TEXT)
        assert resolved.readonly is True
        assert resolved.path.read_text(encoding="utf-8") == result.text
    finally:
        await runtime.close()


def test_subagent_background_gate_and_passthrough(monkeypatch, tmp_path):
    """后台能力前端门控:runtime 默认不建 registry;HeadlessRuntimeConfig
    的 opt-in 传递生效。"""
    from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
    from austere.app.runtime import AgentRuntimeV2
    from austere.core.instructions import InstructionBundle

    direct = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
        subagent_executor=_executor(workspaces=[str(tmp_path)]),
    )
    assert direct.subagent_registry is None

    headless_default = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=str(tmp_path), run_store="memory")
    )
    assert headless_default.subagent_registry is None

    opted_in = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek", workspace=str(tmp_path), run_store="memory", subagent_background=True
        )
    )
    assert opted_in.subagent_registry is not None


def test_explorer_prompt_profile_requires_read_only_spawnless_config(tmp_path):
    """explorer profile 声称只读无派生;完整不变量在 AgentRuntimeV2 构造器
    fail-closed(不只 factory),拒绝一切矛盾组合:风险上限、bash_output/task
    残留、启用与 explorer 不一致的 plan entry、memory/skills、派生。"""
    from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
    from austere.app.runtime import AgentRuntimeV2

    with pytest.raises(ValueError, match="explorer"):
        build_headless_runtime(
            HeadlessRuntimeConfig(
                provider="deepseek", workspace=str(tmp_path), run_store="memory", prompt_profile="explorer"
            )
        )

    # 风险集合合规时,仍拒绝 explorer + plan_mode_tool=True 的矛盾配置,
    # 不因装配会省略 plan 工具就静默忽略这个开关。
    with pytest.raises(ValueError, match="plan_mode_tool"):
        build_headless_runtime(
            HeadlessRuntimeConfig(
                provider="deepseek",
                workspace=str(tmp_path),
                run_store="memory",
                prompt_profile="explorer",
                tool_selection=SUBAGENT_TOOL_SELECTION,
                subagent_tool=False,
                plan_mode_tool=True,
                memory_enabled=False,
                skills_enabled=False,
            )
        )

    # 直接构造 AgentRuntimeV2 不能绕过(默认 selection=None/plan_mode_tool=True
    # /memory/skills 全开,全部违反声明)。
    llm_config = {
        "provider": "chat_completions",
        "model_name": "test",
        "api_key": "not-needed",
        "base_url": "http://127.0.0.1/v1",
    }
    with pytest.raises(ValueError, match="explorer"):
        AgentRuntimeV2(llm_config=llm_config, instruction_cwd=tmp_path, prompt_profile="explorer")

    # 满足全部约束的直接构造与 factory 构造都放行。
    direct = AgentRuntimeV2(
        llm_config=llm_config,
        instruction_cwd=tmp_path,
        prompt_profile="explorer",
        tool_selection=SUBAGENT_TOOL_SELECTION,
        plan_mode_tool=False,
        memory_enabled=False,
        skills_enabled=False,
        tool_vision=False,
    )
    assert direct.prompt_profile == "explorer"

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=str(tmp_path),
            run_store="memory",
            prompt_profile="explorer",
            tool_selection=SUBAGENT_TOOL_SELECTION,
            subagent_tool=False,
            memory_enabled=False,
            skills_enabled=False,
            tool_vision=False,
        )
    )
    assert runtime.prompt_profile == "explorer"


def test_instruction_background_bullets_follow_registry(monkeypatch, tmp_path):
    """指导语要求广度侦察主动委托、精确读取留在主 agent；后台面要求等待
    仍有价值的结果、把结论依赖的任务当作回复的依赖且不与已委托范围赛跑，
    且只在 react 面给出克制的 kill 条件。"""
    from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime

    sync_runtime = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=str(tmp_path), run_store="memory")
    )
    [sync_source] = sync_runtime._subagent_instruction_sources()
    assert "proactively delegate to explore" in sync_source.content
    assert "files whose exact contents" in sync_source.content
    assert "subagent_kill" not in sync_source.content
    assert "automatic completion notification" not in sync_source.content
    # persistence bullet 跟 store 走(app runtime 无条件构建),同步面也
    # 落盘,re-read 指引在两种面都成立。
    assert "austere://subagent/" in sync_source.content
    assert sync_source.content.count("Completed answers persist") == 1
    # 依赖/反赛跑 bullet 只属于后台变体:同步面结果当轮即回,无此语境。
    assert "dependency" not in sync_source.content
    assert "delegated scope" not in sync_source.content

    background_runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek", workspace=str(tmp_path), run_store="memory", subagent_background=True
        )
    )
    [background_source] = background_runtime._subagent_instruction_sources()
    assert "end the turn and let the automatic completion notification" in background_source.content
    assert "whose findings your reply needs is a dependency" in background_source.content
    assert "The delegated scope belongs to the subagent" in background_source.content
    assert "Do not use subagent_kill merely" in background_source.content
    assert "overall task objective is already satisfied" in background_source.content
    assert "user explicitly requests" in background_source.content
    assert "austere://subagent/" in background_source.content
    assert background_source.content.count("Completed answers persist") == 1
    for source in (sync_source, background_source):
        guidance = " ".join(source.content.split())
        assert "Do not delegate reviews, correctness verdicts" in guidance
        assert "fact collection to support your own review, not the review itself" in guidance


@pytest.mark.parametrize("preset", ["writer", "intelligence"])
def test_explorer_runtime_is_immune_to_prompts_active(tmp_path, preset):
    """决策回归锁:setting.json 的 prompts.active 只作用于 react 主表面。
    子 agent 运行时(prompt_profile="explorer")读同一份 settings,persona
    不得被替换 — 否则探索子 agent 会顶着自定义人格跑只读面。"""
    import json

    from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime

    prompt_file = tmp_path / "writer.md"
    prompt_file.write_text("Persona from settings file.", encoding="utf-8")
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(
        json.dumps({"prompts": {"active": preset, "presets": {"writer": str(prompt_file)}}}),
        encoding="utf-8",
    )

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=str(tmp_path),
            run_store="memory",
            prompt_profile="explorer",
            tool_selection=SUBAGENT_TOOL_SELECTION,
            subagent_tool=False,
            memory_enabled=False,
            skills_enabled=False,
            tool_vision=False,
            settings_file=settings_path,
        )
    )

    assert runtime.prompt_profile == "explorer"
