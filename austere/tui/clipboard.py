"""OS clipboard reading for attachments and plain-text writing for chat selections.

Synchronous, zero-dependency, platform-dispatched. Callers wrap
``read_clipboard()`` in ``asyncio.to_thread`` — every backend shells out to an
OS utility (osascript / wl-paste / xclip / powershell) with a short timeout and
degrades to an empty result on any failure; this module never raises.

Priority is uniform across platforms: image bitmap > file reference > text.
Bitmaps are always requested as PNG, so ``ClipboardContent.mime_type`` is
``image/png`` whenever ``kind == "image"``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlparse

from austere.tui import messages

_SUBPROCESS_TIMEOUT_SECONDS = 5.0

ClipboardKind = Literal["image", "file", "text", "empty"]
ClipboardWriteResult = Literal["ok", "unavailable", "remote"]

_WRITE_WINDOWS_TEXT = (
    "$ErrorActionPreference = 'Stop'; "
    "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "Add-Type -AssemblyName System.Windows.Forms; "
    "[System.Windows.Forms.Clipboard]::SetText([Console]::In.ReadToEnd())"
)


def write_clipboard(text: str) -> ClipboardWriteResult:
    """Write literal UTF-8 text locally; never interpolate it into a command."""
    if any(os.environ.get(key) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return "remote"
    if not text:
        return "unavailable"
    try:
        if sys.platform == "darwin":
            ok = _write_text(["pbcopy"], text, utf8_locale=True)
        elif sys.platform in ("win32", "cygwin"):
            ok = _write_windows_text("powershell", text)
        elif sys.platform.startswith("linux"):
            if _is_wsl() and _write_windows_text("powershell.exe", text):
                return "ok"
            if os.environ.get("WAYLAND_DISPLAY") and _write_text(
                ["wl-copy", "--type", "text/plain;charset=utf-8"], text
            ):
                return "ok"
            ok = _write_text(["xclip", "-selection", "clipboard", "-in"], text)
        else:
            ok = False
        return "ok" if ok else "unavailable"
    except Exception:
        return "unavailable"


def _write_windows_text(executable: str, text: str) -> bool:
    return _write_text([executable, "-NoProfile", "-NonInteractive", "-STA", "-Command", _WRITE_WINDOWS_TEXT], text)


def _write_text(args: list[str], text: str, *, utf8_locale: bool = False) -> bool:
    try:
        completed = subprocess.run(
            args,
            input=text.encode("utf-8"),
            # X11/Wayland clipboard owners may fork and keep inherited output
            # handles open. Capturing pipes would wait for that owner to exit.
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            env={**os.environ, "LC_ALL": "en_US.UTF-8"} if utf8_locale else None,
        )
        return completed.returncode == 0
    except Exception:
        return False


def empty_clipboard_hint() -> str:
    """空剪贴板提示。不做模块级常量：那会把 locale 固化在 import 期，
    D12 的来源接线一落地就失效。"""
    return messages.text("controls.input.clipboard_empty")


@dataclass(frozen=True)
class ClipboardContent:
    kind: ClipboardKind
    data: bytes | None = None  # kind == "image"
    mime_type: str = ""  # image/png for bitmaps
    path: str = ""  # kind == "file"
    text: str = ""  # kind == "text"


_EMPTY = ClipboardContent(kind="empty")


def read_clipboard() -> ClipboardContent:
    """Read the OS clipboard, preferring an image, then a file, then text."""
    try:
        if sys.platform == "darwin":
            return _read_macos()
        if sys.platform.startswith("linux"):
            # Under WSL, Python is a Linux process, so this branch runs — but the
            # real clipboard lives on the Windows side. Go through Windows interop
            # (powershell.exe) first; only fall back to the native Linux path
            # (WSLg xclip/wl-paste) when interop yields nothing.
            if _is_wsl():
                content = _read_wsl()
                if content.kind != "empty":
                    return content
            return _read_linux()
        if sys.platform in ("win32", "cygwin"):
            return _read_windows()
    except Exception:
        pass
    return _EMPTY


def _is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as handle:
            return "microsoft" in handle.read().lower()
    except OSError:
        return False


def _run(args: list[str]) -> bytes | None:
    """Run a clipboard utility; None on any failure (missing binary, timeout, rc≠0)."""
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


# ── macOS ────────────────────────────────────────────────────────────────────


def _read_macos() -> ClipboardContent:
    image = _macos_png_data()
    if image is not None:
        return ClipboardContent(kind="image", data=image, mime_type="image/png")
    path = _macos_file_url_path()
    # AppleScript happily coerces a plain-text clipboard to «class furl»,
    # producing a bogus path — only trust it when the file actually exists.
    if path and Path(path).is_file():
        return ClipboardContent(kind="file", path=path)
    text = _run(["pbpaste"])
    if text:
        decoded = text.decode("utf-8", errors="replace")
        if decoded:
            return ClipboardContent(kind="text", text=decoded)
    return _EMPTY


def _macos_png_data() -> bytes | None:
    out = _run(["osascript", "-e", "the clipboard as «class PNGf»"])
    if out is None:
        return None
    return _parse_applescript_hex_data(out.decode("utf-8", errors="replace"))


def _parse_applescript_hex_data(raw: str) -> bytes | None:
    # osascript prints binary clipboard data as `«data PNGf89504E47...»`.
    raw = raw.strip()
    start = raw.find("«data ")
    if start < 0:
        return None
    end = raw.find("»", start)
    if end < 0:
        return None
    payload = raw[start + len("«data ") : end].strip()
    # Drop the 4-char type code (PNGf) before the hex body.
    hex_body = payload[4:] if len(payload) > 4 else ""
    if not hex_body:
        return None
    try:
        return bytes.fromhex(hex_body)
    except ValueError:
        return None


def _macos_file_url_path() -> str:
    out = _run(["osascript", "-e", "POSIX path of (the clipboard as «class furl»)"])
    if out is None:
        return ""
    return out.decode("utf-8", errors="replace").strip()


# ── Linux ────────────────────────────────────────────────────────────────────


def _read_linux() -> ClipboardContent:
    if os.environ.get("WAYLAND_DISPLAY"):
        content = _read_wayland()
        if content.kind != "empty":
            return content
    return _read_x11()


def _read_wayland() -> ClipboardContent:
    types_out = _run(["wl-paste", "--list-types"])
    if types_out is None:
        return _EMPTY
    types = types_out.decode("utf-8", errors="replace").split()
    if "image/png" in types:
        data = _run(["wl-paste", "--type", "image/png"])
        if data:
            return ClipboardContent(kind="image", data=data, mime_type="image/png")
    if "text/uri-list" in types:
        uris = _run(["wl-paste", "--type", "text/uri-list"])
        path = _first_file_uri_path(uris)
        if path:
            return ClipboardContent(kind="file", path=path)
    text = _run(["wl-paste", "--no-newline", "--type", "text/plain"])
    if text:
        decoded = text.decode("utf-8", errors="replace")
        if decoded:
            return ClipboardContent(kind="text", text=decoded)
    return _EMPTY


def _read_x11() -> ClipboardContent:
    targets_out = _run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
    if targets_out is None:
        return _EMPTY
    targets = targets_out.decode("utf-8", errors="replace").split()
    if "image/png" in targets:
        data = _run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"])
        if data:
            return ClipboardContent(kind="image", data=data, mime_type="image/png")
    if "text/uri-list" in targets:
        uris = _run(["xclip", "-selection", "clipboard", "-t", "text/uri-list", "-o"])
        path = _first_file_uri_path(uris)
        if path:
            return ClipboardContent(kind="file", path=path)
    text = _run(["xclip", "-selection", "clipboard", "-o"])
    if text:
        decoded = text.decode("utf-8", errors="replace")
        if decoded:
            return ClipboardContent(kind="text", text=decoded)
    return _EMPTY


def _first_file_uri_path(uris: bytes | None) -> str:
    if not uris:
        return ""
    for line in uris.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("file://"):
            parsed = urlparse(line)
            return unquote(parsed.path)
        return line
    return ""


# ── Windows ──────────────────────────────────────────────────────────────────

# One roundtrip: save a bitmap to $out (prints IMAGE), else print the first
# dropped file (FILE:<path>), else print text (TEXT:<text>). $out is prepended
# per call (see _powershell_script) — an env var would not survive the WSL→
# Windows interop boundary, but a script literal always does.
# Windows PowerShell redirects stdout in the system OEM codepage (e.g. cp936 on
# Chinese Windows) by default — force UTF-8 so non-ASCII paths/text survive the
# UTF-8 decode on the Python side. Best-effort: consoleless hosts may reject the
# setter, and a garbled fallback beats a crashed read.
_WINDOWS_SCRIPT_BODY = """
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms | Out-Null

