from __future__ import annotations

from pathlib import Path

import pytest

import austere
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.llm.messages import TextBlock


class _CaptureLLM:
    def __init__(self):
        self.messages = []

    async def generate_stream(self, messages, tools=None):
        self.messages = list(messages)
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _write_skill(root: Path, name: str, description: str) -> None:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(f"---\ndescription: {description}\n---\nbody\n", encoding="utf-8")


def _prompt_text(messages) -> str:
    return "\n".join(block.text for m in messages for block in m.content if isinstance(block, TextBlock))


@pytest.mark.asyncio
async def test_home_keeps_an_isolated_run_out_of_user_austere_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _CaptureLLM()))
    home = tmp_path / "app-home"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = austere.ClientConfig(
        provider="deepseek", workspace=workspace, home=home, read_settings=False, run_store="sqlite"
    )

    async with austere.Client(config) as client:
        result = await client.ask("hello")
        await client.save_run()

    assert result.status == "completed"
    assert not (Path.home() / ".austere").exists()
    assert (home / "memory" / "index.md").is_file()
    assert (home / "runs" / result.run_id).is_dir()


def test_each_namespace_can_be_overridden(tmp_path):
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            home=tmp_path / "home",
            run_store_path=tmp_path / "runs-root",
            memory_root=tmp_path / "mem",
            skills_dirs=[tmp_path / "skills-a"],
            read_settings=False,
        )
    )

    assert runtime.run_store.root == tmp_path / "runs-root"
    assert (tmp_path / "mem" / "index.md").is_file()
    assert runtime.workspace.skills_root_paths() == ((tmp_path / "skills-a").resolve(),)
    assert not (tmp_path / "home").exists()


def test_skills_dirs_must_be_a_sequence(tmp_path):
    with pytest.raises(ValueError, match="skills_dirs"):
        build_headless_runtime(
            HeadlessRuntimeConfig(
                provider="deepseek", workspace=tmp_path, skills_dirs=str(tmp_path), read_settings=False
            )
        )


@pytest.mark.asyncio
async def test_skills_dirs_are_discovered_in_order_and_readable(monkeypatch, tmp_path):
    llm = _CaptureLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    first, second = tmp_path / "app-skills", tmp_path / "user-skills"
    _write_skill(first, "app-only", "bundled with the app")
    _write_skill(first, "shared", "first version")
    _write_skill(second, "shared", "second version")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    config = austere.ClientConfig(
        provider="deepseek",
        workspace=workspace,
        home=tmp_path / "home",
        skills_dirs=[first, second],
        read_settings=False,
        run_store="memory",
    )

    async with austere.Client(config) as client:
        await client.ask("hello")
        readonly = client._runtime.workspace.readonly_roots()

    prompt = _prompt_text(llm.messages)
    assert "app-only: bundled with the app" in prompt
    assert "shared: second version" in prompt
    assert "first version" not in prompt
    assert str(first.resolve()) in readonly and str(second.resolve()) in readonly
    assert not (tmp_path / "home" / "skills").exists()


def test_subagent_child_follows_the_parent_skill_roots(monkeypatch, tmp_path):
    captured = {}

    def fake_build(*, skill_roots=None, **kwargs):
        captured["skill_roots"] = skill_roots
        return None

    monkeypatch.setattr("austere.app.factory.build_subagent_spawn_executor", fake_build)
    build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, home=tmp_path / "home", read_settings=False)
    )

    assert captured["skill_roots"] == [tmp_path / "home" / "skills"]
