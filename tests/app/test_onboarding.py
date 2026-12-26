from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from austere.app import cli, onboarding, settings_file
from austere.app.config import resolve_config
from austere.app.factory import resolve_model_setup
from austere.app.model_selection import ModelSelection
from austere.app.provider_presets import SETUP_SERVICES
from austere.app.settings_file import load_settings
from austere.tui import setup


def _setup(service=SETUP_SERVICES[0], model="model-id"):
    onboarding.save_setup(
        onboarding.setup_snapshot(), service, service.url or "http://localhost:8000/v1", model, "test-only"
    )


@pytest.mark.parametrize("service", SETUP_SERVICES, ids=lambda service: service.name)
def test_setup_service_uses_saved_model_and_endpoint(service, monkeypatch):
    _setup(service)
    for prefix in ("DEEPSEEK", "OPENAI", "OPENROUTER", "ANTHROPIC"):
        monkeypatch.setenv(f"{prefix}_API_KEY", "unused")
        monkeypatch.setenv(f"{prefix}_BASE_URL", "https://project.invalid")
    result = resolve_model_setup(load_settings(), provider=None, model=None, token_budget=None, compact_threshold=None)
    assert result.provider == service.name
    assert result.model == result.llm_config["model_name"] == "model-id"
    assert result.llm_config["base_url"] == (service.url or "http://localhost:8000/v1")
    assert result.llm_config["provider"] == service.protocol
    assert result.llm_config["api_key"]
    assert "temperature" not in result.llm_config
    assert not onboarding.needs_setup(load_settings())


def test_setup_preserves_user_profiles_and_reuses_saved_provider():
    path = settings_file.DEFAULT_SETTINGS_PATH
    path.parent.mkdir(exist_ok=True)
    other = {"preset": "deepseek", "models": {"alias": {"model_name": "original"}}}
    path.write_text(json.dumps({"providers": {"deepseek": other}, "tui": {"theme": "light"}, "extension": True}))
    _setup()
    _setup(model="other-id")
    data = json.loads(path.read_text())
    assert data["extension"] and data["tui"] == {"theme": "light"}
    assert data["providers"]["deepseek"] == other
    assert data["active"] == {"provider": "deepseek-2", "model": "other-id"}
    entry = data["providers"]["deepseek-2"]
    assert set(entry["models"]) == {"model-id", "other-id"}
    assert "api_key" not in entry
    store = path.with_name("credentials.json")
    assert set(json.loads(store.read_text())) == {entry["credential_ref"]}
    if os.name != "nt":
        assert store.stat().st_mode & 0o777 == 0o600
        assert path.stat().st_mode & 0o777 == 0o600


def test_explicit_file_has_no_access_to_personal_credentials(tmp_path):
    _setup()
    path = tmp_path / "copy.json"
    path.write_bytes(settings_file.DEFAULT_SETTINGS_PATH.read_bytes())
    with pytest.raises(ValueError, match="default user settings"):
        resolve_config("deepseek", None, settings=load_settings(path))


@pytest.mark.parametrize("override", ["url", "params", "sdk", "switch", "protocol"])
def test_saved_credentials_cannot_be_redirected(override):
    _setup()
    path = settings_file.DEFAULT_SETTINGS_PATH
    data = json.loads(path.read_text())
    entry = data["providers"]["deepseek"]
    options = {"base_url": "https://different.invalid"}
    if override == "url":
        entry.update(options)
    if override == "protocol":
        entry["preset"] = "openrouter"
    if override == "params":
        entry["defaults"] = options
    path.write_text(json.dumps(data))
    settings = load_settings()
    with pytest.raises(ValueError, match="austere init"):
        if override == "switch":
            catalog = ModelSelection(settings=settings, provider="deepseek", model=None, llm_options=options)
            catalog.resolve(catalog.current)
        else:
            resolve_config("deepseek", None, settings=settings, llm_options=options if override == "sdk" else None)


def test_missing_credentials_do_not_fall_back_to_env(monkeypatch):
    _setup()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unused")
    settings_file.DEFAULT_SETTINGS_PATH.with_name("credentials.json").unlink()
    with pytest.raises(ValueError, match="austere init"):
        resolve_config("deepseek", None, settings=load_settings())


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_insecure_file_is_rejected():
    _setup()
    settings_file.DEFAULT_SETTINGS_PATH.with_name("credentials.json").chmod(0o644)
    with pytest.raises(ValueError, match="permissions"):
        resolve_config("deepseek", None, settings=load_settings())


