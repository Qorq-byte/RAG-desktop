import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ragdb.application.ingestion import IGNORED_DIRECTORIES
from ragdb.domain.errors import WebCrawlError
from ragdb.infrastructure.github.filters import is_importable_file, normalize_github_url


@dataclass(frozen=True)
class RepositoryFile:
    path: Path
    relative_path: str
    repository_url: str


class PublicGitHubImporter:
    def __init__(self, cache_root: Path, maximum: int = 10 * 1024 * 1024) -> None:
        self.cache_root, self.maximum = cache_root.resolve(), maximum

    def clone_and_list(self, url: str) -> tuple[Path, tuple[RepositoryFile, ...]]:
        repository_url = normalize_github_url(url)
        self.cache_root.mkdir(parents=True, exist_ok=True)
        root = self.cache_root / uuid4().hex
        if root.exists() or root.is_symlink():
            raise WebCrawlError(repository_url, "仓库临时目录不可用，请重试。")
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="2",
                   GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="",
                   GIT_CONFIG_KEY_1="core.askPass", GIT_CONFIG_VALUE_1="")
        env.pop("GIT_ASKPASS", None)
        env.pop("SSH_ASKPASS", None)
        try:
            subprocess.run(
                ["git", "clone", "--depth", "1", "--no-recurse-submodules", repository_url, str(root)],
                check=True, capture_output=True, env=env, timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as error:
            if root.resolve().parent == self.cache_root and not root.is_symlink():
                shutil.rmtree(root, ignore_errors=True)
            reason = ("克隆仓库超时，请稍后重试。" if isinstance(error, subprocess.TimeoutExpired) else
                      "浅克隆公开仓库失败，请检查 Git、网络和仓库地址。")
            raise WebCrawlError(repository_url, reason) from None
        files = []
        for current, directories, names in os.walk(root, followlinks=False):
            parent = Path(current)
            directories[:] = [
                name for name in directories
                if name not in IGNORED_DIRECTORIES and not name.startswith(".")
                and not (parent / name).is_symlink() and (parent / name).resolve().is_relative_to(root)
            ]
            for name in names:
                path = parent / name
                if not name.startswith(".") and path.resolve().is_relative_to(root) and is_importable_file(path, self.maximum):
                    files.append(RepositoryFile(path, path.relative_to(root).as_posix(), repository_url))
        return root, tuple(sorted(files, key=lambda item: item.relative_path))
