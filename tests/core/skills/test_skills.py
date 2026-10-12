from __future__ import annotations

import shlex
import tomllib
from pathlib import Path

import pytest

from austere.core.context.builders.adaptive import AdaptiveHistoryBuilder
from austere.core.context.history_store import HistoryStore
from austere.core.instructions import resolve_instructions, static_instruction
from austere.core.prompts.catalog import REACT_DELIVERY_PROMPT, REACT_SAFETY_PROMPT
from austere.core.prompts.profiles import react_profile
from austere.core.skills import (
    SkillRegistry,
    build_skill_provider,
    builtin_skills_root,
    load_skill_body,
    skill_manifest_instruction,
)
from austere.core.skills.parse import split_frontmatter
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from tests.helpers.llm_messages import llm_from_dict, llm_text


def _write_skill(root, name, *, description="do a thing", body="Instructions here.", extra=None):
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    text = f"---\nname: {name}\ndescription: {description}\n---\n{body}\n"
    (skill_dir / "SKILL.md").write_text(text, encoding="utf-8")
    for rel, content in (extra or {}).items():
        path = skill_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return skill_dir


# --- frontmatter parsing -------------------------------------------------


def test_split_frontmatter_extracts_meta_and_body():
    meta, body = split_frontmatter("---\nname: x\ndescription: hi\n---\nBody line.\n")
    assert meta == {"name": "x", "description": "hi"}
    assert body == "Body line."


def test_split_frontmatter_without_fence_is_all_body():
    meta, body = split_frontmatter("No frontmatter here.")
    assert meta == {}
    assert body == "No frontmatter here."


def test_split_frontmatter_unterminated_fence_is_all_body():
    raw = "---\nname: x\nnever closed"
    meta, body = split_frontmatter(raw)
    assert meta == {}
    assert body == raw


# --- registry ------------------------------------------------------------


def test_registry_scans_global_and_project(tmp_path):
    global_root = tmp_path / "global"
    project_root = tmp_path / "project"
    _write_skill(global_root, "alpha", description="global alpha")
    _write_skill(project_root, "beta", description="project beta")

    registry = SkillRegistry(global_roots=[global_root], project_roots=[project_root])
    names = {d.name: d.source for d in registry.descriptors()}

    assert names == {"alpha": "global", "beta": "project"}


def test_registry_project_overrides_global(tmp_path):
    global_root = tmp_path / "global"
    project_root = tmp_path / "project"
    _write_skill(global_root, "shared", description="global version")
    _write_skill(project_root, "shared", description="project version")

    registry = SkillRegistry(global_roots=[global_root], project_roots=[project_root])
    descriptors = registry.descriptors()

    assert len(descriptors) == 1
    assert descriptors[0].source == "project"
    assert descriptors[0].description == "project version"


def test_registry_skips_missing_and_bad_skills(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "good", description="usable")
    # directory without SKILL.md
    (root / "empty").mkdir(parents=True)
    # SKILL.md without a description
    no_desc = root / "nodesc"
    no_desc.mkdir(parents=True)
    (no_desc / "SKILL.md").write_text("---\nname: nodesc\n---\nbody\n", encoding="utf-8")

    registry = SkillRegistry(global_roots=[root])
    names = [d.name for d in registry.descriptors()]

    assert names == ["good"]


def test_registry_empty_roots_returns_nothing(tmp_path):
    registry = SkillRegistry(global_roots=[tmp_path / "missing"], project_roots=[tmp_path / "nope"])
    assert registry.descriptors() == ()
    assert registry.get("anything") is None


def test_registry_caches_descriptors_until_reload(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "first", description="first")
    registry = SkillRegistry(global_roots=[root])

    assert [d.name for d in registry.descriptors()] == ["first"]

    # adding a skill after the first scan is not visible while cached
    _write_skill(root, "second", description="second")
    assert [d.name for d in registry.descriptors()] == ["first"]
    assert registry.get("second") is None

    # reload re-scans and picks it up
    registry.reload()
    assert [d.name for d in registry.descriptors()] == ["first", "second"]
    assert registry.get("second") is not None


