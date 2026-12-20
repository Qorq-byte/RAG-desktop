"""Same-origin, breadth-first, bounded HTML crawler."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from ragdb.config import CrawlSettings
from ragdb.domain.errors import WebCrawlError
from ragdb.infrastructure.web.extractor import extract_page
from ragdb.infrastructure.web.robots import RobotsPolicy


@dataclass(frozen=True, slots=True)
class CrawledPage:
    url: str
    title: str
    text: str
    depth: int


def normalize_url(url: str) -> str:
    """Normalize an HTTP(S) URL without changing its query semantics."""

    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise WebCrawlError(url, "网址格式无效，请检查主机和端口。") from None
    scheme = parsed.scheme.lower()
    if (
        scheme not in {"http", "https"} or not parsed.hostname or "@" in parsed.netloc
        or "\\" in parsed.netloc or any(c.isspace() for c in parsed.netloc)
    ):
        raise WebCrawlError(url, "仅支持不含凭据的 HTTP(S) URL")
    hostname = parsed.hostname.lower()
    if ":" in hostname:
        hostname = f"[{hostname}]"
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = hostname if port is None or default_port else f"{hostname}:{port}"
    path = parsed.path or "/"
    normalized = urlunsplit((scheme, netloc, path, parsed.query, ""))
    try:
        httpx.URL(normalized)
    except (httpx.InvalidURL, ValueError):
        raise WebCrawlError(url, "网址格式无效。") from None
    return normalized


def same_origin(left: str, right: str) -> bool:
    first = urlsplit(left)
    second = urlsplit(right)
    return (first.scheme, first.hostname, first.port) == (second.scheme, second.hostname, second.port)


class WebCrawler:
    """Crawl HTML pages while enforcing robots and configured resource limits."""

    def __init__(
        self,
        settings: CrawlSettings,
        client: httpx.Client | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self._owns_client = client is None
        self.client = client or httpx.Client(
            headers={"User-Agent": settings.user_agent}, timeout=settings.timeout_seconds
        )
        self.robots = RobotsPolicy(self.client, settings.user_agent)
        self.clock = clock
        self.sleep = sleep
        self._last_request_at: float | None = None
        self.check_cancel: Callable[[], None] = lambda: None

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def crawl(self, start_url: str) -> tuple[CrawledPage, ...]:
        start = normalize_url(start_url)
        queue: deque[tuple[str, int, int]] = deque([(start, 0, 0)])
        # Disallowed, redirected and non-HTML pages don't count toward max_pages.
        # Bound the discovery queue too, including when no page is accepted.
        discovery_limit = 10 + self.settings.max_pages * 10
        queued = {start}
        visited: set[str] = set()
        pages: list[CrawledPage] = []
        while queue and len(pages) < self.settings.max_pages:
            self.check_cancel()
            url, depth, redirects = queue.popleft()
            if url in visited:
                continue
            visited.add(url)
            if not self.robots.allows(url):
                continue
            response = self._request(url)
            final_url = self._resolve_response_url(start, url, response)
            if final_url is None:
                continue
            if response.is_redirect:
                if redirects >= 8:
                    raise WebCrawlError(url, "重定向次数过多，已停止抓取。")
                if final_url not in queued and len(queued) < discovery_limit:
                    queue.appendleft((final_url, depth, redirects + 1))
                    queued.add(final_url)
                continue
            if final_url != url and final_url in visited:
                continue
            if "text/html" not in response.headers.get("content-type", "").lower():
                continue
            extracted = extract_page(response.text, final_url)
            pages.append(CrawledPage(final_url, extracted.title, extracted.text, depth))
            if depth == self.settings.max_depth:
                continue
            for href in extracted.links:
                if len(queued) >= discovery_limit:
                    break
                candidate = self._linked_url(final_url, href)
                if candidate and candidate not in queued and candidate not in visited:
                    queue.append((candidate, depth + 1, 0))
                    queued.add(candidate)
        return tuple(pages)

    def _request(self, url: str) -> httpx.Response:
        interval = 1 / self.settings.requests_per_second
        if self._last_request_at is not None:
            wait = interval - (self.clock() - self._last_request_at)
            if wait > 0:
                self.sleep(wait)
        for attempt in range(self.settings.retry_count + 1):
            self.check_cancel()
            try:
                response = self.client.get(url, follow_redirects=False)
                if response.is_redirect:
                    break
                response.raise_for_status()
                break
            except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                retryable = isinstance(exc, httpx.RequestError) or exc.response.status_code >= 500
                if not retryable or attempt == self.settings.retry_count:
                    reason = (f"服务器返回 HTTP {exc.response.status_code}。"
                              if isinstance(exc, httpx.HTTPStatusError)
                              else "请求失败，请检查网络、地址和超时设置。")
                    raise WebCrawlError(url, reason) from None
                self.sleep(0.25 * (2 ** attempt))
        self._last_request_at = self.clock()
        return response

    def _resolve_response_url(self, start: str, requested: str, response: httpx.Response) -> str | None:
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise WebCrawlError(requested, "重定向缺少目标地址")
            try:
                target = normalize_url(urljoin(requested, location))
            except ValueError:
                raise WebCrawlError(requested, "重定向目标格式无效。") from None
            if not same_origin(start, target):
                return None
            return target
        if not same_origin(start, requested):
            return None
        return requested

    def _linked_url(self, base: str, href: str) -> str | None:
        try:
            candidate = normalize_url(urljoin(base, href))
        except (WebCrawlError, ValueError):
            return None
        return candidate if same_origin(base, candidate) else None
