import subprocess

from PySide6.QtCore import QSettings
import pytest
from typer.testing import CliRunner

from ragdb.cli import app
from ragdb.config import AppSettings, OcrSettings, StorageSettings
from ragdb.desktop.theme import ThemeManager, ThemeMode
from ragdb.diagnostics import DiagnosticStatus, _check_ocr, run_diagnostics


@pytest.mark.parametrize("args", [
    ["collection", "list"], ["auth", "status"], ["doctor"],
    ["evaluate", "run", "unused.json", "--offline"],
])
def test_invalid_config_never_prints_raw_values(tmp_path, args):
    path = tmp_path / "invalid.toml"
    path.write_text('[chat]\nprovider="synthetic-private-value"\n', encoding="utf-8")
    result = CliRunner().invoke(app, ["--config", str(path), *args])
    assert result.exit_code == (1 if args == ["doctor"] else 2)
    assert "配置" in result.output
    assert "synthetic-private-value" not in result.output
    assert "chat.provider" in result.output
    assert "Traceback" not in result.output


def test_desktop_diagnostics_probe_active_account_without_reading_another_store(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text("[storage]\ndata_dir='unscoped'\n", encoding="utf-8")
    profile = tmp_path / "scoped"
    profile.mkdir()
    settings = AppSettings(storage=StorageSettings(data_dir=profile))
    monkeypatch.setattr("ragdb.diagnostics._check_python_package", lambda *_, **kw: None)
    results = run_diagnostics(config, settings=settings)
    status = next(r for r in results if r and r.name == "数据目录可写")
    assert status.status == DiagnosticStatus.PASS
    assert str(profile) in status.detail
    assert not list(profile.iterdir())


def test_ocr_diagnostic_timeout_returns_a_recoverable_result(tmp_path, monkeypatch):
    executable = tmp_path / "ocr.exe"
    executable.touch()
    settings = AppSettings(ocr=OcrSettings(enabled=True, executable_path=executable))

    def timeout(*_, **kwargs):
        raise subprocess.TimeoutExpired("test", timeout=5)

    monkeypatch.setattr("ragdb.diagnostics.subprocess.run", timeout)
    result = _check_ocr(settings)
    assert result.status == DiagnosticStatus.FAILURE and result.remedy


def test_invalid_appearance_preference_still_opens(tmp_path):
    prefs = QSettings(str(tmp_path / "appearance.ini"), QSettings.Format.IniFormat)
    prefs.setValue("appearance/theme", "unsupported")
    assert ThemeManager(prefs).mode == ThemeMode.SYSTEM
    assert prefs.value("appearance/theme") == "unsupported"


def test_quick_diagnostics_distinguish_package_discovery_from_loading(tmp_path, monkeypatch):
    def no_import(*args, **kwargs):
        pytest.fail("quick diagnostics should not import ML runtimes")

    monkeypatch.setattr("ragdb.diagnostics._check_python_package", no_import)
    config = tmp_path / "defaults.toml"
    config.write_text("[auth]\nurl=''\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["--config", str(config), "doctor", "--quick"])
    assert result.exit_code == 0
    assert "auth.publishable_key" in result.output
    assert "快速检查未验证导入" in result.output


def test_invalid_toml_reports_location_only(tmp_path):
    path = tmp_path / "broken.toml"
    path.write_text("[chat]\nprovider=synthetic-value", encoding="utf-8")
    result = CliRunner().invoke(app, ["--config", str(path), "auth", "status"])
    assert result.exit_code == 2
    assert "第 2 行" in result.output
    assert "synthetic-value" not in result.output


@pytest.mark.parametrize("startup_failure", [True, False])
def test_cli_releases_account_log_on_initialization_failure_or_exit(tmp_path, monkeypatch, startup_failure):
    import logging
    from logging.handlers import RotatingFileHandler

    from ragdb.infrastructure.database import SQLiteDatabase

    config = tmp_path / "library.toml"
    config.write_text(f"[storage]\ndata_dir = '{tmp_path.as_posix()}'\n", encoding="utf8")
    if startup_failure:
        def fail(_self):
            raise OSError("private-diagnostic-data")
        monkeypatch.setattr(SQLiteDatabase, "initialize", fail)
    result = CliRunner().invoke(app, ["--config", str(config), "collection", "list"])
    assert result.exit_code == (6 if startup_failure else 0), result.output
    assert "private-diagnostic-data" not in result.output
    if startup_failure:
        assert "知识库" in result.output and "权限" in result.output
    path = tmp_path / "logs" / "ragdb.log"
    assert path.exists()
    assert not any(isinstance(handler, RotatingFileHandler) and handler.baseFilename == str(path)
                   for handler in logging.getLogger().handlers)