def test_registry_builtin_tier_and_user_override(tmp_path):
    builtin_root = tmp_path / "builtin"
    global_root = tmp_path / "global"
    _write_skill(builtin_root, "stock", description="built-in stock")
    _write_skill(builtin_root, "shared", description="built-in shared")
    _write_skill(global_root, "shared", description="user shared")

    registry = SkillRegistry(builtin_root=builtin_root, global_roots=[global_root])
    by_name = {d.name: d for d in registry.descriptors()}

    assert by_name["stock"].source == "builtin"
    # a same-named user (global) skill overrides the built-in one
    assert by_name["shared"].source == "global"
    assert by_name["shared"].description == "user shared"


# --- shipped built-in skills ---------------------------------------------


def test_builtin_skills_are_present_and_loadable():
    registry = SkillRegistry(builtin_root=builtin_skills_root())
    by_name = {d.name: d for d in registry.descriptors()}

    for name in (
        "code-review",
        "skill-creator",
        "skill-installer",
        "research-graph",
        "chrome-screenshot",
        "minimax-tts",
        "humanizer",
    ):
        assert name in by_name, f"missing built-in skill: {name}"
        descriptor = by_name[name]
        assert descriptor.source == "builtin"
        assert descriptor.description.strip()
        loaded = load_skill_body(descriptor)
        assert loaded.body.strip()


def test_chrome_screenshot_skill_exposes_script_and_safety_contract():
    from austere.core.skills.loader import render_skill_body

    registry = SkillRegistry(builtin_root=builtin_skills_root())
    descriptor = registry.get("chrome-screenshot")
    assert descriptor is not None
    loaded = load_skill_body(descriptor)
    rendered = render_skill_body(loaded)
    script = descriptor.root_path / "scripts/screenshot.py"
    assert script.is_file()
    assert "austere://skills/chrome-screenshot/scripts/screenshot.py" in rendered
    assert f"Execution path: {script.resolve()}" in rendered
    assert "Python interpreter:" in rendered
    for text in (
        "sandbox=false",
        "--no-sandbox",
        'channel="chromium"',
        "chromium.executable_path",
        "playwright install chromium --no-shell --no-remove",
        "obtain approval",
        "PLAYWRIGHT_BROWSERS_PATH",
        "image_written",
        "cleanup_ok",
        "read_file",
    ):
        assert text in loaded.body


def test_chrome_screenshot_linux_configuration_is_browser_local():
    registry = SkillRegistry(builtin_root=builtin_skills_root())
    body = load_skill_body(registry.get("chrome-screenshot")).body
    section = body.split("## Linux configuration isolation", 1)[1].split("\n## ", 1)[0]
    for text in (
        "On Linux only",
        "XDG_CONFIG_HOME",
        "browser launch environment",
        "even when the caller explicitly set",
        "TMPDIR",
        "removed after browser/driver cleanup",
        "No manual XDG override",
        "parent environment",
        "global shell policy",
        "macOS/Windows behavior remain unchanged",
        "PLAYWRIGHT_BROWSERS_PATH",
        "persistent browser installation",
    ):
        assert text in section
    assert "deletion errors or timeouts also set `cleanup_ok=false`" in body


