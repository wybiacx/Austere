from __future__ import annotations

import pytest

import austere
from austere.app.attachments import render_host_context
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.llm.messages import ImageBlock, TextBlock

CONTEXT = (
    austere.HostContext("Project", "alpha strategy", ref="project:42"),
    austere.HostContext("Snippet", "x = 1"),
)
RENDERED = (
    '<host-context label="Project" ref="project:42">\nalpha strategy\n</host-context>\n\n'
    '<host-context label="Snippet">\nx = 1\n</host-context>'
)


class _CaptureLLM:
    def __init__(self):
        self.messages = []

    async def generate_stream(self, messages, tools=None):
        self.messages = list(messages)
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _user_message(messages, prompt):
    return next(
        m
        for m in messages
        if m.role == "user" and any(isinstance(b, TextBlock) and b.text == prompt for b in m.content)
    )


def _install(monkeypatch):
    llm = _CaptureLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    return llm


def _config(tmp_path, **overrides):
    return austere.ClientConfig(provider="deepseek", workspace=tmp_path, read_settings=False, **overrides)


@pytest.mark.asyncio
async def test_context_reaches_the_model_and_stays_separate(monkeypatch, tmp_path):
    llm = _install(monkeypatch)

    async with austere.Client(_config(tmp_path, run_store="memory")) as client:
        result = await client.ask("compare the backtests", context=CONTEXT)
        history = client.history()

    sent = _user_message(llm.messages, "compare the backtests")
    assert [b.text for b in sent.content if isinstance(b, TextBlock)] == ["compare the backtests", RENDERED]
    for messages in (result.messages, history.messages):
        user = messages[0]
        assert (user.role, user.content, user.context) == ("user", "compare the backtests", CONTEXT)
        assert messages[1].context == ()


@pytest.mark.asyncio
async def test_stream_and_plan_turns_accept_context(monkeypatch, tmp_path):
    llm = _install(monkeypatch)

    async def approve(request):
        return austere.ApprovalDecision("approve")

    async with austere.Client(_config(tmp_path, run_store="memory"), on_approval=approve) as client:
        async with client.stream("plan it", plan=True, context=CONTEXT[:1]) as turn:
            async for _event in turn:
                pass
            result = await turn.result()

    assert result.messages[0].context == CONTEXT[:1]
    assert RENDERED.split("\n\n")[0] in [
        b.text for b in _user_message(llm.messages, "plan it").content if isinstance(b, TextBlock)
    ]


@pytest.mark.asyncio
async def test_context_with_attachments_keeps_the_layout(monkeypatch, tmp_path):
    llm = _install(monkeypatch)
    image = tmp_path / "chart.png"
    image.write_bytes(b"png bytes")

    async with austere.Client(_config(tmp_path, run_store="memory")) as client:
        result = await client.ask("describe", context=CONTEXT, attachments=[image])

    sent = _user_message(llm.messages, "describe")
    texts = [b.text for b in sent.content if isinstance(b, TextBlock)]
    assert texts[:2] == ["describe", RENDERED]
    assert texts[2].startswith("Attachments:")
    assert isinstance(sent.content[-1], ImageBlock)
    user = result.messages[0]
    assert user.context == CONTEXT and RENDERED not in user.content
    assert user.content.startswith("describe") and len(user.attachments) == 1


@pytest.mark.asyncio
async def test_context_survives_save_and_load(monkeypatch, tmp_path):
    _install(monkeypatch)
    config = _config(tmp_path, run_store_path=tmp_path / "runs", memory_enabled=False)

    async with austere.Client(config) as client:
        await client.ask("remember this", context=CONTEXT)
        run_id = client.run_id
    async with austere.Client(config) as client:
        await client.load_run(run_id)
        user = client.history().messages[0]

    assert (user.content, user.context) == ("remember this", CONTEXT)


@pytest.mark.asyncio
async def test_attribute_values_are_escaped(monkeypatch, tmp_path):
    llm = _install(monkeypatch)
    item = austere.HostContext('A "quoted" <label>', "body", ref="x&y")

    async with austere.Client(_config(tmp_path, run_store="memory")) as client:
        result = await client.ask("go", context=[item])

    texts = [b.text for b in _user_message(llm.messages, "go").content if isinstance(b, TextBlock)]
    assert texts[1] == '<host-context label="A &quot;quoted&quot; &lt;label&gt;" ref="x&amp;y">\nbody\n</host-context>'
    assert result.messages[0].context == (item,)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "context",
    [
        austere.HostContext("label", "body"),
        "text",
        [{"label": "a", "content": "b"}],
        [austere.HostContext("", "body")],
        [austere.HostContext("label", "  ")],
        [austere.HostContext("label", "body", ref=None)],  # type: ignore[arg-type]
    ],
)
async def test_invalid_context_is_rejected_before_the_turn(monkeypatch, tmp_path, context):
    _install(monkeypatch)

    async with austere.Client(_config(tmp_path, run_store="memory")) as client:
        with pytest.raises(austere.AustereConfigurationError):
            await client.ask("go", context=context)
        assert client.status().state == "idle"
        assert client.history().messages == []


@pytest.mark.asyncio
async def test_prompt_equal_to_the_rendering_is_kept(monkeypatch, tmp_path):
    _install(monkeypatch)
    prompt = render_host_context(CONTEXT)

    async with austere.Client(_config(tmp_path, run_store="memory")) as client:
        result = await client.ask(prompt, context=CONTEXT)
        history = client.history()

    for messages in (result.messages, history.messages):
        assert (messages[0].content, messages[0].context) == (prompt, CONTEXT)
