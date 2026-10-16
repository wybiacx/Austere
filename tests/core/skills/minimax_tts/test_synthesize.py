from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from austere.core.skills import SkillRegistry, builtin_skills_root, load_skill_body, render_skill_body
from scripts.check_platform_wheel import REQUIRED_DATA_FILES

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "austere/core/skills/builtin/minimax-tts/scripts/synthesize.py"
FAKE_KEY = "test-minimax-secret-do-not-log"


@pytest.fixture
def tts():
    spec = importlib.util.spec_from_file_location("minimax_tts", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def options(tts, tmp_path):
    return tts.arguments(["--text", "你好，世界。", "--output", str(tmp_path / "speech.mp3")])


def event(name, **kwargs):
    return {"event": name, "base_resp": {"status_code": 0}, **kwargs}


def successful_frames():
    return [
        event("connected_success"),
        event("task_started"),
        event("task_continued", data={"audio": b"first".hex()}),
        event("task_continued", data=None),
        {"data": {"audio": b"last".hex()}, "is_final": True, "extra_info": {"audio_length": 100, "word_count": 6}},
        event("task_finished", data={"audio": b"tail".hex()}),
    ]


class FakeSocket:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.sent = []
        self.received = 0
        self.closed = False
        self.on_send = None

    async def recv(self):
        frame = next(self.frames)
        self.received += 1
        if isinstance(frame, BaseException):
            raise frame
        if frame is None:
            await asyncio.Event().wait()
        return frame if isinstance(frame, str | bytes) else json.dumps(frame)

    async def send(self, raw):
        payload = json.loads(raw)
        # Fail if text/start/finish is sent before its prerequisite was received.
        required = 1 if payload["event"] == "task_start" else 2
        assert self.received >= required
        self.sent.append(payload)
        if self.on_send:
            self.on_send(payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True


@pytest.fixture
def transport(monkeypatch):
    from websockets.asyncio import client

    calls = []

    def install(frames):
        socket = FakeSocket(frames)

        def connect(endpoint, **kwargs):
            calls.append((endpoint, kwargs))
            return socket

        monkeypatch.setenv("MINIMAX_API_KEY", FAKE_KEY)
        monkeypatch.setattr(client, "connect", connect)
        return socket, calls

    return install


def test_skill_resources_and_wheel_contract():
    registry = SkillRegistry(builtin_root=builtin_skills_root())
    descriptor = registry.get("minimax-tts")
    assert descriptor is not None
    loaded = load_skill_body(descriptor)
    resources = {resource.relative_path for resource in loaded.resources}
    assert resources == {"scripts/synthesize.py", "references/voices.md"}
    rendered = render_skill_body(loaded)
    assert f"Execution path: {SCRIPT}" in rendered
    assert "austere://skills/minimax-tts/references/voices.md" in rendered
    assert f"Python interpreter: {sys.executable}" in rendered
    for resource in resources | {"SKILL.md"}:
        assert f"austere/core/skills/builtin/minimax-tts/{resource}" in REQUIRED_DATA_FILES
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = config["tool"]["setuptools"]["package-data"]["austere.core.skills"]
    included = {path for pattern in patterns for path in builtin_skills_root().parent.glob(pattern)}
    assert {descriptor.root_path / resource for resource in resources | {"SKILL.md"}} <= included
    assert "websockets>=17.2,<18" in config["project"]["dependencies"]
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    austere = next(package for package in locked["package"] if package["name"] == "austere")
    assert {"name": "websockets"} in austere["dependencies"]


def test_default_payload(tts, options):
    text, output, payload = tts.prepare(options)
    assert text == "你好，世界。"
    assert output.is_absolute()
    assert payload == {
        "event": "task_start",
        "model": "speech-2.8-turbo",
        "voice_setting": {"voice_id": "Chinese (Mandarin)_Warm_Girl", "speed": 1, "vol": 1, "pitch": 0},
        "audio_setting": {"format": "mp3", "sample_rate": 32000, "channel": 1, "bitrate": 128000},
    }


@pytest.mark.asyncio
async def test_real_websocket_transport(tts, options, monkeypatch):
    from websockets.asyncio.server import serve

    sent = []

    async def handle(websocket):
        await websocket.send(json.dumps(event("connected_success")))
        sent.append(json.loads(await websocket.recv()))
        await websocket.send(json.dumps(event("task_started")))
        sent.append(json.loads(await websocket.recv()))
        sent.append(json.loads(await websocket.recv()))
        for frame in successful_frames()[2:]:
            await websocket.send(json.dumps(frame))

    monkeypatch.setenv("MINIMAX_API_KEY", FAKE_KEY)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    async with asyncio.timeout(10), serve(handle, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(tts, "ENDPOINT", f"ws://127.0.0.1:{port}/tts")
        result = await tts.synthesize(options)

    assert result["ok"] is True
    assert Path(options.output).read_bytes() == b"firstlasttail"
    assert [payload["event"] for payload in sent] == ["task_start", "task_continue", "task_finish"]
    assert sent[1]["text"] == options.text


def test_custom_voice_controls_and_utf8_file(tts, tmp_path):
    source = tmp_path / "input.txt"
    source.write_text("故事\n保留 $(literal) 与 `文本`。", encoding="utf-8-sig")
    options = tts.arguments(
        [
            "--text-file",
            str(source),
            "--output",
            str(tmp_path / "voice.flac"),
            "--voice-id",
            "existing-custom-voice",
            "--model",
            "speech-2.6-hd",
            "--emotion",
            "whisper",
            "--speed",
            "0.9",
            "--vol",
            "2",
            "--pitch",
            "-3",
            "--modify-pitch",
            "-20",
            "--intensity",
            "30",
            "--timbre",
            "10",
            "--sound-effects",
            "spacious_echo",
            "--language-boost",
            "Chinese",
            "--format",
            "flac",
            "--sample-rate",
            "44100",
            "--channel",
            "2",
        ]
    )
    text, _, payload = tts.prepare(options)
    assert text == "故事\n保留 $(literal) 与 `文本`。"
    assert payload["voice_setting"] == {
        "voice_id": "existing-custom-voice",
        "speed": 0.9,
        "vol": 2,
        "pitch": -3,
        "emotion": "whisper",
    }
    assert payload["voice_modify"] == {"pitch": -20, "intensity": 30, "timbre": 10, "sound_effects": "spacious_echo"}
    assert payload["audio_setting"] == {"format": "flac", "sample_rate": 44100, "channel": 2}
    assert payload["language_boost"] == "Chinese"


@pytest.mark.parametrize(
    "text", ["", " \n\t", "字" * 10000, "\ud800"], ids=["empty", "whitespace", "too-long", "surrogate"]
)
def test_invalid_text(tts, options, text):
    options.text = text
    with pytest.raises(tts.TtsError, match="Text must"):
        tts.prepare(options)


def test_text_length_boundary_and_pcm(tts, options):
    options.text = "字" * 9999
    options.format = "pcm"
    options.output = options.output.with_suffix(".pcm")
    text, _, payload = tts.prepare(options)
    assert len(text) == 9999
    assert "bitrate" not in payload["audio_setting"]


@pytest.mark.parametrize("content", [None, b"\xff\xfe", b"a" * 10000])
def test_bad_text_file(tts, options, tmp_path, content):
    options.text_file = tmp_path / "input.txt"
    if content is not None:
        options.text_file.write_bytes(content)
    with pytest.raises(tts.TtsError):
        tts.prepare(options)


@pytest.mark.parametrize(
    "changes",
    [
        {"voice_id": " "},
        {"speed": 0.49},
        {"speed": float("nan")},
        {"vol": 0},
        {"vol": 10.1},
        {"pitch": 13},
        {"modify_pitch": -101},
        {"intensity": 101},
        {"timbre": -101},
        {"timeout": 0},
        {"timeout": float("inf")},
        {"emotion": "whisper"},
        {"emotion": "fluent"},
        {"model": "speech-02-hd", "language_boost": "Tamil"},
        {"format": "flac", "bitrate": 128000},
    ],
)
def test_invalid_parameters(tts, options, changes):
    for key, value in changes.items():
        setattr(options, key, value)
    with pytest.raises(tts.TtsError):
        tts.prepare(options)


@pytest.mark.parametrize(
    "extra", [["--model", "unknown"], ["--sample-rate", "1"], ["--channel", "3"], ["--pitch", "0.5"]]
)
def test_invalid_cli_enums_and_types(tts, tmp_path, extra):
    with pytest.raises(tts.TtsError):
        tts.arguments(["--text", "test", "--output", str(tmp_path / "a.mp3"), *extra])


def test_cli_sources_are_mutually_exclusive(tts):
    with pytest.raises(tts.TtsError):
        tts.arguments(["--text", "hi", "--text-file", "input.txt", "--output", "a.mp3"])


@pytest.mark.asyncio
async def test_stream_preserves_last_chunk_and_closes(tts, options, transport):
    socket, calls = transport(successful_frames())
    expected_payload = tts.prepare(options)[2]
    result = await tts.synthesize(options)
    assert options.output.read_bytes() == b"firstlasttail"
    assert result["bytes_written"] == 13
    assert result["extra_info"] == {"audio_length": 100, "word_count": 6}
    assert socket.closed
    assert [message["event"] for message in socket.sent] == ["task_start", "task_continue", "task_finish"]
    assert socket.sent[0] == expected_payload
    assert socket.sent[1]["text"] == options.text
    assert len(calls) == 1
    endpoint, kwargs = calls[0]
    assert endpoint == "wss://api.minimax.cn/ws/v1/t2a_v2"
    assert kwargs["additional_headers"] == {"Authorization": f"Bearer {FAKE_KEY}"}
    assert not kwargs["logger"].isEnabledFor(logging.DEBUG)
    assert not kwargs["logger"].propagate
    assert not list(options.output.parent.glob("*.part"))


@pytest.mark.asyncio
async def test_missing_key_does_not_connect(tts, options, transport, monkeypatch):
    _, calls = transport(successful_frames())
    monkeypatch.delenv("MINIMAX_API_KEY")
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert error.value.code == "missing_api_key"
    assert calls == []
    assert list(options.output.parent.iterdir()) == []


@pytest.mark.asyncio
async def test_existing_output_prevents_network(tts, options, transport):
    _, calls = transport(successful_frames())
    options.output.write_bytes(b"user file")
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert error.value.code == "output_exists"
    assert options.output.read_bytes() == b"user file"
    assert calls == []


def test_output_extension_directory_and_dangling_symlink(tts, options, tmp_path, create_symlink):
    options.output = tmp_path / "audio.wav"
    with pytest.raises(tts.TtsError):
        tts.prepare(options)
    options.output = tmp_path / "missing" / "audio.mp3"
    with pytest.raises(tts.TtsError):
        tts.prepare(options)
    options.output = tmp_path / "link.mp3"
    create_symlink(options.output, tmp_path / "absent")
    with pytest.raises(tts.TtsError) as error:
        tts.prepare(options)
    assert error.value.code == "output_exists"


@pytest.mark.asyncio
async def test_publication_race_never_overwrites(tts, options, transport):
    socket, _ = transport(successful_frames())
    socket.on_send = lambda _: options.output.write_bytes(b"concurrent user file")
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert error.value.code == "output_exists"
    assert options.output.read_bytes() == b"concurrent user file"
    assert socket.closed
    assert list(options.output.parent.iterdir()) == [options.output]


@pytest.mark.parametrize(
    "bad_frame",
    [
        "not json",
        "[]",
        b"binary frame",
        {"base_resp": "invalid"},
        {"base_resp": {"status_code": "0"}},
        {"event": "unexpected"},
        {"data": "wrong"},
        {"data": {"audio": "not hex"}},
        {"data": {"audio": 5}},
        {"is_final": "true"},
        event("task_finished"),
        {"event": "task_failed", "base_resp": {"status_code": 1002, "status_msg": FAKE_KEY}},
        {"base_resp": {"status_code": 1004, "status_msg": FAKE_KEY}},
    ],
)
@pytest.mark.asyncio
async def test_bad_responses_discard_partial_audio(tts, options, transport, bad_frame):
    frames = successful_frames()[:3] + [bad_frame]
    socket, calls = transport(frames)
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert FAKE_KEY not in str(error.value)
    assert socket.closed
    assert len(calls) == 1
    assert list(options.output.parent.iterdir()) == []


@pytest.mark.asyncio
async def test_empty_completed_stream_is_not_success(tts, options, transport):
    transport([event("connected_success"), event("task_started"), {"is_final": True}, event("task_finished")])
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert error.value.code == "incomplete_audio"
    assert not options.output.exists()


@pytest.mark.asyncio
async def test_handshake_failure(tts, options, transport):
    socket, _ = transport([event("task_started")])
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert error.value.code == "invalid_response"
    assert socket.sent == []
    assert socket.closed


@pytest.mark.asyncio
async def test_timeout_after_audio_closes_and_cleans(tts, options, transport):
    socket, calls = transport(successful_frames()[:3] + [None])
    options.timeout = 0.01
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert error.value.code == "timeout"
    assert socket.closed
    assert len(calls) == 1
    assert list(options.output.parent.iterdir()) == []


@pytest.mark.asyncio
async def test_cancellation_after_audio_closes_and_cleans(tts, options, transport):
    socket, _ = transport(successful_frames()[:3] + [asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await tts.synthesize(options)
    assert socket.closed
    assert list(options.output.parent.iterdir()) == []


@pytest.mark.asyncio
async def test_premature_normal_close_is_failure(tts, options, transport):
    from websockets.exceptions import ConnectionClosedOK
    from websockets.frames import Close

    socket, _ = transport(successful_frames()[:5] + [ConnectionClosedOK(Close(1000, ""), Close(1000, ""), True)])
    with pytest.raises(tts.TtsError) as error:
        await tts.synthesize(options)
    assert error.value.code == "connection_closed"
    assert socket.closed
    assert list(options.output.parent.iterdir()) == []


@pytest.mark.parametrize("failure", [RuntimeError(FAKE_KEY), OSError(FAKE_KEY)])
def test_cli_never_prints_transport_errors_or_secret(tts, options, transport, capsys, failure):
    socket, _ = transport(successful_frames()[:3] + [failure])
    assert tts.main(["--text", "test", "--output", str(options.output)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    result = json.loads(captured.err)
    assert not result["ok"]
    assert FAKE_KEY not in captured.err
    assert "Traceback" not in captured.err
    assert socket.closed
    assert list(options.output.parent.iterdir()) == []


def test_service_status_is_reported_without_raw_message(tts, options, transport, capsys):
    transport([{"event": "task_failed", "base_resp": {"status_code": 1004, "status_msg": FAKE_KEY}}])
    assert tts.main(["--text", "test", "--output", str(options.output)]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.err)["status_code"] == 1004
    assert FAKE_KEY not in captured.err


def test_cli_success_only_returns_safe_metadata(tts, options, transport, capsys):
    frames = successful_frames()
    frames[-1]["extra_info"] = {"audio_length": FAKE_KEY, "audio_size": 13, "unexpected": FAKE_KEY}
    transport(frames)
    assert tts.main(["--text", "test", "--output", str(options.output)]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert captured.err == ""
    assert result["ok"]
    assert result["output"] == str(options.output)
    assert result["model"] == "speech-2.8-turbo"
    assert result["voice_id"] == "Chinese (Mandarin)_Warm_Girl"
    assert result["extra_info"]["audio_size"] == 13
    assert FAKE_KEY not in captured.out


def test_standalone_help_and_missing_key(tmp_path):
    env = {key: value for key, value in os.environ.items() if key != "MINIMAX_API_KEY"}
    help_result = subprocess.run([sys.executable, "-I", str(SCRIPT), "--help"], capture_output=True, text=True, env=env)
    assert help_result.returncode == 0
    assert "Chinese (Mandarin)_Warm_Girl" in " ".join(help_result.stdout.split())
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--text", "hello", "--output", str(tmp_path / "out.mp3")],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"] == "missing_api_key"
    assert list(tmp_path.iterdir()) == []