function Test-ClipboardImageFile {
    return (Test-Path -LiteralPath $out -PathType Leaf) -and ((Get-Item -LiteralPath $out).Length -gt 0)
}

function Save-ClipboardPngBytes($value) {
    try {
        if ($value -is [byte[]]) {
            [System.IO.File]::WriteAllBytes($out, $value)
        } elseif ($value -is [System.IO.MemoryStream]) {
            [System.IO.File]::WriteAllBytes($out, $value.ToArray())
        } elseif ($value -is [System.IO.Stream]) {
            if ($value.CanSeek) { $value.Position = 0 }
            $target = [System.IO.File]::Open($out, [System.IO.FileMode]::Create)
            try { $value.CopyTo($target) } finally { $target.Dispose() }
        } else {
            return $false
        }
        return Test-ClipboardImageFile
    } catch {
        Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue
        return $false
    }
}

function Save-ClipboardDrawingImage($value) {
    try {
        if ($value -eq $null) { return $false }
        $value.Save($out, [System.Drawing.Imaging.ImageFormat]::Png)
        return Test-ClipboardImageFile
    } catch {
        Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue
        return $false
    }
}

function Save-ClipboardWpfImage {
    try {
        Add-Type -AssemblyName PresentationCore | Out-Null
        $source = [System.Windows.Clipboard]::GetImage()
        if ($source -eq $null) { return $false }
        $encoder = New-Object System.Windows.Media.Imaging.PngBitmapEncoder
        $encoder.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($source))
        $target = [System.IO.File]::Open($out, [System.IO.FileMode]::Create)
        try { $encoder.Save($target) } finally { $target.Dispose() }
        return Test-ClipboardImageFile
    } catch {
        Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue
        return $false
    }
}

