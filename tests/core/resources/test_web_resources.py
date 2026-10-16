from __future__ import annotations

import pytest

from austere.core.persistence.web_pages import WebPage, WebPageStore
from austere.core.resources.model import ResourceCapability, ResourceError
from austere.core.resources.resolver import AustereResourceResolver


def test_run_scoped_materials_and_readonly_uris(tmp_path):
    store = WebPageStore(tmp_path)
    page = WebPage("a" * 64, "https://example.com/", "https://example.com/", "now", "text/plain", "first\nsecond")
    store.save("run_a", page, b"original", [page.original_url])
    current_run = ["run_a"]
    resolver = AustereResourceResolver.for_runtime(
        tool_output_store=None, current_run_id=lambda: current_run[0], web_page_store=store
    )
    resolved = resolver.resolve(page.uri, ResourceCapability.READ_TEXT)
    assert resolved.path.read_text() == page.text
    assert resolved.readonly
    assert resolver.display_uri_for_path(resolved.path) == page.uri
    with pytest.raises(ResourceError):
        resolver.resolve(page.uri, ResourceCapability.WRITE_TEXT)
    for uri in ("austere://web/../outside", "austere://web/x.md", page.uri + "?v=1"):
        with pytest.raises(ResourceError):
            resolver.resolve(uri, ResourceCapability.READ_TEXT)
    current_run[0] = "run_b"
    assert not resolver.resolve(page.uri, ResourceCapability.READ_TEXT).path.exists()
    assert store.lookup("run_b", page.original_url) is None


def test_incomplete_write_never_publishes_cache(tmp_path, monkeypatch):
    store = WebPageStore(tmp_path)
    page = WebPage("a" * 64, "https://example.com/", "https://example.com/", "now", "text/plain", "fact")
    write = store._write

    def fail_metadata(path, data):
        if path.suffix == ".json":
            raise OSError("disk full")
        write(path, data)

    monkeypatch.setattr(store, "_write", fail_metadata)
    with pytest.raises(OSError, match="disk full"):
        store.save("run_a", page, b"original", [page.original_url])
    assert store.lookup("run_a", page.original_url) is None


def test_resource_path_cannot_escape_store(tmp_path, create_symlink):
    store = WebPageStore(tmp_path)
    root = store.output_dir("run_a")
    root.mkdir(parents=True)
    create_symlink(root / ("a" * 64 + ".md"), tmp_path / "outside")
    with pytest.raises(ValueError):
        store.resolve_path("run_a", "a" * 64 + ".md")


@pytest.mark.parametrize("broken", ["null", "[]", "{}", '{"version":1,"notice":12}'])
def test_malformed_metadata_is_a_cache_miss(tmp_path, broken):
    store = WebPageStore(tmp_path)
    page = WebPage("a" * 64, "https://example.com/", "https://example.com/", "now", "text/plain", "fact")
    store.save("run_a", page, b"original", [page.original_url])
    store.resolve_path("run_a", page.page_id + ".json").write_text(broken)
    assert store.lookup("run_a", page.original_url) is None
