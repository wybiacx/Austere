from core.mcp.servers.safe_server import web_search


def test_web_search_requires_query():
    result = web_search("   ")

    assert "query is required" in result


def test_web_search_requires_tavily_api_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    result = web_search("latest python release")

    assert "TAVILY_API_KEY not found" in result


def test_web_search_validates_modes():
    result = web_search("python", include_answer="verbose")

    assert "include_answer must be one of basic, advanced" in result