$dataObject = $null
try { $dataObject = [System.Windows.Forms.Clipboard]::GetDataObject() } catch {}
if ($dataObject -ne $null) {
    try {
        if ($dataObject.GetDataPresent('PNG')) {
            $pngData = $dataObject.GetData('PNG')
            if (Save-ClipboardPngBytes $pngData) {
                Write-Output 'IMAGE'
                exit 0
            }
        }
    } catch {}
    foreach ($format in @('System.Drawing.Bitmap', 'Bitmap')) {
        try {
            if ($dataObject.GetDataPresent($format)) {
                $drawingImage = $dataObject.GetData($format)
                if (Save-ClipboardDrawingImage $drawingImage) {
                    Write-Output 'IMAGE'
                    exit 0
                }
            }
        } catch {}
    }
}
$img = $null
try { $img = [System.Windows.Forms.Clipboard]::GetImage() } catch {}
if (Save-ClipboardDrawingImage $img) {
    Write-Output 'IMAGE'
    exit 0
}
if (Save-ClipboardWpfImage) {
    Write-Output 'IMAGE'
    exit 0
}
$files = $null
try { $files = [System.Windows.Forms.Clipboard]::GetFileDropList() } catch {}
if ($files -ne $null -and $files.Count -gt 0) {
    Write-Output ('FILE:' + $files[0])
    exit 0
}
$text = $null
try { $text = [System.Windows.Forms.Clipboard]::GetText() } catch {}
if ($text) {
    Write-Output ('TEXT:' + $text)
    exit 0
}
Write-Output 'EMPTY'
"""


def _powershell_script(win_out_path: str) -> str:
    # Bake the output path in as a single-quoted PowerShell literal ('' escapes
    # a quote) so it needs no env var — required for the WSL interop path.
    literal = win_out_path.replace("'", "''")
    return f"$out = '{literal}'\n{_WINDOWS_SCRIPT_BODY}"


def _read_windows() -> ClipboardContent:
    return _read_powershell_clipboard(["powershell", "-NoProfile", "-STA", "-Command"])


def _read_wsl() -> ClipboardContent:
    # Reach the real Windows clipboard from WSL via interop. The temp PNG lives
    # on the Linux side (Python reads it there); PowerShell writes it through the
    # Windows-visible path, and a dropped-file path is translated back to a
    # Linux path so the attachment pipeline can open it.
    return _read_powershell_clipboard(
        ["powershell.exe", "-NoProfile", "-STA", "-Command"],
        out_to_windows=lambda linux_path: _wslpath("-w", linux_path),
        file_to_local=lambda windows_path: _wslpath("-u", windows_path),
    )


def _read_powershell_clipboard(
    command_prefix: list[str],
    *,
    out_to_windows=lambda path: path,
    file_to_local=lambda path: path,
) -> ClipboardContent:
    # The temp PNG is internal to this call: written by PowerShell, read and
    # deleted before returning — it never enters the attachment lifecycle.
    fd, temp_path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        win_out = out_to_windows(temp_path)
        if not win_out:
            return _EMPTY
        try:
            completed = subprocess.run(
                [*command_prefix, _powershell_script(win_out)],
                capture_output=True,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
        except Exception:
            return _EMPTY
        if completed.returncode != 0:
            return _EMPTY
        out = completed.stdout.decode("utf-8", errors="replace").strip()
        if out == "IMAGE":
            try:
                data = Path(temp_path).read_bytes()
            except OSError:
                return _EMPTY
            if data:
                return ClipboardContent(kind="image", data=data, mime_type="image/png")
            return _EMPTY
        if out.startswith("FILE:"):
            win_path = out[len("FILE:") :].strip()
            local = file_to_local(win_path) if win_path else ""
            if local:
                return ClipboardContent(kind="file", path=local)
            return _EMPTY
        if out.startswith("TEXT:"):
            text = out[len("TEXT:") :]
            if text:
                return ClipboardContent(kind="text", text=text)
        return _EMPTY
    finally:
        _unlink_quietly(temp_path)


def _wslpath(flag: str, value: str) -> str:
    out = _run(["wslpath", flag, value])
    if out is None:
        return ""
    return out.decode("utf-8", errors="replace").strip()


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
