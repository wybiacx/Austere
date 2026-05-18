from core.mcp.config import create_default_configs


def test_safe_config_forwards_tavily_api_key(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")

    configs = create_default_configs(mode="sandbox")
    safe = next(config for config in configs if config["name"] == "safe")

    assert safe["env"] == {"TAVILY_API_KEY": "tvly-test"}


def test_safe_config_omits_missing_tavily_api_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    configs = create_default_configs(mode="sandbox")
    safe = next(config for config in configs if config["name"] == "safe")

    assert safe["env"] == {}
