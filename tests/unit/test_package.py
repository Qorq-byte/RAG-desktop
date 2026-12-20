from pathlib import Path
import tomllib

from typer.testing import CliRunner

from ragdb import __version__
from ragdb.cli import app


runner = CliRunner()


def test_package_version() -> None:
    assert __version__ == "0.4.0"


def test_release_versions_match() -> None:
    root = Path(__file__).resolve().parents[2]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    packages = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))["package"]
    locked = [package["version"] for package in packages if package["name"] == project["name"]]
    assert project["version"] == __version__
    assert locked == [__version__]
    installer = (root / "packaging/installer.iss").read_text(encoding="utf-8")
    assert f'#define RAGDBVersion "{__version__}"' in installer.splitlines()


def test_cli_help_is_available() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "RAG 个人知识库命令行工具" in result.stdout


def test_cli_version_command() -> None:
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == __version__
