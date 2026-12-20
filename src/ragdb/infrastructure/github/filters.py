from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

from ragdb.application.ingestion import source_type_for_path
from ragdb.domain.errors import WebCrawlError


def normalize_github_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise WebCrawlError(url, "仓库地址无效") from None
    parts = [part for part in parsed.path.split("/") if part]
    if (
        parsed.scheme != "https" or parsed.hostname != "github.com" or port not in {None, 443}
        or "@" in parsed.netloc or parsed.query or parsed.fragment or len(parts) != 2
    ):
        raise WebCrawlError(url, "仅支持公开 GitHub HTTPS 仓库地址")
    owner, repository = parts
    repository = repository.removesuffix(".git")
    if (not re.fullmatch(r"[a-zA-Z0-9-]+", owner) or not re.fullmatch(r"[\w.-]+", repository, re.ASCII)
            or repository in {".", ".."}):
        raise WebCrawlError(url, "仓库地址无效")
    return urlunsplit(("https", "github.com", f"/{owner}/{repository}", "", ""))


def is_importable_file(path: Path, maximum: int) -> bool:
    if source_type_for_path(path) is None or path.is_symlink() or not path.is_file():
        return False
    if path.stat().st_size > maximum:
        return False
    with path.open("rb") as stream:
        return b"\0" not in stream.read(8192)
