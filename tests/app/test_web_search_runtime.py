from __future__ import annotations

from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from tests.helpers.settings_file import _write


def test_headless_runtime_uses_web_search_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-placeholder")
    settings_path = _write(tmp_path, {"web_search": {"backend": "deepseek", "max_results": 7}})

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            settings_file=settings_path,
            workspace=tmp_path,
            home=tmp_path,
            run_store="memory",
            memory_enabled=False,
            skills_enabled=False,
            subagent_tool=False,
        )
    )

    assert runtime.web_search_config is not None
    assert runtime.web_search_config.backend == "deepseek"
    assert runtime.web_search_config.max_results == 7
    assert runtime.web_search_config.deepseek.api_key_env == "DEEPSEEK_API_KEY"