def test_save_failure_keeps_original_profile(monkeypatch):
    _setup()
    path = settings_file.DEFAULT_SETTINGS_PATH
    before = onboarding.setup_snapshot()
    real = onboarding.write_private_json

    def fail_settings(target, data):
        if target == path:
            raise OSError("disk full")
        real(target, data)

    monkeypatch.setattr(onboarding, "write_private_json", fail_settings)
    with pytest.raises(OSError):
        _setup(model="changed")
    assert onboarding.setup_snapshot() == before
    assert resolve_config("deepseek", None, settings=load_settings())["model_name"] == "model-id"


def test_concurrent_setup_rejects_stale_update():
    snapshot = onboarding.setup_snapshot()
    _setup()
    with pytest.raises(ValueError, match="changed during setup"):
        onboarding.save_setup(snapshot, SETUP_SERVICES[0], SETUP_SERVICES[0].url, "other", "test-only")


@pytest.mark.parametrize("action", ["init", "auto", "cancel"])
def test_english_setup(monkeypatch, clean_env, capsys, tmp_path, restore_logging, action):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["austere", "init"] if action == "init" else ["austere"])
    monkeypatch.setattr(cli, "interactive_terminal", lambda: True)
    monkeypatch.setattr(setup, "interactive_terminal", lambda: True)
    monkeypatch.setattr(setup.getpass, "getpass", lambda prompt: "fake-input-value")
    answers = iter(["bad-choice", "DeepSeek", "", "n" if action == "cancel" else ""])
    monkeypatch.setattr("builtins.input", lambda label: next(answers))
    calls = []

    async def launch(*args, **kwargs):
        calls.append(load_settings().active_model)

    monkeypatch.setattr(cli, "_run", launch)
    cli.main()
    if action == "auto":
        cli.main()
    assert calls == (["deepseek-v4-pro"] * 2 if action == "auto" else [])
    output = capsys.readouterr()
    assert "Model setup" in output.out and "Choose a service" in output.out
    assert "fake-input-value" not in output.out + output.err
    assert (load_settings() is None) == (action == "cancel")
    assert "DEEPSEEK_API_KEY" not in os.environ


def test_setup_never_uses_piped_input(monkeypatch):
    monkeypatch.setattr(setup, "interactive_terminal", lambda: False)
    with pytest.raises(ValueError, match="interactive terminal"):
        setup.run_setup()


def test_setup_rejects_bad_urls(monkeypatch):
    values = iter(["http://example.com", "https://user@host", "https://example.com?q=1", "http://localhost:8000/v1/"])
    monkeypatch.setattr("builtins.input", lambda label: next(values))
    assert setup._custom_url() == "http://localhost:8000/v1"


def test_setup_leaves_malformed_settings_untouched():
    path = Path.home() / ".austere" / "setting.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text("{")
    with pytest.raises(ValueError, match="JSON"):
        _setup()
    assert path.read_text() == "{"
    assert not path.with_name("credentials.json").exists()


def test_setup_respects_legacy_credentials_and_explicit_config(monkeypatch, clean_env):
    assert onboarding.needs_setup(None)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    assert not onboarding.needs_setup(None)
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert not onboarding.needs_setup(settings_file.Settings(active_provider="openrouter"))


@pytest.mark.parametrize("args", [["--provider", "deepseek"], ["--model", "sample"], ["--resume"]])
def test_explicit_selection_does_not_open_setup(monkeypatch, clean_env, restore_logging, tmp_path, args):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "interactive_terminal", lambda: True)
    monkeypatch.setattr(cli, "run_setup", lambda: pytest.fail("unexpected setup"))
    monkeypatch.setattr(sys, "argv", ["austere", *args])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert not settings_file.DEFAULT_SETTINGS_PATH.exists()


def test_sdk_opt_out_ignores_saved_profile(tmp_path, clean_env):
    from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime

    _setup()
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY not found"):
        build_headless_runtime(HeadlessRuntimeConfig(workspace=tmp_path, read_settings=False))