def test_chrome_screenshot_commands_share_a_persistent_cache():
    registry = SkillRegistry(builtin_root=builtin_skills_root())
    body = load_skill_body(registry.get("chrome-screenshot")).body
    assert body.index("## Persistent browser cache") < body.index("chromium.executable_path")
    assert "| Linux | `$HOME/.cache/ms-playwright` |" in body
    prefix = 'PLAYWRIGHT_BROWSERS_PATH="<absolute-cache>" "<python>" '
    commands = [line for line in body.splitlines() if line.startswith("PLAYWRIGHT_BROWSERS_PATH=")]
    assert len(commands) == 5
    assert all(command.startswith(prefix) for command in commands)
    assert sum(command.startswith(prefix + "-c ") for command in commands) == 1
    installs = [shlex.split(command) for command in commands if "-m playwright " in command]
    assert len(installs) == 2
    assert all(
        argv[:4] == ["PLAYWRIGHT_BROWSERS_PATH=<absolute-cache>", "<python>", "-m", "playwright"] for argv in installs
    )
    assert {tuple(argv[4:]) for argv in installs} == {
        ("install", "chromium", "--no-shell", "--no-remove"),
        ("install-deps", "chromium"),
    }
    for heading, expected_args in (
        ("## Install when missing", ["install", "chromium", "--no-shell", "--no-remove"]),
        ("## Manual Linux dependency repair", ["install-deps", "chromium"]),
    ):
        section = body.split(heading, 1)[1].split("\n## ", 1)[0]
        section_commands = [shlex.split(line) for line in section.splitlines() if line.startswith(prefix)]
        assert len(section_commands) == 1
        assert section_commands[0][4:] == expected_args
    assert sum(command.startswith(prefix + '"<script>" ') for command in commands) == 2
    assert "XDG_CACHE_HOME" in body and "each command" in body


@pytest.mark.parametrize(
    ("heading", "requirements"),
    [
        (
            "## Install when missing",
            [
                "Linux, macOS and Windows",
                "obtain approval for browser download only",
                "execution tool's approval flow",
                "sandbox=false",
                "denied or installation fails",
                "--no-shell --no-remove",
            ],
        ),
        (
            "## Manual Linux dependency repair",
            [
                "libatk-1.0.so.0",
                "/etc/os-release",
                "architecture",
                "installed Playwright version",
                "Do not infer support from the presence of apt",
                "System dependency installation is user-run only",
                "Do not use tools to run",
                "passwordless sudo or root",
                "install-deps chromium",
                "do not execute it",
                "shell-quote",
                "no placeholders",
                "Do not ask for passwords",
                "end the turn and wait for the user's completion confirmation",
                "Permission to install is not confirmation of completion",
                "Do not poll",
                "cleanup_ok=true",
                "continue the original screenshot task",
                "Do not reinstall in a loop",
                "Unknown launch errors",
            ],
        ),
    ],
)
def test_chrome_screenshot_linux_preparation_and_recovery_contract(heading, requirements):
    registry = SkillRegistry(builtin_root=builtin_skills_root())
    body = load_skill_body(registry.get("chrome-screenshot")).body
    assert heading in body
    section = body.split(heading, 1)[1].split("\n## ", 1)[0]
    for requirement in requirements:
        assert requirement in section


def test_playwright_is_a_default_dependency_with_compatible_browser_extra():
    root = Path(__file__).resolve().parents[3]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "playwright>=1.63.0,<2" in project["dependencies"]
    assert project["optional-dependencies"]["browser"] == []
    locked = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    austere = next(package for package in locked["package"] if package["name"] == "austere")
    assert {"name": "playwright"} in austere["dependencies"]
    requirement = next(item for item in austere["metadata"]["requires-dist"] if item["name"] == "playwright")
    assert "marker" not in requirement
    assert "browser" in austere["metadata"]["provides-extras"]


