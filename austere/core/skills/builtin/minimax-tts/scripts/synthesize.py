"""Save MiniMax WebSocket speech to a file without importing Austere."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import signal
import sys
import tempfile
from pathlib import Path

ENDPOINT = "wss://api.minimax.cn/ws/v1/t2a_v2"
DEFAULT_MODEL = "speech-2.8-turbo"
DEFAULT_VOICE = "Chinese (Mandarin)_Warm_Girl"
MODELS = tuple(f"speech-{version}-{quality}" for version in ("2.8", "2.6", "02", "01") for quality in ("hd", "turbo"))
EMOTIONS = ("happy", "sad", "angry", "fearful", "disgusted", "surprised", "calm", "fluent", "whisper")
LANGUAGES = (
    "Chinese Chinese,Yue English Arabic Russian Spanish French Portuguese German Turkish Dutch Ukrainian "
    "Vietnamese Indonesian Japanese Italian Korean Thai Polish Romanian Greek Czech Finnish Hindi Bulgarian "
    "Danish Hebrew Malay Persian Slovak Swedish Croatian Filipino Hungarian Norwegian Slovenian Catalan "
    "Nynorsk Tamil Afrikaans auto"
).split()
NUMERIC_METADATA = (
    "audio_length",
    "audio_sample_rate",
    "audio_size",
    "bitrate",
    "audio_channel",
    "invisible_character_ratio",
    "usage_characters",
    "usage_voice_count",
    "word_count",
)


class TtsError(Exception):
    """Only locally authored messages may cross the CLI error boundary."""

    def __init__(self, code, message, *, status_code=None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse may otherwise echo arbitrary input, including supplied secrets.
        raise TtsError("invalid_arguments", "Invalid arguments; use --help for supported options.")


def arguments(argv=None):
    parser = ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", help="Text to synthesize (1-9,999 characters).")
    source.add_argument("--text-file", type=Path, help="UTF-8 input file; text is sent without rewriting.")
    parser.add_argument("--output", required=True, type=Path, help="New audio path in an existing directory.")
    parser.add_argument("--voice-id", default=DEFAULT_VOICE, help=f"Existing voice ID (default: {DEFAULT_VOICE}).")
    parser.add_argument("--model", choices=MODELS, default=DEFAULT_MODEL, help=f"Default: {DEFAULT_MODEL}.")
    parser.add_argument("--speed", type=float, default=1, help="Speech speed: 0.5-2 (default: 1).")
    parser.add_argument("--vol", type=float, default=1, help="Volume: greater than 0, up to 10 (default: 1).")
    parser.add_argument("--pitch", type=int, default=0, help="voice_setting.pitch: -12 to 12 (default: 0).")
    parser.add_argument("--emotion", choices=EMOTIONS, help="Omit for automatic emotion; fluent/whisper need 2.6.")
    parser.add_argument("--language-boost", choices=LANGUAGES, help="Omit for the service default.")
    parser.add_argument("--modify-pitch", type=int, help="voice_modify.pitch: -100 (deep) to 100 (bright).")
    parser.add_argument("--intensity", type=int, help="voice_modify.intensity: -100 (strong) to 100 (soft).")
    parser.add_argument("--timbre", type=int, help="voice_modify.timbre: -100 (full) to 100 (crisp).")
    parser.add_argument("--sound-effects", choices=("spacious_echo", "auditorium_echo", "lofi_telephone", "robotic"))
    parser.add_argument("--format", choices=("mp3", "pcm", "flac"), default="mp3")
    parser.add_argument("--sample-rate", type=int, choices=(8000, 16000, 22050, 24000, 32000, 44100), default=32000)
    parser.add_argument(
        "--bitrate", type=int, choices=(32000, 64000, 128000, 256000), help="MP3 only; default: 128000."
    )
    parser.add_argument("--channel", type=int, choices=(1, 2), default=1)
    parser.add_argument("--timeout", type=float, default=300, help="Total work timeout in seconds (default: 300).")
    return parser.parse_args(argv)


def prepare(options):
    if options.text_file is not None:
        try:
            with options.text_file.expanduser().open(encoding="utf-8-sig") as source:
                text = source.read(10000)
        except (OSError, UnicodeError, ValueError):
            raise TtsError("invalid_input", "Cannot read the UTF-8 text file.") from None
    else:
        text = options.text
    if not text or not text.strip() or len(text) >= 10000:
        raise TtsError("invalid_input", "Text must be nonblank and contain fewer than 10,000 characters.")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise TtsError("invalid_input", "Text must be valid UTF-8.") from None
    if not options.voice_id.strip():
        raise TtsError("invalid_arguments", "voice-id must be nonblank.")
    for name, lower, upper in (
        ("speed", 0.5, 2),
        ("vol", 0, 10),
        ("pitch", -12, 12),
        ("modify_pitch", -100, 100),
        ("intensity", -100, 100),
        ("timbre", -100, 100),
    ):
        value = getattr(options, name)
        if value is not None and (not math.isfinite(value) or not lower <= value <= upper):
            raise TtsError("invalid_arguments", f"{name.replace('_', '-')} is outside its supported range.")
    if options.vol == 0 or not math.isfinite(options.timeout) or options.timeout <= 0:
        raise TtsError("invalid_arguments", "Volume and timeout must be finite and greater than zero.")
    if options.emotion in {"fluent", "whisper"} and options.model not in {"speech-2.6-hd", "speech-2.6-turbo"}:
        raise TtsError("invalid_arguments", "fluent and whisper require a speech-2.6 model.")
    if options.language_boost in {"Persian", "Filipino", "Tamil"} and options.model.startswith(
        ("speech-01-", "speech-02-")
    ):
        raise TtsError("invalid_arguments", "This language requires a speech-2.6 or speech-2.8 model.")
    if options.bitrate is not None and options.format != "mp3":
        raise TtsError("invalid_arguments", "bitrate applies only to MP3 output.")

    output = options.output.expanduser().absolute()
    if output.suffix.lower() != f".{options.format}":
        raise TtsError("invalid_output", "Output extension must match the requested audio format.")
    if os.path.lexists(output):
        raise TtsError("output_exists", "Output already exists; choose a new path.")
    if not output.parent.is_dir():
        raise TtsError("invalid_output", "Output directory must already exist.")

    voice = {"voice_id": options.voice_id, "speed": options.speed, "vol": options.vol, "pitch": options.pitch}
    if options.emotion:
        voice["emotion"] = options.emotion
    audio = {"format": options.format, "sample_rate": options.sample_rate, "channel": options.channel}
    if options.format == "mp3":
        audio["bitrate"] = options.bitrate if options.bitrate is not None else 128000
    payload = {"event": "task_start", "model": options.model, "voice_setting": voice, "audio_setting": audio}
    if options.language_boost:
        payload["language_boost"] = options.language_boost
    modify = {
        name: value
        for name, value in (
            ("pitch", options.modify_pitch),
            ("intensity", options.intensity),
            ("timbre", options.timbre),
            ("sound_effects", options.sound_effects),
        )
        if value is not None
    }
    if modify:
        payload["voice_modify"] = modify
    return text, output, payload


async def receive(websocket):
    try:
        raw = await websocket.recv()
        if not isinstance(raw, str):
            raise ValueError
        message = json.loads(raw)
        if not isinstance(message, dict):
            raise ValueError
    except (ValueError, UnicodeError):
        raise TtsError("invalid_response", "The service returned an invalid JSON message.") from None
    status = message.get("base_resp")
    if status is not None:
        if not isinstance(status, dict) or type(status.get("status_code")) is not int:
            raise TtsError("invalid_response", "The service returned an invalid status.")
        code = status["status_code"]
        if code != 0:
            raise TtsError("service_error", "MiniMax rejected the request.", status_code=code)
    if message.get("event") == "task_failed":
        raise TtsError("service_error", "MiniMax reported a failed synthesis task.")
    return message


async def expect(websocket, event):
    message = await receive(websocket)
    if message.get("event") != event:
        raise TtsError("invalid_response", "The service returned an unexpected handshake event.")


async def stream_audio(websocket, text, payload, destination):
    await expect(websocket, "connected_success")
    await websocket.send(json.dumps(payload, ensure_ascii=False))
    await expect(websocket, "task_started")
    await websocket.send(json.dumps({"event": "task_continue", "text": text}, ensure_ascii=False))
    # The server drains its synthesis queue before acknowledging task_finish.
    await websocket.send(json.dumps({"event": "task_finish"}))
    size = 0
    final = False
    metadata = {}
    while True:
        message = await receive(websocket)
        event = message.get("event")
        # Official audio examples omit event; accept those, but not unknown events.
        if event not in {None, "task_continued", "task_finished"}:
            raise TtsError("invalid_response", "The service returned an unexpected synthesis event.")
        data = message.get("data")
        if data is not None:
            if not isinstance(data, dict):
                raise TtsError("invalid_response", "The service returned invalid audio data.")
            audio = data.get("audio")
            if audio is not None:
                try:
                    if not isinstance(audio, str):
                        raise ValueError
                    chunk = bytes.fromhex(audio)
                except ValueError:
                    raise TtsError("invalid_response", "The service returned invalid hexadecimal audio.") from None
                destination.write(chunk)
                size += len(chunk)
        if "is_final" in message:
            if type(message["is_final"]) is not bool:
                raise TtsError("invalid_response", "The service returned an invalid completion flag.")
            final = final or message["is_final"]
        extra = message.get("extra_info")
        if isinstance(extra, dict):
            # Never forward arbitrary server strings or raw responses to logs/results.
            for name in NUMERIC_METADATA:
                value = extra.get(name)
                if type(value) in {int, float} and math.isfinite(value) and value >= 0:
                    metadata[name] = value
        if event == "task_finished":
            if not final or size == 0:
                raise TtsError("incomplete_audio", "The task ended without a complete, nonempty audio stream.")
            return size, metadata


async def synthesize(options):
    text, output, payload = prepare(options)
    key = os.environ.get("MINIMAX_API_KEY")
    if not key:
        raise TtsError("missing_api_key", "MINIMAX_API_KEY is not set in the execution environment.")
    try:
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed, InvalidHandshake
    except ImportError:
        raise TtsError(
            "missing_dependency", "Install Austere's declared websockets dependency in the loader environment."
        ) from None

    # WebSocket debug logs include Authorization headers. Keep this client silent.
    logger = logging.Logger("minimax-tts.transport", level=logging.CRITICAL)
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=".minimax-tts-", suffix=".part", dir=output.parent, delete=False
        ) as audio:
            temp_path = Path(audio.name)
            async with asyncio.timeout(options.timeout):
                async with connect(
                    ENDPOINT,
                    additional_headers={"Authorization": f"Bearer {key}"},
                    open_timeout=min(30, options.timeout),
                    close_timeout=5,
                    max_size=16 * 1024 * 1024,
                    logger=logger,
                ) as websocket:
                    size, metadata = await stream_audio(websocket, text, payload, audio)
            audio.flush()
            os.fsync(audio.fileno())
        # Atomic no-clobber publication, even if another process created output meanwhile.
        os.link(temp_path, output)
        return {
            "ok": True,
            "output": str(output),
            "model": options.model,
            "voice_id": options.voice_id,
            "format": options.format,
            "bytes_written": size,
            "extra_info": metadata,
        }
    except TimeoutError:
        raise TtsError("timeout", "Synthesis timed out; no automatic retry was made.") from None
    except ConnectionClosed:
        raise TtsError("connection_closed", "The connection closed before synthesis completed.") from None
    except InvalidHandshake:
        raise TtsError(
            "connection_failed", "WebSocket handshake failed; check authentication and connectivity."
        ) from None
    except FileExistsError:
        raise TtsError("output_exists", "Output already exists; choose a new path.") from None
    except OSError:
        raise TtsError("io_error", "Network or file I/O failed; check connectivity and output permissions.") from None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


async def run(options):
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    installed = False
    try:
        try:
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
            installed = True
        except (NotImplementedError, RuntimeError):
            pass
        return await synthesize(options)
    finally:
        if installed:
            loop.remove_signal_handler(signal.SIGTERM)


def main(argv=None):
    try:
        result = asyncio.run(run(arguments(argv)))
    except TtsError as exc:
        result = {"ok": False, "error": exc.code, "message": str(exc)}
        if exc.status_code is not None:
            result["status_code"] = exc.status_code
    except (KeyboardInterrupt, asyncio.CancelledError):
        result = {"ok": False, "error": "cancelled", "message": "Synthesis was cancelled."}
    except Exception:
        # Transport/proxy exceptions may embed request headers. Do not print them.
        result = {"ok": False, "error": "unexpected_error", "message": "Synthesis failed; no automatic retry was made."}
    print(json.dumps(result, ensure_ascii=False), file=sys.stdout if result["ok"] else sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
