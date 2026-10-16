from __future__ import annotations

from austere.core.tools.contracts.result import FilesystemEffectKind
from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.implementations.filesystem import writes as filesystem_writes
from austere.core.tools.implementations.filesystem.replace import _MAX_PERSISTED_DIFF_CHARS
from austere.core.tools.implementations.filesystem.state import configure
from austere.core.tools.implementations.filesystem.writes import (
    preflight_update,
    preflight_write,
    preview_update,
    preview_write,
    update_file,
    write_file,
)


def _use_host_workspace(tmp_path) -> None:
    configure(mode="host", workspace=[str(tmp_path)])


def test_write_file_writes_absolute_path_and_reports_chars(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"

    result = write_file(str(target), "hé\n")

    assert target.read_text(encoding="utf-8") == "hé\n"
    assert "Successfully wrote 3 chars" in result.text


def test_write_file_resolves_relative_plain_paths_against_workspace(tmp_path):
    _use_host_workspace(tmp_path)

    result = write_file("note.txt", "hello\n")

    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "hello\n"
    assert "Successfully wrote 6 chars" in result.text


def test_write_file_preserves_explicit_line_endings(tmp_path):
    _use_host_workspace(tmp_path)
    lf_target = tmp_path / "lf.txt"
    crlf_target = tmp_path / "crlf.txt"

    write_file(str(lf_target), "hello\nworld\n")
    write_file(str(crlf_target), "hello\r\nworld\r\n")

    assert lf_target.read_bytes() == b"hello\nworld\n"
    assert crlf_target.read_bytes() == b"hello\r\nworld\r\n"


def test_write_file_caps_persisted_overwrite_diff(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "large.txt"
    target.write_text("x" * (_MAX_PERSISTED_DIFF_CHARS * 2), encoding="utf-8")

    result = write_file(str(target), "small\n")

    assert target.read_text(encoding="utf-8") == "small\n"
    assert len(result.display_diff) == _MAX_PERSISTED_DIFF_CHARS
    assert result.display_diff.endswith(f"... [diff truncated to {_MAX_PERSISTED_DIFF_CHARS} chars]")
    assert result.full_display_diff.endswith("+small")
    assert len(result.full_display_diff) > _MAX_PERSISTED_DIFF_CHARS


def test_update_file_replaces_exact_text_and_returns_diffless_summary(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\nworld\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\nworld\n"
    # LLM-visible text is a diff-less summary (char-count delta, no unified diff).
    assert "Successfully updated" in result.text
    assert "chars" in result.text
    assert "---" not in result.text
    assert "+++" not in result.text
    assert "-hello" not in result.text
    # The diff lives on the separate, persisted, LLM-hidden display_diff channel.
    assert "-hello" in result.display_diff
    assert "+hi" in result.display_diff


def test_update_file_resolves_relative_plain_paths_against_workspace(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    result = update_file("note.txt", "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\n"
    assert "Successfully updated" in result.text
    assert str(target) in result.text


def test_update_file_caps_persisted_diff(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "large.txt"
    old = "x" * (_MAX_PERSISTED_DIFF_CHARS * 2)
    target.write_text(old, encoding="utf-8")

    result = update_file(str(target), old, "small")

    assert target.read_text(encoding="utf-8") == "small"
    assert len(result.display_diff) == _MAX_PERSISTED_DIFF_CHARS
    assert result.display_diff.endswith(f"... [diff truncated to {_MAX_PERSISTED_DIFF_CHARS} chars]")
    assert result.full_display_diff.endswith("+small")
    assert len(result.full_display_diff) > _MAX_PERSISTED_DIFF_CHARS


def test_update_file_stops_if_target_changes_after_preparation(tmp_path, monkeypatch):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")
    real_snapshot = filesystem_writes._snapshot_file
    changed = False

    def snapshot_after_external_change(path):
        nonlocal changed
        if not changed:
            target.write_text("external change\n", encoding="utf-8")
            changed = True
        return real_snapshot(path)

    monkeypatch.setattr(filesystem_writes, "_snapshot_file", snapshot_after_external_change)
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="run",
            step_id="step",
            node_id="tools",
            invocation_id="invocation",
            checkpoint_id="checkpoint",
        )
    )
    try:
        result = update_file(str(target), "hello", "hi")
    finally:
        reset_tool_execution_context(token)

    assert target.read_text(encoding="utf-8") == "external change\n"
    assert result.status == "error"
    assert result.filesystem_effect.kind == FilesystemEffectKind.NO_CHANGE
    assert "file changed while update_file was preparing the edit" in result.text


def test_update_file_preserves_existing_crlf_read_behavior(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_bytes(b"hello\r\nworld\r\n")

    result = update_file(str(target), "hello\nworld", "hi\nworld")

    assert target.read_bytes() == b"hi\nworld\n"
    assert result.status == "ok"


def test_update_file_multiple_matches_without_replace_all_is_error(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "same", "changed")

    assert target.read_text(encoding="utf-8") == "same\nsame\n"
    assert "matches 2 occurrences" in result
    assert "replace_all" in result
    assert "File was not changed" in result


def test_update_file_replace_all_replaces_all_occurrences(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "same", "changed", replace_all=True)

    assert target.read_text(encoding="utf-8") == "changed\nchanged\n"
    assert "replaced 2 occurrence(s)" in result.text


def test_update_file_rejects_empty_old_string(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "", "changed")

    assert target.read_text(encoding="utf-8") == "hello\n"
    assert "old_string must be non-empty" in result


def test_update_file_zero_match_returns_recovery_hint(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    result = update_file(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"
    assert "old_string not found" in result
    assert "Hint:" in result
    assert "closest existing text is line 1" in result


def test_update_file_writes_atomically_preserving_mode(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("hello\n", encoding="utf-8")
    target.chmod(0o640)
    mode_before = target.stat().st_mode

    update_file(str(tmp_path / "note.txt"), "hello", "hi")

    assert target.read_text(encoding="utf-8") == "hi\n"
    assert target.stat().st_mode == mode_before
    assert [p.name for p in tmp_path.iterdir()] == ["note.txt"]


def test_preview_update_reports_match_count_and_diff(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("a\nfoo\nb\nfoo\n", encoding="utf-8")

    preview = preview_update("note.txt", "foo", "bar", replace_all=True)

    assert preview.kind == "diff"
    assert preview.match_count == 2
    assert "-foo" in preview.diff
    assert "+bar" in preview.diff
    assert target.read_text(encoding="utf-8") == "a\nfoo\nb\nfoo\n"


def test_preview_update_mismatch_is_error_with_hint(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    preview = preview_update(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert preview.kind == "error"
    assert preview.match_count == 0
    assert "not found" in preview.error
    assert "closest existing text" in preview.error


def test_preflight_update_mismatch_is_invalid(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("def hello():\n    return 1\n", encoding="utf-8")

    preflight = preflight_update(str(tmp_path / "note.txt"), "def  hello():", "def hi():")

    assert preflight.status == "invalid"
    assert preflight.preview is not None
    assert preflight.preview.kind == "error"
    assert "old_string not found" in preflight.message
    assert "File was not changed" in preflight.message
    assert "Hint:" in preflight.message
    assert "closest existing text" in preflight.message
    assert target.read_text(encoding="utf-8") == "def hello():\n    return 1\n"


def test_preflight_update_match_is_ok_with_preview(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("a\nfoo\nb\nfoo\n", encoding="utf-8")

    preflight = preflight_update("note.txt", "foo", "bar", replace_all=True)

    assert preflight.status == "ok"
    assert preflight.message == ""
    assert preflight.preview is not None
    assert preflight.preview.kind == "diff"
    assert preflight.preview.match_count == 2
    assert "-foo" in preflight.preview.diff
    assert "+bar" in preflight.preview.diff
    assert target.read_text(encoding="utf-8") == "a\nfoo\nb\nfoo\n"


def test_preview_write_create_vs_overwrite_with_absolute_paths(tmp_path):
    _use_host_workspace(tmp_path)

    create = preview_write(str(tmp_path / "new.txt"), "fresh\n")
    assert create.kind == "create"
    assert create.content == "fresh\n"

    target = tmp_path / "exist.txt"
    target.write_text("old\n", encoding="utf-8")
    overwrite = preview_write(str(target), "new\n")
    assert overwrite.kind == "overwrite"
    assert "-old" in overwrite.diff
    assert "+new" in overwrite.diff
    assert target.read_text(encoding="utf-8") == "old\n"


def test_write_approval_preview_keeps_large_overwrite_complete(tmp_path):
    _use_host_workspace(tmp_path)
    target = tmp_path / "large.txt"
    before = "old line\n" * 3000 + "OLD_TAIL\n"
    after = "new line\n" * 3000 + "NEW_TAIL\n"
    target.write_text(before, encoding="utf-8")

    preview = preview_write(str(target), after)
    preflight = preflight_write(str(target), after)

    assert not preview.truncated
    assert "-OLD_TAIL" in preview.diff and "+NEW_TAIL" in preview.diff
    assert len(preview.diff) > 20_000
    assert preflight.preview == preview
    assert target.read_text(encoding="utf-8") == before

    capped = preview_write(str(target), after, max_diff_chars=256)
    assert capped.truncated
    assert len(capped.diff) <= 256
    assert "diff truncated" in capped.diff


def test_preview_write_resolves_relative_plain_paths_like_write_file(tmp_path):
    _use_host_workspace(tmp_path)

    preview = preview_write("new.txt", "fresh\n")
    preflight = preflight_write("new.txt", "fresh\n")

    assert preview.kind == "create"
    assert preview.path == str(tmp_path / "new.txt")
    assert preview.content == "fresh\n"
    assert preflight.status == "ok"


def test_out_of_scope_write_preview_shows_diff_for_informed_approval(tmp_path):
    # The preview reads the out-of-scope target so the approval panel shows the
    # human exactly what will change before consenting. The content is transient
    # and human-facing only (never audited or sent to the LLM), so it is not a
    # covert read channel — the write itself is gated by DANGEROUS approval.
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "cfg.txt"
    outside.write_text("EXISTING_LINE\n", encoding="utf-8")

    preview = preview_write(str(outside), "NEW_LINE\n")
    assert preview.kind == "overwrite"
    assert "EXISTING_LINE" in preview.diff  # the human sees current content pre-approval


def test_out_of_scope_update_preview_shows_diff(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "cfg.txt"
    outside.write_text("hello world\n", encoding="utf-8")

    preview = preview_update(str(outside), "world", "there")
    assert preview.kind != "error"
    assert preview.match_count == 1


def test_out_of_scope_update_execution_reads_and_replaces(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "o.txt"
    outside.write_text("hello world\n", encoding="utf-8")

    update_file(str(outside), "world", "there")

    assert outside.read_text(encoding="utf-8") == "hello there\n"


def test_out_of_scope_update_does_not_take_rollback_snapshot(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "o.txt"
    outside.write_text("hello world\n", encoding="utf-8")

    def unexpected_snapshot(_path):
        raise AssertionError("out-of-scope update must not retain a rollback snapshot")

    monkeypatch.setattr(filesystem_writes, "_snapshot_file", unexpected_snapshot)
    result = update_file(str(outside), "world", "there")

    assert result.status == "ok"
    assert outside.read_text(encoding="utf-8") == "hello there\n"


def test_out_of_scope_update_streaming_digest_detects_concurrent_change(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "o.txt"
    outside.write_text("hello world\n", encoding="utf-8")
    real_digest = filesystem_writes._stream_file_digest

    def digest_after_external_change(path):
        outside.write_text("external change\n", encoding="utf-8")
        return real_digest(path)

    monkeypatch.setattr(filesystem_writes, "_stream_file_digest", digest_after_external_change)
    result = update_file(str(outside), "world", "there")

    assert "file changed while update_file was preparing the edit" in result
    assert outside.read_text(encoding="utf-8") == "external change\n"


def test_out_of_scope_write_preflight_has_no_equality_oracle(tmp_path):
    # Out-of-scope write preflight must not read the target: an "identical
    # content" result would be a pre-approval equality oracle. It stays
    # indistinguishable to the model (status ok, no message/preview) whether or
    # not the guess matches; the human still sees the diff via preview_write.
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    secret = tmp_path / "secret.txt"
    secret.write_text("EXACT_SECRET", encoding="utf-8")

    identical = preflight_write(str(secret), "EXACT_SECRET")
    different = preflight_write(str(secret), "WRONG_GUESS")
    for preflight in (identical, different):
        assert preflight.status == "ok"
        assert preflight.message == ""
        assert preflight.preview is None

    # The human-facing preview channel still reads the file to show the diff.
    assert preview_write(str(secret), "WRONG_GUESS").kind == "overwrite"


def test_out_of_scope_update_preflight_does_not_leak_content_before_approval(tmp_path):
    # The pre-approval preflight of an out-of-scope update must NOT open the file:
    # a mismatch snippet / match count would reach the model as a tool result
    # (via preflight.status=="invalid") before the human approves.
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    secret = tmp_path / "cfg.txt"
    secret.write_text("SECRET_LINE_alpha\nSECRET_LINE_beta\n", encoding="utf-8")

    # A near-match (0 exact matches, but close to line 1) would, in-scope, surface
    # a "closest existing text is line N: '...'" hint — out-of-scope it must not.
    preflight = preflight_update(str(secret), "SECRET_LINE_alfa", "x")
    assert preflight.status == "ok"
    assert preflight.message == ""
    assert preflight.preview is None

    # Pure-argument errors are content-free, so they may still surface early.
    bad = preflight_update(str(secret), "", "x")
    assert bad.status == "invalid"
    assert "old_string must be non-empty" in bad.message


def test_out_of_scope_update_execution_mismatch_error_excludes_content(tmp_path):
    # Even post-approval, an out-of-scope 0-match error must be content-free.
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    secret = tmp_path / "cfg.txt"
    secret.write_text("SECRET_LINE_alpha\nSECRET_LINE_beta\n", encoding="utf-8")

    result = update_file(str(secret), "SECRET_LINE_alfa", "x")
    text = getattr(result, "text", result)
    assert "SECRET_LINE" not in text
    assert "0 matches" in text  # generic error still returned
    assert secret.read_text(encoding="utf-8") == "SECRET_LINE_alpha\nSECRET_LINE_beta\n"  # unchanged


def test_out_of_scope_update_keeps_diff_off_the_result_text(tmp_path):
    # The result text enters LLM context, so an out-of-scope edit returns a
    # diff-less summary — the surrounding old-content context must not leak
    # there. The diff the human reviewed at approval rides the UI-only
    # display_diff (never projected to the LLM) so replay can still show it.
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "cfg.txt"
    outside.write_text("SECRET_CONTEXT_LINE\nfoo bar\nANOTHER_SECRET\n", encoding="utf-8")

    result = update_file(str(outside), "foo", "baz")

    assert outside.read_text(encoding="utf-8") == "SECRET_CONTEXT_LINE\nbaz bar\nANOTHER_SECRET\n"
    assert result.filesystem_effect.kind == FilesystemEffectKind.UNTRACKED
    assert "-foo bar" in result.display_diff
    assert "+baz bar" in result.display_diff
    assert " SECRET_CONTEXT_LINE" in result.display_diff
    assert result.full_display_diff is None
    assert "SECRET_CONTEXT_LINE" not in result.text
    assert "ANOTHER_SECRET" not in result.text
    assert "SECRET_CONTEXT_LINE" not in result.data
    assert "outside the workspace; not auto-reversible" in result.text


def test_out_of_scope_update_large_diff_is_capped_without_diff_file(tmp_path):
    # Out of scope the diff is capped at preparation, so no full_display_diff is
    # handed to the preparer and no separate diff file is written.
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "large.txt"
    old = "x" * (_MAX_PERSISTED_DIFF_CHARS * 2)
    outside.write_text(old, encoding="utf-8")

    result = update_file(str(outside), old, "small")

    assert outside.read_text(encoding="utf-8") == "small"
    assert result.filesystem_effect.kind == FilesystemEffectKind.UNTRACKED
    assert len(result.display_diff) == _MAX_PERSISTED_DIFF_CHARS
    assert result.display_diff.endswith(f"... [diff truncated to {_MAX_PERSISTED_DIFF_CHARS} chars]")
    assert result.full_display_diff is None


def test_out_of_scope_write_failure_does_not_truncate_target(tmp_path):
    # An out-of-scope write is UNTRACKED (no rollback), so a mid-write failure
    # must not clobber the target: it writes atomically (temp + rename), leaving
    # the original intact. A non-encodable char under a strict encoding fails
    # during the write; with raw open("w") the file would already be truncated.
    ws = tmp_path / "ws"
    ws.mkdir()
    configure(mode="host", workspace=[str(ws)])
    outside = tmp_path / "cfg.txt"
    outside.write_text("ORIGINAL_CONTENT\n", encoding="utf-8")

    result = write_file(str(outside), "héllo\n", encoding="ascii")

    assert isinstance(result, str) and result.startswith("Error writing file")
    # Original bytes survive; no leftover temp file next to the target.
    assert outside.read_text(encoding="utf-8") == "ORIGINAL_CONTENT\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".austere_tmp_")] == []