def test_code_review_skill_keeps_severity_rubric_and_gates():
    # The shipped code-review body is a governed instruction surface: these
    # tokens are the regression contract (see doc/prompt_governance.md), the
    # prose around them is not. Whitespace-normalized so ~76-char wrapping
    # cannot split a token.
    registry = SkillRegistry(builtin_root=builtin_skills_root())
    descriptor = registry.get("code-review")
    assert descriptor is not None
    normalized = " ".join(load_skill_body(descriptor).body.split())

    # Severity ladder: all four levels defined (not merely named), and the
    # report section orders by the same ladder.
    for level in ("critical", "major", "minor", "nit"):
        assert f"**{level}** —" in normalized, f"undefined severity level: {level}"
    assert "`critical` > `major` > `minor` > `nit`" in normalized

    # Rankable findings are gated on the change under review; pre-existing
    # problems route to an unranked trailing section.
    assert "introduced-by-change" in normalized
    assert "newly exposed" in normalized
    assert "Pre-existing observations" in normalized

    # critical and major each mandate a concrete failure scenario — exactly
    # twice, so extending or dropping the mandate is a deliberate act.
    assert normalized.count("A concrete failure scenario is mandatory") == 2
    # Unverified findings are capped below major.
    assert "caps at minor" in normalized

    # Verification targets the claimed failure, not only its premise.
    assert "not just the premise" in normalized

    # Report contract and report-only posture survive the rewrite.
    assert "`file:line`" in normalized
    assert "report-only" in normalized
    # Plan-mode carve-out: shell execution is denied there.
    assert "unavailable in plan mode" in normalized

    # Single voice: the pushback protocol is resident in the react delivery
    # prompt; the skill body must not restate it. Bind the token to the
    # resident text first so rewording there cannot silently turn the
    # negative guard into a tautology.
    assert "never because of tone" in " ".join(REACT_DELIVERY_PROMPT.split())
    assert "never because of tone" not in normalized


# --- loader --------------------------------------------------------------


def test_load_skill_body_strips_frontmatter_and_lists_resources(tmp_path):
    root = tmp_path / "skills"
    _write_skill(
        root,
        "demo",
        body="Step one.\nStep two.",
        extra={"reference.md": "ref", "scripts/run.py": "print('hi')"},
    )
    registry = SkillRegistry(global_roots=[root])
    loaded = load_skill_body(registry.get("demo"))

    assert loaded.body == "Step one.\nStep two."
    rels = sorted(r.relative_path for r in loaded.resources)
    # relative_path always uses forward slashes regardless of platform
    assert rels == ["reference.md", "scripts/run.py"]
    # absolute paths are real and SKILL.md is excluded.
    # Normalize to posix so the suffix check is cross-platform.
    assert all(Path(r.absolute_path).as_posix().endswith(r.relative_path) for r in loaded.resources)
    assert not any(r.relative_path == "SKILL.md" for r in loaded.resources)


def test_load_skill_body_raises_oserror_when_file_gone(tmp_path):
    # A cached descriptor can outlive its file; load_skill_body must raise OSError
    # (the type the /skill command catches to suggest /skill reload).
    root = tmp_path / "skills"
    _write_skill(root, "gone", description="vanishing")
    registry = SkillRegistry(global_roots=[root])
    descriptor = registry.get("gone")
    assert descriptor is not None

    (root / "gone" / "SKILL.md").unlink()
    with pytest.raises(OSError):
        load_skill_body(descriptor)


def test_load_skill_body_raises_unicode_error_on_non_utf8(tmp_path):
    # A cached descriptor can outlive a valid file; if SKILL.md is replaced with
    # non-UTF-8 bytes, load_skill_body must raise UnicodeDecodeError (also caught
    # by the /skill command).
    root = tmp_path / "skills"
    _write_skill(root, "binary", description="will turn binary")
    registry = SkillRegistry(global_roots=[root])
    descriptor = registry.get("binary")
    assert descriptor is not None

    (root / "binary" / "SKILL.md").write_bytes(b"\xff\xfe\x00\x01not utf-8")
    with pytest.raises(UnicodeDecodeError):
        load_skill_body(descriptor)


# --- skill tool ----------------------------------------------------------


def test_skill_tool_definition_is_safe_builtin(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "demo")
    provider = build_skill_provider(SkillRegistry(global_roots=[root]))

    definition = provider.list()[0]
    assert definition.name == "skill"
    assert definition.risk == RiskLevel.SAFE
    assert definition.category == ToolCategory.BUILTIN
    assert "Do not call this again" in definition.description
    assert "already available in the current context" in definition.description


