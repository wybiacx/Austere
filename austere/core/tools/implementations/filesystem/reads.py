from __future__ import annotations

import datetime
import logging
import os
import stat as stat_module

from austere.core.artifacts import Artifact
from austere.core.resources import ResourceCapability
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.filesystem.common import _json_result
from austere.core.tools.implementations.filesystem.paths import (
    _display_path_for_resource,
    _is_resource_uri,
    _resolve,
)
from austere.core.tools.implementations.filesystem.state import _state_var

_LOG = logging.getLogger(__name__)

_IMAGE_SNIFF_BYTES = 32
# Best-effort dimension parsing on the vision-disabled path reads only a
# prefix; JPEG SOFn markers can sit behind large EXIF blocks, so give the
# scan some room without pulling whole files into memory just for metadata.
_IMAGE_DIMENSION_SCAN_BYTES = 256 * 1024
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def read_file(file_path: str, offset: int = 0, limit: int = -1) -> str | ToolResult:
    """Read a text file with optional line-range pagination, returning cat -n style output.

    Image files (PNG/JPEG/GIF/WebP, detected by magic bytes) return the image
    itself when the runtime's vision gate is open, or a metadata description
    when it is closed.

    Args:
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
        offset: 1-based line number to start from. 0 means from the beginning.
        limit: Max lines to return. -1 means all lines.
    """
    if offset < 0:
        return "Error: offset must be >= 0"
    if offset == 0:
        offset = 1

    try:
        safe_path = _resolve(
            file_path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.READ_TEXT
        )
    except PermissionError as e:
        return f"Error: {e}"
    display_path = _display_path_for_resource(safe_path, file_path)

    # Resource URIs stay on the text path: ResourceCapability has no binary
    # read, so austere:// content is text by contract.
    if not _is_resource_uri(file_path):
        image_result = _maybe_read_image(safe_path, display_path, offset=offset, limit=limit)
        if image_result is not None:
            return image_result

    try:
        with open(safe_path, encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        return f"Error: file not found: {display_path}"
    except UnicodeDecodeError:
        return f"Error: cannot decode {display_path} as UTF-8; it may be a binary file"
    except Exception as e:
        return f"Error reading file: {e}"

    lines = content.splitlines()
    total_lines = len(lines)

    start = offset - 1
    if start >= total_lines:
        return f"Error: offset {offset} exceeds file length ({total_lines} lines)"

    end = total_lines if limit < 0 else min(start + limit, total_lines)
    selected = lines[start:end]
    width = len(str(end))

    formatted = []
    for i, line in enumerate(selected, start=start + 1):
        formatted.append(f"{i:>{width}}\t{line}")
    return "\n".join(formatted)


def _maybe_read_image(safe_path: str, display_path: str, *, offset: int, limit: int) -> str | ToolResult | None:
    """Image branch of read_file. Returns None for non-image files (and any
    sniff failure) so the caller falls through to the text path and its
    established error messages."""
    try:
        with open(safe_path, "rb") as f:
            header = f.read(_IMAGE_SNIFF_BYTES)
            mime_type = _sniff_image_mime(header)
            if mime_type is None:
                return None
            try:
                # One handle serves sniff, corroboration, dimensions, and
                # (gate open) the payload itself; text files never read past
                # the sniff.
                prefix = header + f.read(_IMAGE_DIMENSION_SCAN_BYTES - len(header))
                # GIF ("GIF87a"/"GIF89a") and WebP ("RIFF....WEBP") magics are
                # pure ASCII and can legitimately start a text document;
                # PNG/JPEG magics cannot begin valid UTF-8. For the ASCII
                # magics, require binary corroboration: if a generous prefix
                # still decodes as clean UTF-8, treat the file as text — a
                # real GIF/WebP payload fails that within its first
                # compressed bytes.
                if mime_type in ("image/gif", "image/webp") and _is_probably_text(prefix):
                    return None

                gate = _state_var.get().vision_capability
                if gate is None or not _gate_reports_open(gate):
                    try:
                        size_bytes = os.fstat(f.fileno()).st_size
                    except OSError:
                        size_bytes = None
                    dimensions = _image_dimensions(mime_type, prefix)
                    details = _image_details(mime_type, dimensions, size_bytes)
                    if gate is None:
                        # Structurally unwired (subagent runtimes, embedder
                        # opt-out): no configuration hint — no configuration
                        # can open this gate, and a subagent would relay the
                        # false advice to the parent and user.
                        hint = "Image content is not available in this runtime, so the image cannot be shown."
                    else:
                        # Phrased as something to RELAY: this text is read by
                        # the model, and an imperative "set ... in the
                        # settings file" reads as an instruction to edit an
                        # out-of-workspace file.
                        hint = (
                            "This model runtime has vision disabled, so the image cannot be shown. "
                            "If the active model supports images, tell the user they can enable it by setting "
                            '"capabilities": {"vision": true} on the model entry in the settings file.'
                        )
                    return f"Image file: {display_path} ({details}). {hint}"

                # Import here, not at module level: core/tools reaches into
                # core/llm only lazily (the executor and safety review do the
                # same) to keep the packages import-order independent.
                from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES

                data = prefix + f.read(max(MAX_IMAGE_ATTACHMENT_BYTES + 1 - len(prefix), 0))
            except OSError as e:
                # The magic bytes already identified an image: report the read
                # failure instead of falling through to the text path, which
                # would mislabel it "cannot decode as UTF-8".
                return f"Error reading file: {e}"
    except OSError:
        return None
    if len(data) > MAX_IMAGE_ATTACHMENT_BYTES:
        return f"Error: image file exceeds the {MAX_IMAGE_ATTACHMENT_BYTES} byte image attachment limit: {display_path}"

    dimensions = _image_dimensions(mime_type, data)
    details = _image_details(mime_type, dimensions, len(data))
    text = f"Read image file: {display_path} ({details})"
    if offset > 1 or limit != -1:
        text += ". Note: offset/limit do not apply to image content and were ignored"

    metadata = {"source": "read_file", "local_path": safe_path, "size_bytes": len(data)}
    display_image = {"mime_type": mime_type, "size_bytes": len(data)}
    if dimensions is not None:
        metadata["width"], metadata["height"] = dimensions
        display_image["width"], display_image["height"] = dimensions
    artifact = Artifact(
        name=os.path.basename(safe_path) or display_path,
        kind="image",
        mime_type=mime_type,
        content=data,
        metadata=metadata,
    )
    return ToolResult(
        status="ok",
        text=text,
        artifacts=[artifact],
        display_metadata={"image": display_image},
    )


# Whether this process already logged a probe-failure WARNING: a persistently
# broken gate fails on every image read, and a full traceback per read would
# flood a directory scan. First failure warns, repeats drop to debug — the
# same dedup discipline as attachment_resolution._WARNED_REFS.
_WARNED_PROBE_FAILURE = False


def _gate_reports_open(gate) -> bool:
    global _WARNED_PROBE_FAILURE
    try:
        # Fail-closed: a broken capability probe must never open the gate.
        return bool(gate())
    except Exception:
        # But never silently: a crashed probe is otherwise indistinguishable
        # from vision being configured off, and the configuration advice would
        # send the user in circles with zero diagnostics.
        level = logging.DEBUG if _WARNED_PROBE_FAILURE else logging.WARNING
        _WARNED_PROBE_FAILURE = True
        _LOG.log(level, "vision capability probe failed; treating vision as disabled", exc_info=True)
        return False


def _is_probably_text(prefix: bytes) -> bool:
    if b"\x00" in prefix:
        return False
    try:
        prefix.decode("utf-8")
    except UnicodeDecodeError as error:
        # The prefix may cut a multibyte sequence at the read boundary;
        # tolerate an invalid tail within the last three bytes (everything
        # before the error position already decoded cleanly).
        return error.start >= len(prefix) - 3
    return True


def _sniff_image_mime(header: bytes) -> str | None:
    if header.startswith(_PNG_MAGIC):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def _image_details(mime_type: str, dimensions: tuple[int, int] | None, size_bytes: int | None) -> str:
    parts = [mime_type]
    if dimensions is not None:
        parts.append(f"{dimensions[0]}x{dimensions[1]}")
    if size_bytes is not None:
        parts.append(f"{size_bytes} bytes")
    return ", ".join(parts)


def _image_dimensions(mime_type: str, data: bytes) -> tuple[int, int] | None:
    """Best-effort header parse; any failure yields None, never an error."""
    try:
        if mime_type == "image/png":
            return _png_dimensions(data)
        if mime_type == "image/jpeg":
            return _jpeg_dimensions(data)
        if mime_type == "image/gif":
            return _gif_dimensions(data)
        if mime_type == "image/webp":
            return _webp_dimensions(data)
    except Exception:
        return None
    return None


def _png_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def _gif_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 10:
        return None
    return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker == 0xFF:
            # Fill byte: any number of 0xFF may pad a marker (T.81 B.1.1.2).
            # Advance ONE byte so the next iteration re-reads FF+marker;
            # skipping two would land on the marker code itself and miss it.
            index += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD9:
            index += 2
            continue
        length = int.from_bytes(data[index + 2 : index + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return (
                int.from_bytes(data[index + 7 : index + 9], "big"),
                int.from_bytes(data[index + 5 : index + 7], "big"),
            )
        if length < 2:
            return None
        index += 2 + length
    return None


def _webp_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30:
        return None
    chunk = data[12:16]
    if chunk == b"VP8X":
        return (
            int.from_bytes(data[24:27], "little") + 1,
            int.from_bytes(data[27:30], "little") + 1,
        )
    if chunk == b"VP8 ":
        if data[23:26] != b"\x9d\x01\x2a":
            return None
        return (
            int.from_bytes(data[26:28], "little") & 0x3FFF,
            int.from_bytes(data[28:30], "little") & 0x3FFF,
        )
    if chunk == b"VP8L":
        if data[20] != 0x2F:
            return None
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def list_directory(path: str = ".", depth: int = 1) -> str:
    """List directory contents in a compact tree format.

    Args:
        path: Directory path. Defaults to current directory.
        depth: Directory tree depth to include. Defaults to 1, max 3.
    """
    if depth < 1 or depth > 3:
        return "Error: depth must be between 1 and 3"

    try:
        safe_path = _resolve(
            path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.LIST
        )
    except PermissionError as e:
        return f"Error: {e}"
    display_path = _display_path_for_resource(safe_path, path)

    if not os.path.isdir(safe_path):
        return f"Error: not a directory: {display_path}"

    return _format_directory_tree(safe_path, max_depth=depth, display_root=display_path)


def _format_directory_tree(path: str, max_depth: int, *, display_root: str | None = None) -> str:
    lines = [display_root or path]
    _append_tree_entries(path, lines, prefix="", max_depth=max_depth, current_depth=1)
    return "\n".join(lines)


def _append_tree_entries(root: str, lines: list[str], prefix: str, max_depth: int, current_depth: int) -> None:
    if current_depth > max_depth:
        return
    try:
        with os.scandir(root) as it:
            entries = sorted(
                it,
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
    except PermissionError:
        return

    for index, item in enumerate(entries):
        is_last = index == len(entries) - 1
        connector = "`-- " if is_last else "|-- "
        lines.append(f"{prefix}{connector}{_tree_name(item)}")
        if item.is_dir(follow_symlinks=False) and current_depth < max_depth:
            child_prefix = f"{prefix}{'    ' if is_last else '|   '}"
            _append_tree_entries(item.path, lines, child_prefix, max_depth, current_depth + 1)


def _tree_name(item) -> str:
    name = item.name
    if item.is_dir(follow_symlinks=False):
        return f"{name}/"
    if item.is_symlink():
        return f"{name}@"
    return name


def file_info(file_path: str) -> str:
    """Get detailed metadata about a file or directory.

    Args:
        file_path: Absolute path, workspace-relative path, or supported austere:// resource URI.
    """
    try:
        safe_path = _resolve(
            file_path, allow_readonly=True, require_in_scope=False, resource_capability=ResourceCapability.METADATA
        )
    except PermissionError as e:
        return f"Error: {e}"
    display_path = _display_path_for_resource(safe_path, file_path)

    try:
        st = os.stat(safe_path)
    except FileNotFoundError:
        return f"Error: not found: {display_path}"
    except Exception as e:
        return f"Error: {e}"

    mode = st.st_mode
    perms = stat_module.filemode(mode)[1:] if hasattr(stat_module, "filemode") else oct(mode)[-3:]
    return _json_result(
        {
            "path": display_path,
            "exists": True,
            "type": "dir" if stat_module.S_ISDIR(mode) else "file",
            "size": st.st_size,
            "permissions": perms,
            "modified": datetime.datetime.fromtimestamp(st.st_mtime, tz=datetime.UTC).isoformat(),
            "accessed": datetime.datetime.fromtimestamp(st.st_atime, tz=datetime.UTC).isoformat(),
            "inode": st.st_ino,
            "nlink": st.st_nlink,
        }
    )
