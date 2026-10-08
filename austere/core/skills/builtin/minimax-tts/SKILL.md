---
name: minimax-tts
description: Convert text to local audio files with MiniMax speech synthesis. Use for narration, voiceovers, reading text aloud to a file, or adjusting an existing voice's speed, pitch, emotion and sound. Does not create or clone voices, transcribe audio, or play audio live.
---

# MiniMax text to speech

Run `scripts/synthesize.py` through the available shell tool using the real script path and Python interpreter supplied by the skill loader. Resource URIs are for reading, not execution. The helper uses Austere's declared `websockets` dependency; it does not import Austere or install packages. If execution is unavailable, report that synthesis cannot run.

## Choose the voice and input

The defaults are **`Chinese (Mandarin)_Warm_Girl` (温暖少女)** and **`speech-2.8-turbo`**. Keep them unless the user requests another voice or model. For a voice description, read [references/voices.md](references/voices.md) and select a suitable existing voice; accept an exact user-provided voice ID, including an existing custom voice. This skill cannot create voices from descriptions or reference recordings.

Preserve the requested text. Use `--text-file` for documents or text containing shell metacharacters; prepare only the text the user wants spoken in a UTF-8 file. A request accepts 1–9,999 characters, including whitespace and punctuation. Blank or longer input fails before a network request. Do not truncate or automatically split it into multiple paid requests; explain the limit and agree on the text to synthesize.

Read the script's `--help` for available arguments and ranges. Map a requested style to a voice and appropriate parameters, without claiming an exact auditory match before listening:

- `--speed` (0.5–2), `--vol` (>0–10), and `--pitch` (-12–12) control `voice_setting`; defaults are 1, 1, and 0.
- `--emotion` is optional; omitting it lets the model infer emotion. `fluent` and `whisper` require a `speech-2.6` model. Do not silently switch an explicitly requested model to accommodate an incompatible emotion.
- `--modify-pitch`, `--intensity`, and `--timbre` are separate `voice_modify` effects (-100–100). Negative values make pitch deeper, intensity stronger, and timbre fuller; positive values make pitch brighter, intensity softer, and timbre crisper. Omit effects unless useful for the request.
- `--sound-effects` selects one effect: `spacious_echo`, `auditorium_echo`, `lofi_telephone`, or `robotic`.
- `--language-boost` selects a language or `auto`; omit it when unnecessary.

## Execute

The text-to-speech API rate limit is **20 requests per minute (RPM)**. Keep synthesis requests within this limit.

The process reads **`MINIMAX_API_KEY`** from its environment and sends the text to MiniMax. Never put the key in command arguments or print its value, length, prefix, suffix, or hash. Report only whether it is set. Do not read a credentials file or copy credentials into the workspace to bypass environment filtering.

Austere's default POSIX sandbox filters sensitive environment variables. When the environment instruction says secrets are filtered, use the normal execution tool approval flow for a concrete `sandbox=false` synthesis command, which inherits the host environment. In host mode, omit that parameter. With `--minimal-env`, the user must include `MINIMAX_API_KEY` in `--env-allow` (SDK: `env_allow`) at startup; switching to host does not undo a minimal environment. Preserve existing allowlist entries and runtime policy. If approval is denied or the key remains unavailable, stop and report the blocker. Do not change global shell filtering.

Choose a new output filename in an existing workspace directory. Default output is MP3, 32 kHz, 128 kbps, mono; `--format pcm` and `--format flac` are also supported. The file extension must match. PCM is raw audio; retain the selected sample rate and channel settings for the consumer. Bitrate applies only to MP3. No player or FFmpeg is required for generation.

Examples below use POSIX shell syntax. Substitute the loader's real paths and quote arguments for the current shell; use a text file instead of interpolating user text into shell source.

```bash
"<python>" "<script>" --text-file ./narration.txt --output ./narration.mp3
"<python>" "<script>" --text-file ./narration.txt --output ./soft-narration.mp3 --speed 0.9 --intensity 20
"<python>" "<script>" --text-file ./narration.txt --output ./custom.flac --format flac --voice-id "<existing-voice-id>"
```

`--timeout` defaults to 300 seconds for synthesis work; connection cleanup may take another 5 seconds. Give the outer shell tool at least 315 seconds, or run as a background command and retrieve its result with the existing tool. An outer hard kill can leave a `.minimax-tts-*.part` file; clean up only a verified scratch file from this invocation. The script handles cancellation and POSIX SIGTERM, closes the connection, and removes its temporary file. It never retries a paid request automatically.

## Deliver

Exit 0 and JSON `ok=true` mean a nonempty stream completed and the file was published without replacing existing output. Report its absolute path, model, voice and requested adjustments. Numeric `extra_info` values come from MiniMax; missing values remain unknown. The helper does not verify acoustic quality or decode audio, so do not claim listening or playback verification unless separately performed.

On failure, read the JSON error and optional `status_code`. Diagnose invalid parameters, authentication, network and output permissions from the stated error; do not dump the process environment, enable WebSocket debug logging, or print raw transport exceptions. Do not blindly repeat a request that may already have incurred charges. No voice cloning/design, live playback, subtitles, or automatic long-text batching is provided.

API contract: [WebSocket synthesis](https://platform.minimax.cn/docs/api-reference/speech-t2a-websocket), [usage guide](https://platform.minimax.cn/docs/guides/speech-t2a-websocket). Parameter and model compatibility was checked on 2026-10-08; consult these sources if the service rejects a formerly supported option.