def test_save_key_failure_does_not_publish_reference(monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(onboarding, "write_private_json", refuse)
    with pytest.raises(PermissionError):
        _setup()
    assert load_settings() is None


@pytest.mark.parametrize("service", [SETUP_SERVICES[0], SETUP_SERVICES[3]], ids=["deepseek", "openrouter"])
@pytest.mark.parametrize("section", ["active", "safety_review", "web_fetch", "subagent"])
@pytest.mark.parametrize("explicit", [True, False])
def test_setup_does_not_shadow_existing_builtin_references(service, section, explicit, monkeypatch):
    path = settings_file.DEFAULT_SETTINGS_PATH
    path.parent.mkdir(exist_ok=True)
    reference = {"provider": service.name}
    if explicit:
        reference["model"] = "previous-model"
    path.write_text(json.dumps({section: reference}))
    monkeypatch.setenv(f"{service.name.upper()}_API_KEY", "test-only")
    monkeypatch.setenv(f"{service.name.upper()}_BASE_URL", "https://prior.invalid/v1")
    before = resolve_config(service.name, reference.get("model"), settings=load_settings())
    _setup(service, "new-model")
    _setup(service, "more-models")
    settings = load_settings()
    assert settings.active_provider != service.name
    assert set(settings.providers) == {settings.active_provider}
    assert settings.provider(service.name) is None
    if section != "active":
        assert onboarding.setup_snapshot()[section] == reference
    after = resolve_config(service.name, reference.get("model"), settings=settings)
    assert after["model_name"] == before["model_name"]
    assert after["base_url"] == before["base_url"]


def test_shared_credential_is_not_rotated_for_another_profile():
    _setup()
    path = settings_file.DEFAULT_SETTINGS_PATH
    data = onboarding.setup_snapshot()
    data["providers"]["other"] = data["providers"]["deepseek"]
    path.write_text(json.dumps(data))
    old = load_settings().provider("deepseek").credential_ref
    _setup()
    current = load_settings()
    assert current.provider("deepseek").credential_ref != old
    assert current.provider("other").credential_ref == old
    assert resolve_config("other", None, settings=current)["api_key"]


@pytest.mark.parametrize("error", [OSError, ValueError, RuntimeError])
def test_failed_rotation_keeps_old_credential(monkeypatch, error):
    _setup()
    path = settings_file.DEFAULT_SETTINGS_PATH
    original = onboarding.write_private_json

    def reject_settings(target, data):
        if target == path:
            raise error("settings write failed")
        original(target, data)

    monkeypatch.setattr(onboarding, "write_private_json", reject_settings)
    service = SETUP_SERVICES[0]
    with pytest.raises(error, match="settings write failed"):
        onboarding.save_setup(onboarding.setup_snapshot(), service, service.url, "new-model", "other-test-only")
    if resolve_config("deepseek", None, settings=load_settings())["api_key"] != "test-only":
        pytest.fail("rotation was not rolled back")


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
@pytest.mark.parametrize("mask", [0o002, 0o022, 0o077])
def test_first_run_private_directory_before_logging(monkeypatch, clean_env, tmp_path, restore_logging, mask):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["austere"])
    monkeypatch.setattr(cli, "interactive_terminal", lambda: True)
    path = settings_file.DEFAULT_SETTINGS_PATH.parent
    assert not path.exists()
    original = cli.setup_logging

    def logging_after_private_directory(**kwargs):
        assert path.stat().st_mode & 0o777 == 0o700
        return original(**kwargs)

    def configure():
        _setup()
        return True

    async def launch(*args, **kwargs):
        assert load_settings().active_model == "model-id"

    monkeypatch.setattr(cli, "setup_logging", logging_after_private_directory)
    monkeypatch.setattr(cli, "run_setup", configure)
    monkeypatch.setattr(cli, "_run", launch)
    previous = os.umask(mask)
    try:
        cli.main()
    finally:
        os.umask(previous)
    assert (path / "credentials.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_existing_unsafe_directory_stays_rejected():
    folder = settings_file.DEFAULT_SETTINGS_PATH.parent
    folder.mkdir(exist_ok=True)
    folder.chmod(0o775)
    with pytest.raises(ValueError, match="writable by others"):
        _setup()
    assert folder.stat().st_mode & 0o777 == 0o775
    assert not (folder / "credentials.json").exists()


def test_unencodable_settings_fail_before_rotating_credentials(monkeypatch):
    _setup()
    path = settings_file.DEFAULT_SETTINGS_PATH
    data = onboarding.setup_snapshot()
    # A JSON escape can be read successfully but cannot be emitted as UTF-8.
    data["extension"] = "\ud800"
    path.write_text(json.dumps(data), encoding="utf-8")
    snapshot = onboarding.setup_snapshot()
    monkeypatch.setattr(onboarding, "write_private_json", lambda *_: pytest.fail("unexpected disk write"))
    service = SETUP_SERVICES[0]
    with pytest.raises(UnicodeEncodeError):
        onboarding.save_setup(snapshot, service, service.url, "new-model", "other-test-only")
    assert onboarding.setup_snapshot() == snapshot
