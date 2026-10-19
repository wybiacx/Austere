from __future__ import annotations

import json
import logging
import sys
from contextlib import nullcontext
from logging.handlers import RotatingFileHandler

import pytest

from austere.app import cli
from austere.logging import setup_logging


def test_log_file_keeps_full_records_including_third_party_and_tracebacks(tmp_path, restore_logging):
    path = setup_logging(level=logging.WARNING, log_file=tmp_path / "logs" / "austere.log")

    assert path == tmp_path / "logs" / "austere.log"
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger("austere.test.file").warning("checkpoint failed", exc_info=True)
    logging.getLogger("thirdparty.test.file").warning("library complaint")
    for handler in logging.getLogger().handlers:
        handler.flush()

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["msg"] for record in records] == ["checkpoint failed", "library complaint"]
    assert "RuntimeError: boom" in records[0]["exc"]
    assert any(isinstance(handler, RotatingFileHandler) for handler in logging.getLogger().handlers)


def test_unwritable_log_location_only_costs_the_file(tmp_path, restore_logging):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")

    assert setup_logging(level=logging.WARNING, log_file=blocker / "logs" / "austere.log") is None


def test_cli_session_logs_under_the_run_store_and_listing_writes_nothing(tmp_path, monkeypatch, restore_logging):
    calls = []
    monkeypatch.setattr(cli, "setup_logging", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(cli, "_load_env_file", lambda: None)
    monkeypatch.setattr(cli, "_run", lambda *args, **kwargs: _noop())
    monkeypatch.setattr(sys, "argv", ["austere", "--run-store-path", str(tmp_path / "store")])

    cli.main()

    assert calls == [{"level": logging.WARNING, "log_file": tmp_path / "store" / "logs" / "austere.log"}]

    calls.clear()
    monkeypatch.setattr(cli, "load_settings", lambda: None)
    monkeypatch.setattr(sys, "argv", ["austere", "--list-prompts"])
    cli.main()

    assert calls == [{"level": logging.WARNING, "log_file": None}]


async def _noop() -> None:
    return None


class _Adapter:
    instances: list[_Adapter] = []

    def __init__(self, _policy, *, log_file=None, theme=None):
        self.log_file = log_file
        self.theme = theme
        self.notices = []
        _Adapter.instances.append(self)

    def output_session(self):
        return nullcontext()

    def print_notice(self, view):
        self.notices.append(view)


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_cli_tells_the_terminal_whether_the_log_file_holds_the_details(tmp_path, monkeypatch, available):
    _Adapter.instances.clear()
    monkeypatch.setattr(cli, "TerminalAdapter", _Adapter)
    monkeypatch.setattr(cli, "_run_configured", lambda *args, **kwargs: _noop())
    monkeypatch.setattr(cli, "load_settings", lambda: None)
    args = cli.build_parser().parse_args(["--run-store-path", str(tmp_path / "store")])
    log_file = tmp_path / "store" / "logs" / "austere.log" if available else None

    await cli._run(args, workspace=[str(tmp_path)], env_allow=None, log_file=log_file)

    [adapter] = _Adapter.instances
    assert adapter.log_file == log_file
    if available:
        assert adapter.notices == []
    else:
        [view] = adapter.notices
        assert view.code == "logging.file_unavailable"
        assert view.params["path"] == str(tmp_path / "store" / "logs" / "austere.log")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("argv", "file_theme", "expected"),
    [([], None, "auto"), ([], "light", "light"), (["--theme", "dark"], "light", "dark")],
)
async def test_cli_hands_the_theme_mode_to_the_adapter_before_the_session(
    tmp_path, monkeypatch, argv, file_theme, expected
):
    from austere.app.settings_file import Settings, TuiSettings

    _Adapter.instances.clear()
    settings = Settings(tui=TuiSettings(theme=file_theme))
    seen = []
    monkeypatch.setattr(cli, "TerminalAdapter", _Adapter)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)

    def run_configured(_args, _adapter, _policy, received, **_kwargs):
        seen.append(received)
        return _noop()

    monkeypatch.setattr(cli, "_run_configured", run_configured)
    args = cli.build_parser().parse_args([*argv, "--run-store-path", str(tmp_path / "store")])

    await cli._run(args, workspace=[str(tmp_path)], env_allow=None, log_file=tmp_path / "austere.log")

    [adapter] = _Adapter.instances
    assert adapter.theme == expected
    # Loaded once, before the adapter, and reused by the session setup.
    assert seen == [settings]


def test_cli_rejects_unknown_theme():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--theme", "solarized"])
