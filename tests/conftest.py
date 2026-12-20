"""Keep legacy command tests focused on their storage behavior.

Authentication is exercised separately in test_auth_cli.py; existing CLI cases
use a verified test identity and their original temporary data directories.
"""

import os
import sys
from uuid import UUID

import pytest


@pytest.fixture(autouse=True, scope="session")
def isolated_application_environment(tmp_path_factory):
    """Keep default CLI paths, dotenv lookup and credentials away from real libraries."""
    with pytest.MonkeyPatch.context() as overrides:
        overrides.chdir(tmp_path_factory.mktemp("application-cwd"))
        for name in tuple(os.environ):
            if name.upper().startswith("RAGDB_"):
                overrides.delenv(name)
        overrides.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
        overrides.setenv("ANONYMIZED_TELEMETRY", "False")
        yield


@pytest.fixture(autouse=True)
def isolated_desktop(request, monkeypatch):
    """Keep per-test appearance and retired workbenches out of later Qt sessions."""
    qt = sys.modules.get("PySide6.QtWidgets")
    if qt is None:
        yield
        return
    from PySide6.QtCore import QCoreApplication, QEvent, QSettings
    from shiboken6 import ownedByPython

    # Explicit test INI files are untouched. Redirect only the normal fallback,
    # so GUI tests never read or change the signed-in user's registry profile.
    from ragdb.desktop import theme

    def temporary_preferences():
        path = request.getfixturevalue("tmp_path") / "appearance-test.ini"
        return QSettings(str(path), QSettings.Format.IniFormat)

    monkeypatch.setattr(theme, "default_preferences", temporary_preferences)
    application = qt.QApplication.instance()
    existing = set(application.topLevelWidgets()) if application else set()
    yield
    application = qt.QApplication.instance()
    if application:
        for widget in application.topLevelWidgets():
            if widget not in existing and widget.parent() is None and ownedByPython(widget):
                widget.deleteLater()
        # processEvents alone does not drain DeferredDelete between pytest cases.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(autouse=True)
def authenticated_legacy_cli(monkeypatch, request):
    if request.node.get_closest_marker("real_auth"):
        return
    import ragdb.cli as cli
    from ragdb.auth import AuthSession

    class VerifiedTestAuth:
        def __init__(self, _settings):
            pass

        def restore(self):
            return AuthSession(
                UUID("adad7c76-3f69-4c47-a9bb-1b03fef6653c"),
                "verified@example.test", "access", "refresh", 2**31,
            )

        def close(self):
            pass

    monkeypatch.setattr(cli, "AuthService", VerifiedTestAuth)
    monkeypatch.setattr(cli, "account_settings", lambda settings, _user_id: settings)
