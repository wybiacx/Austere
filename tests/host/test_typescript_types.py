"""TypeScript types stay in sync, pass strict checking, and drive a real host."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import typing

import pytest

from austere.host import protocol
from scripts import generate_host_protocol_ts as generator
from tests.helpers.host_process import REPO_ROOT

EXAMPLE = REPO_ROOT / "doc" / "host_example.ts"
TYPESCRIPT_PROJECT = REPO_ROOT / "tests" / "host" / "typescript"


def test_committed_protocol_ts_matches_the_generator():
    assert generator.OUTPUT.read_text(encoding="utf-8") == generator.render()
    assert generator.main(["--check"]) == 0


def test_protocol_ts_names_every_method_event_and_error():
    content = generator.render()
    for method in protocol.METHODS:
        assert f'"{method}": {{ params:' in content
    for event in protocol.EVENTS:
        assert f'"{event}": ' in content
    for reason, code in protocol.ERROR_CODES.items():
        assert f"  {reason}: {code}," in content


def test_typescript_preserves_deferred_field_qualifiers():
    class Params(typing.TypedDict, total=False):
        text: typing.Required[str]
        note: typing.NotRequired[str]

    rendered = generator._Renderer().interface(Params)
    assert "  text: string;" in rendered
    assert "  note?: string;" in rendered


@pytest.mark.skipif(os.name == "nt", reason="Node/TypeScript external verification runs on non-Windows hosts")
def test_protocol_and_example_pass_strict_typescript_check():
    node = shutil.which("node")
    assert node is not None, "Install Node.js to check the Host TypeScript example."
    tsc = TYPESCRIPT_PROJECT / "node_modules" / "typescript" / "bin" / "tsc"
    assert tsc.is_file(), "Install the pinned compiler with: npm ci --prefix tests/host/typescript"
    result = subprocess.run(
        [node, str(tsc), "--project", str(TYPESCRIPT_PROJECT / "tsconfig.json")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _node() -> tuple[str, list[str]]:
    """Node binary and the flags it needs to run .ts files by stripping types."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    output = subprocess.run([node, "--version"], capture_output=True, text=True, check=True).stdout
    major, minor = (int(part) for part in re.match(r"v(\d+)\.(\d+)", output).groups())
    if (major, minor) < (22, 6):
        pytest.skip(f"node {output.strip()} cannot strip TypeScript types")
    return node, ([] if (major, minor) >= (23, 6) else ["--experimental-strip-types"])


@pytest.mark.skipif(os.name == "nt", reason="Node/TypeScript external verification runs on non-Windows hosts")
def test_protocol_ts_loads_in_node():
    node, flags = _node()
    code = f"const m = await import({json.dumps(generator.OUTPUT.as_uri())}); console.log(m.PROTOCOL_VERSION);"
    result = subprocess.run(
        [node, *flags, "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(protocol.PROTOCOL_VERSION)


@pytest.mark.skipif(os.name == "nt", reason="Node/TypeScript external verification runs on non-Windows hosts")
def test_typescript_example_runs_a_turn_against_the_host(tmp_path):
    node, flags = _node()
    script = tmp_path / "llm_script.json"
    script.write_text(json.dumps({"responses": [{"text": "Hello from the scripted model"}]}), encoding="utf-8")
    env = {**os.environ, "DEEPSEEK_API_KEY": "test-key", "AUSTERE_HOST_HOME": str(tmp_path / "home")}
    result = subprocess.run(
        [node, *flags, str(EXAMPLE), sys.executable, "-m", "tests.helpers.host_fake_llm", str(script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "[session idle, model deepseek/" in result.stdout
    assert "Hello from the scripted model" in result.stdout
    assert "[turn completed/final_answer]" in result.stdout
    assert "[closed saved=true]" in result.stdout
