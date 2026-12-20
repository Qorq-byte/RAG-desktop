"""Local inputs and simulated network failures never contact external services."""

from pathlib import Path
from types import SimpleNamespace
import subprocess

import httpx
import pytest

from ragdb.config import CrawlSettings
from ragdb.domain.errors import WebCrawlError
from ragdb.infrastructure.github.filters import is_importable_file, normalize_github_url
from ragdb.infrastructure.github.importer import PublicGitHubImporter
from ragdb.infrastructure.watcher import DebouncedPathEvents, PathEventHandler
from ragdb.infrastructure.web.crawler import WebCrawler, normalize_url


@pytest.mark.parametrize("normalize", [normalize_url, normalize_github_url])
@pytest.mark.parametrize("url", [
    "https://account:synthetic-secret@github.com/example/repo",
    "https://github.com:synthetic-secret/example/repo",
    "https://[synthetic-secret/example/repo",
    "https://@github.com/example/repo?token=synthetic-secret",
])
def test_invalid_urls_do_not_expose_userinfo_or_query(normalize, url):
    with pytest.raises(WebCrawlError) as error:
        normalize(url)
    assert "synthetic-secret" not in str(error.value)
    assert "synthetic-secret" not in error.value.url


def test_normalize_ipv6_keeps_brackets_and_nonstandard_port():
    assert normalize_url("http://[::1]:8000/docs?q=1#foo") == "http://[::1]:8000/docs?q=1"


@pytest.mark.parametrize("robots", [False, True])
def test_crawl_errors_omit_signed_query_and_raw_client_error(robots):
    def respond(request):
        if request.url.path == "/robots.txt" and not robots:
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        raise httpx.ReadTimeout("synthetic-transport-secret", request=request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        crawler = WebCrawler(CrawlSettings(retry_count=0), client)
        with pytest.raises(WebCrawlError) as error:
            crawler.crawl("https://example.test/docs?key=synthetic-url-secret")
        assert "synthetic-" not in str(error.value)
        assert "synthetic-" not in error.value.url


def test_crawler_terminates_a_redirect_chain_even_if_no_page_accepted():
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if len(calls) > 12:
            pytest.fail("redirects must count toward a finite request budget")
        return httpx.Response(302, headers={"location": f"/step{len(calls)}"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        crawler = WebCrawler(CrawlSettings(max_pages=1, retry_count=0), client, sleep=lambda _: None)
        with pytest.raises(WebCrawlError, match="重定向"):
            crawler.crawl("https://example.test/start")


def test_public_clone_is_noninteractive_with_timeout_and_filtered_files(tmp_path, monkeypatch):
    def clone(args, **kwargs):
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_CONFIG_VALUE_0"] == ""
        assert kwargs["env"]["GIT_CONFIG_KEY_0"] == "credential.helper"
        assert 1 <= kwargs["timeout"] <= 180
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr("ragdb.infrastructure.github.importer.subprocess.run", clone)
    with pytest.raises(WebCrawlError, match="超时"):
        PublicGitHubImporter(tmp_path).clone_and_list("https://github.com/example/repo")


def test_import_filter_does_not_follow_links_or_read_entire_file(tmp_path, monkeypatch):
    source = tmp_path / "demo.py"
    source.write_text("print('safe')", encoding="utf-8")
    monkeypatch.setattr(Path, "read_bytes", lambda *_: pytest.fail("use bounded reads"))
    assert is_importable_file(source, 500)
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == source)
    assert not is_importable_file(source, 500)


def test_watch_move_enqueues_delete_and_upsert_and_coalesces_atomic_save(tmp_path):
    events = DebouncedPathEvents(0, lambda: 0)
    handler = PathEventHandler(events)
    old, new = tmp_path / "first.txt", tmp_path / "second.txt"
    handler.on_moved(SimpleNamespace(src_path=str(old), dest_path=str(new), is_directory=False))
    assert dict(events.ready()) == {old: "delete", new: "upsert"}
    handler.on_deleted(SimpleNamespace(src_path=str(new), is_directory=False))
    handler.on_moved(SimpleNamespace(src_path=str(old), dest_path=str(new), is_directory=False))
    assert dict(events.ready())[new] == "upsert"
