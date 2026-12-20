"""Account transitions must not race the active desktop or its background jobs."""

import os
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox

from ragdb.auth import AuthError, AuthSession
from ragdb.config import AppSettings
from ragdb.desktop import app as desktop
from ragdb.desktop.auth_page import AuthPage
from ragdb.desktop.startup import WelcomeWindow
from ragdb.desktop.theme import ThemeManager
from ragdb.desktop.window import MainWindow
from ragdb.runtime import ApplicationRuntime


APP = QApplication.instance() or QApplication([])


def wait_until(predicate):
    deadline = monotonic() + 6
    while not predicate() and monotonic() < deadline:
        QTest.qWait(5)
    assert predicate()


@pytest.fixture
def theme(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = ThemeManager(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    manager.set_reduce_motion(True)
    return manager


@pytest.fixture
def window(tmp_path, theme):
    runtime = ApplicationRuntime.from_config(
        tmp_path / "config.toml", settings=AppSettings(storage={"data_dir": tmp_path / "data"})
    )
    collection = runtime.collection_service().create("测试")
    widget = MainWindow(runtime, theme)
    widget.collections_page.refresh(selected_id=collection.id)
    widget.show()
    yield widget
    widget.close()
    APP.processEvents()


def test_bad_startup_settings_can_retry_without_disclosing_values(theme, tmp_path, monkeypatch):
    config = tmp_path / "broken.toml"
    config.write_text('[chat]\nprovider="private-marker"', encoding="utf-8")
    messages = []

    def retry(_parent, _title, message, buttons, default):
        messages.append(message)
        assert buttons & QMessageBox.StandardButton.Retry
        assert default == QMessageBox.StandardButton.Close
        assert "private-marker" in config.read_text(encoding="utf-8")
        config.write_text('[chat]\nprovider="local"', encoding="utf-8")
        return QMessageBox.StandardButton.Retry

    monkeypatch.setattr(QMessageBox, "critical", retry)
    settings = desktop.load_startup_settings(config)
    assert settings.chat.provider == "local"
    assert len(messages) == 1 and "private-marker" not in messages[0]
    config.write_text("[invalid", encoding="utf-8")
    monkeypatch.setattr(QMessageBox, "critical", lambda *_: QMessageBox.StandardButton.Close)
    assert desktop.load_startup_settings(config) is None
    assert config.read_text(encoding="utf-8") == "[invalid"


def test_failed_workbench_construction_releases_unclaimed_runtime(theme):
    closed = Event()

    def fail(*_):
        raise RuntimeError("private-marker")

    welcome = WelcomeWindow(
        theme, runtime_factory=lambda: SimpleNamespace(close=closed.set), workbench_factory=fail,
    )
    welcome.show()
    try:
        welcome.page.enter_button.click()
        wait_until(lambda: not welcome.busy)
        assert closed.is_set()
        assert welcome.page.enter_button.isEnabled()
        assert "private-marker" not in welcome.page.feedback.text()
    finally:
        welcome.close()


def test_registration_email_stays_bound_to_pending_request(theme):
    started, release = Event(), Event()
    requests = []

    class Auth:
        def __init__(self, _):
            pass

        def request_email_code(self, email):
            requests.append(email)
            started.set()
            assert release.wait(5)

        def close(self):
            pass

    page = AuthPage(AppSettings().auth, auth_factory=Auth, reduce_motion=True)
    page.show()
    try:
        page.register_tab.click()
        page.register_email.setText("first@example.invalid")
        page.send_button.click()
        assert started.wait(2)
        page.register_email.setText("second@example.invalid")
        page._send()
    finally:
        release.set()
        wait_until(lambda: not page.busy)
        page.close()
    assert requests == ["first@example.invalid"]
    assert "first@example.invalid" in page.description.text()
    assert page.code.isEnabled()


def test_switching_auth_flows_discards_previous_codes_and_visible_passwords(theme):
    page = AuthPage(AppSettings().auth, reduce_motion=True)
    try:
        page.login_eye.click()
        page.login_password.setText("old secret")
        page.register_tab.click()
        assert page.login_password.echoMode() == QLineEdit.EchoMode.Password
        assert page.login_password.text() == ""
        page.code.setText("123456")
        page.new_password.setText("new secret")
        page.confirm_password.setText("new secret")
        page.new_eye.click()
        page.login_tab.click()
        assert not any(widget.text() for widget in (page.code, page.new_password, page.confirm_password))
        assert page.new_password.echoMode() == QLineEdit.EchoMode.Password
    finally:
        page.close()


@pytest.mark.parametrize("size", [(640, 480), (720, 520), (800, 600), (1280, 720)])
def test_login_links_and_feedback_fit_the_window(theme, size):
    page = AuthPage(AppSettings().auth, reduce_motion=True)
    page.resize(*size)
    page.status.setText("登录状态无效，请重新登录。")
    page.show()
    APP.processEvents()
    try:
        assert page.size().toTuple() == size
        for control in (page.login_button, page.restore_button, page.forgot_button, page.status):
            assert control.visibleRegion().boundingRect().size() == control.size()
            assert control.height() >= control.fontMetrics().height()
    finally:
        page.close()


def test_close_never_releases_runtime_while_superseded_search_is_running(window, monkeypatch):
    started, release, closed = Event(), Event(), Event()

    def search(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr(window.runtime, "search_service", lambda: SimpleNamespace(search=search))
    monkeypatch.setattr(window.runtime, "close", closed.set)
    page = window.pages.widget(2)
    page.query.setText("旧请求")
    page.search_button.click()
    try:
        assert started.wait(2)
        window.collection_context.select(None, "未选择集合")
        assert not window.close()
        assert not closed.is_set()
    finally:
        release.set()
        wait_until(lambda: not page._tasks)
    assert window.close()
    assert closed.is_set()


@pytest.mark.parametrize("action", ["logout", "expired"])
def test_retiring_session_hides_content_then_closes_after_chat_finishes(window, monkeypatch, action):
    started, release, retired, closed = Event(), Event(), Event(), Event()
    user = AuthSession(uuid4(), "a@example.invalid", "access", "refresh", 2**31)

    class Auth:
        def __init__(self, _):
            pass

        def restore(self):
            raise AuthError("登录状态无效")

        def sign_out(self, current):
            assert current == user

        def close(self):
            pass

    def ask(*args, should_cancel, **kwargs):
        started.set()
        assert release.wait(5)
        assert should_cancel()
        raise RuntimeError("已停止")

    monkeypatch.setattr(desktop, "AuthService", Auth)
    monkeypatch.setattr(window.runtime, "answer_service", lambda: SimpleNamespace(ask=ask))
    monkeypatch.setattr(window.runtime, "close", closed.set)
    controller = desktop.WorkbenchSession(window, window.runtime.settings, user)
    controller.signed_out.connect(retired.set)
    window.select_page(3)
    chat = window.chat_page
    chat.question.setPlainText("不应继续显示的提问")
    chat.ask_button.click()
    try:
        assert started.wait(2)
        if action == "logout":
            window.logout_button.click()
        else:
            controller.verify()
        wait_until(lambda: not window.isEnabled())
        assert not chat.transcript.isVisible()
        assert not closed.is_set()
        assert not window.close()
        assert not retired.is_set()
    finally:
        release.set()
        wait_until(lambda: not chat.busy)
    wait_until(retired.is_set)
    assert closed.is_set()
    assert not window.isVisible()


@pytest.mark.parametrize("action", ["logout", "delete"])
def test_account_request_failure_restores_same_live_workspace(window, monkeypatch, action):
    user = AuthSession(uuid4(), "a@example.invalid", "access", "refresh", 2**31)
    closed = Event()

    class Auth:
        def __init__(self, _):
            pass

        def restore(self):
            return user

        def sign_out(self, *_):
            raise AuthError("退出失败")

        def delete_account(self, *_):
            raise AuthError("验证码已失效")

        def close(self):
            pass

    monkeypatch.setattr(desktop, "AuthService", Auth)
    monkeypatch.setattr(window.runtime, "close", closed.set)
    controller = desktop.WorkbenchSession(window, window.runtime.settings, user)
    if action == "logout":
        window.logout_requested.emit()
    else:
        window.account_deletion_requested.emit("123456")
    wait_until(lambda: window.isEnabled() and window.logout_button.isEnabled())
    assert not closed.is_set()
    assert window.centralWidget().isVisible()
    assert controller.timer.isActive()
    assert "退出失败" in window.statusBar().currentMessage() or "验证码" in window.statusBar().currentMessage()


def test_account_deletion_releases_runtime_and_log_before_local_cleanup(window, monkeypatch):
    user = AuthSession(uuid4(), "a@example.invalid", "access", "refresh", 2**31)
    events = []

    class Auth:
        def __init__(self, _):
            pass

        def restore(self):
            return user

        def delete_account(self, current, code):
            assert current == user and code == "123456"
            events.append("remote")

        def sign_out(self):
            events.append("vault")

        def close(self):
            pass

    monkeypatch.setattr(desktop, "AuthService", Auth)
    monkeypatch.setattr(window.runtime, "close", lambda: events.append("runtime"))
    monkeypatch.setattr(desktop, "close_file_handlers", lambda: events.append("logs"))
    monkeypatch.setattr(desktop, "delete_local_account_data", lambda *_: events.append("local"))
    controller = desktop.WorkbenchSession(window, window.runtime.settings, user)
    controller.signed_out.connect(lambda: events.append("done"))
    window.account_deletion_requested.emit("123456")
    wait_until(lambda: "done" in events)
    assert events.index("remote") < events.index("runtime") < events.index("local")
    assert events.index("remote") < events.index("logs") < events.index("local")
    assert events.count("runtime") == 1
    assert not window.isVisible()


@pytest.mark.parametrize("action", ["expired-delete", "expired-logout", "changed-delete"])
def test_invalid_session_never_unlocks_or_deletes_on_failed_account_action(window, monkeypatch, action):
    user = AuthSession(uuid4(), "a@example.invalid", "access", "refresh", 2**31)
    started, release, retired = Event(), Event(), Event()
    calls = []

    class Auth:
        def __init__(self, _):
            pass

        def restore(self):
            started.set()
            assert release.wait(5)
            if action == "changed-delete":
                return AuthSession(uuid4(), "other@example.invalid", "other-access", "other-refresh", 2**31)
            raise AuthError("登录状态已过期")

        def sign_out(self, *_):
            raise AuthError("系统凭据库无法清除")

        def delete_account(self, *_):
            calls.append("remote-delete")

        def close(self):
            pass

    monkeypatch.setattr(desktop, "AuthService", Auth)
    monkeypatch.setattr(desktop, "delete_local_account_data", lambda *_: calls.append("local-delete"))
    controller = desktop.WorkbenchSession(window, window.runtime.settings, user)
    controller.signed_out.connect(retired.set)
    try:
        if action == "expired-logout":
            controller.verify()
            assert started.wait(2)
            controller.logout()
        else:
            controller.delete_account("123456")
            assert started.wait(2)
        assert not window.centralWidget().isVisible()
    finally:
        release.set()
    wait_until(lambda: retired.is_set() or window.isEnabled())
    assert retired.is_set() and not window.isVisible()
    assert calls == []


def test_disposed_window_does_not_receive_another_accounts_theme_change(theme, monkeypatch):
    window = MainWindow(theme_manager=theme)
    updates = []
    monkeypatch.setattr(window, "_refresh_profile_menu", lambda: updates.append("stale-window"))
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    theme.set_reduce_motion(False)
    assert not updates


@pytest.mark.parametrize("failure", ["transport", "runtime", "filesystem"])
def test_confirmed_deletion_with_cleanup_error_cannot_reopen_old_account(window, monkeypatch, failure):
    user = AuthSession(uuid4(), "a@example.invalid", "access", "refresh", 2**31)
    calls = []
    warnings = []
    retired = Event()

    class Auth:
        def __init__(self, _):
            pass

        def restore(self):
            return user

        def delete_account(self, verified, code):
            calls.append("remote")

        def sign_out(self):
            calls.append("vault")

        def close(self):
            if failure == "transport":
                raise OSError("private marker")

    def close():
        calls.append("runtime")
        if failure == "runtime":
            raise RuntimeError("private marker")

    def cleanup(*_):
        calls.append("filesystem")
        if failure == "filesystem":
            raise OSError("private marker")

    monkeypatch.setattr(desktop, "AuthService", Auth)
    monkeypatch.setattr(window.runtime, "close", close)
    monkeypatch.setattr(desktop, "delete_local_account_data", cleanup)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    controller = desktop.WorkbenchSession(window, window.runtime.settings, user)
    controller.signed_out.connect(retired.set)
    controller.delete_account("123456")
    wait_until(retired.is_set)
    assert not window.isVisible() and not window.isEnabled()
    assert calls == ["remote", "vault", "runtime"] + ([] if failure == "runtime" else ["filesystem"])
    assert len(warnings) == 1 and "private marker" not in warnings[0]