@pytest.mark.asyncio
async def test_skill_tool_returns_body(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "demo", body="Follow these steps.")
    provider = build_skill_provider(SkillRegistry(global_roots=[root]))

    result = await provider.invoke("skill", {"name": "demo"})
    assert result.status == "ok"
    assert "Follow these steps." in result.text


@pytest.mark.asyncio
async def test_skill_tool_unknown_name_returns_hint(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "demo")
    provider = build_skill_provider(SkillRegistry(global_roots=[root]))

    result = await provider.invoke("skill", {"name": "missing"})
    assert result.status == "error"
    assert "Hint:" in result.text
    assert "demo" in result.text


@pytest.mark.asyncio
async def test_skill_tool_missing_cached_file_suggests_reload(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "gone")
    registry = SkillRegistry(global_roots=[root])
    assert registry.get("gone") is not None
    (root / "gone" / "SKILL.md").unlink()
    provider = build_skill_provider(registry)

    result = await provider.invoke("skill", {"name": "gone"})

    assert result.status == "error"
    assert "failed to read skill 'gone'" in result.text
    assert "Try /skill reload." in result.text


@pytest.mark.asyncio
async def test_skill_tool_non_utf8_cached_file_suggests_reload(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "binary")
    registry = SkillRegistry(global_roots=[root])
    assert registry.get("binary") is not None
    (root / "binary" / "SKILL.md").write_bytes(b"\xff\xfe\x00\x01not utf-8")
    provider = build_skill_provider(registry)

    result = await provider.invoke("skill", {"name": "binary"})

    assert result.status == "error"
    assert "failed to read skill 'binary'" in result.text
    assert "Try /skill reload." in result.text


# --- manifest instruction ------------------------------------------------


def test_skill_manifest_empty_returns_none():
    assert skill_manifest_instruction(()) is None


def test_reload_reflects_new_skill_in_manifest(tmp_path):
    # Mirrors runtime.reload_skills(): registry.reload() then rebuild the manifest.
    root = tmp_path / "skills"
    _write_skill(root, "one", description="first one")
    registry = SkillRegistry(global_roots=[root])

    before = skill_manifest_instruction(registry.descriptors())
    assert "one: first one" in before.content
    assert "two:" not in before.content

    _write_skill(root, "two", description="second two")
    registry.reload()
    after = skill_manifest_instruction(registry.descriptors())
    assert "two: second two" in after.content


def test_skill_manifest_lists_skills(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "code-review", description="review diffs")
    registry = SkillRegistry(global_roots=[root])

    source = skill_manifest_instruction(registry.descriptors())
    assert source is not None
    assert source.priority == 57
    assert "code-review: review diffs" in source.content
    assert "Do not call `skill` again" in source.content
    assert "already available in the current context" in source.content


@pytest.mark.asyncio
async def test_skill_manifest_injected_between_memory_and_safety(tmp_path):
    root = tmp_path / "skills"
    _write_skill(root, "demo", description="demo skill")
    registry = SkillRegistry(global_roots=[root])
    # Inject a memory stand-in at the real memory priority (56) so the test
    # actually verifies the sandwich: memory (56) < manifest (57) < safety (70).
    memory = static_instruction("memory", "MEMORY_MARKER", priority=56)
    bundle = resolve_instructions([memory, skill_manifest_instruction(registry.descriptors())])

    builder = AdaptiveHistoryBuilder(
        token_budget=10000,
        prompt_profile=react_profile(),
        instruction_layers=bundle.layers,
    )
    store = HistoryStore()
    store.append_message(llm_from_dict({"role": "user", "content": "hello"}))

    window = await builder.build(store, node_id="llm", run_id="run")
    system = llm_text(window.llm_messages[0])

    assert system.index("MEMORY_MARKER") < system.index("demo: demo skill")
    assert system.index("demo: demo skill") < system.index(REACT_SAFETY_PROMPT)
