"""Desktop entry point and account lifecycle."""

import argparse
import os
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox

from ragdb.auth import AuthError, AuthService, account_settings, delete_local_account_data
from ragdb.config import load_settings
from ragdb.desktop.auth_page import AuthPage
from ragdb.desktop.startup import WelcomeWindow
from ragdb.desktop.theme import ThemeManager
from ragdb.desktop.workers import BackgroundTask
from ragdb.logging import close_file_handlers, configure_logging


def load_startup_settings(config_path: Path):
    """Allow repair in place without replacing the file or displaying raw values."""
    while True:
        try:
            return load_settings(config_path=config_path)
        except Exception as error:
            from ragdb.diagnostics import configuration_error

            choice = QMessageBox.critical(
                None, "无法读取配置",
                f"{configuration_error(error)}\n"
                "请检查所选 TOML 配置文件、.env 和环境变量。\n"
                "可在外部修正后选择“重试”。现有配置未被修改。",
                QMessageBox.StandardButton.Retry | QMessageBox.StandardButton.Close,
                QMessageBox.StandardButton.Close,
            )
            if choice != QMessageBox.StandardButton.Retry:
                return None


class WorkbenchSession(QObject):
    """Keep one verified identity attached to its workbench until all jobs retire."""

    signed_out = Signal()

    def __init__(self, window, settings, session):
        super().__init__(window)
        self.window = window
        self.settings = settings
        self.session = session
        self._task = None
        self._leaving = False
        self._recovery_message = ""
        self.timer = QTimer(self)
        self.timer.setInterval(5 * 60 * 1000)
        self.timer.timeout.connect(self.verify)
        self.timer.start()
        self._drain = QTimer(self)
        self._drain.setInterval(50)
        self._drain.timeout.connect(self._finish_when_idle)
        window.logout_requested.connect(self.logout)
        window.account_deletion_requested.connect(self.delete_account)
        window.closed.connect(self.timer.stop)

    def _start(self, action, operation):
        def run():
            try:
                return operation()
            except AuthError:
                raise
            except Exception:
                # Provider exceptions can include credentials and response bodies.
                raise RuntimeError("账号操作失败，请检查网络和系统凭据后重试。") from None

        self.window.account_busy = True
        self._task = BackgroundTask(action, run)
        self._task.signals.succeeded.connect(self._succeeded)
        self._task.signals.failed.connect(self._failed)
        QThreadPool.globalInstance().start(self._task)

    def _lock(self, message):
        self.timer.stop()
        self._leaving = True
        self.window.account_busy = True
        self.window.set_workspace_locked(True, message)
        self.window.cancel_pending_work()

    def _refresh(self):
        auth = AuthService(self.settings.auth)
        try:
            return auth.restore()
        finally:
            auth.close()

    @Slot()
    def verify(self):
        if not self._task and not self._leaving:
            self._start("verify", self._refresh)

    @Slot()
    def logout(self):
        if self._leaving:
            return
        self._lock("正在退出登录，等待后台任务结束…")
        # A simultaneous verification may rotate the saved session. Wait for it
        # before clearing credentials, otherwise it could sign us back in.
        if not self._task:
            self._sign_out()

    def _sign_out(self):
        def sign_out():
            auth = AuthService(self.settings.auth)
            try:
                auth.sign_out(self.session)
            finally:
                auth.close()

        self._start("logout", sign_out)

    @Slot(str)
    def delete_account(self, code: str):
        if self._leaving or self._task or self.window.has_pending_work():
            self.window.statusBar().showMessage("请先结束正在进行的任务，再注销账号。")
            return
        self._lock("正在验证注销请求…")

        def remove():
            auth = AuthService(self.settings.auth)
            warnings = []
            try:
                verified = auth.restore()
                if verified.user_id != self.session.user_id:
                    return None
                auth.delete_account(verified, code)
                try:
                    auth.sign_out()
                except Exception:
                    warnings.append("本机登录凭据未能清除，请在系统凭据库中手工移除。")
                return warnings
            finally:
                try:
                    auth.close()
                except Exception:
                    # A failed transport shutdown must not undo an already
                    # confirmed deletion or overwrite an authentication error.
                    warnings.append("认证连接关闭异常，请重新启动应用。")

        # Keep the runtime and log open until deletion is confirmed. A rejected
        # OTP must return the user to the same working session.
        self._start("delete", remove)

    @Slot(object, object)
    def _succeeded(self, action, result):
        self._task = None
        if action == "recover":
            if result.user_id != self.session.user_id:
                self._finish_when_idle()
                return
            self.session = result
            self._leaving = False
            self.window.account_busy = False
            self.window.set_workspace_locked(False, self._recovery_message)
            self._recovery_message = ""
            self.timer.start()
            return
        if action == "verify" and result.user_id == self.session.user_id:
            self.session = result
            if self._leaving:
                self._sign_out()
            else:
                self.window.account_busy = False
            return
        if action == "delete" and result is not None:
            try:
                self.window.release_runtime()
            except Exception:
                close_file_handlers()
                QMessageBox.warning(
                    self.window, "账号已删除",
                    "服务端账号已删除，本机仍有资源未能关闭。请关闭应用后手动检查本机账号目录。",
                )
                self._finish_when_idle()
                return
            close_file_handlers()

            def clean_local():
                try:
                    delete_local_account_data(self.settings.storage.data_dir, self.session.user_id)
                except OSError:
                    result.append("本机账号资料未能完全删除，请手工检查该账号的数据目录。")
                return result

            self._start("cleanup", clean_local)
            return
        if action in ("verify", "delete"):
            self._lock("登录账号已变更，正在关闭旧工作台…")
        elif action == "cleanup" and result:
            QMessageBox.warning(self.window, "账号已删除", "服务端账号已删除。" + " ".join(result))
        self._finish_when_idle()

    @Slot(object, str)
    def _failed(self, action, error):
        self._task = None
        if action == "verify":
            if self._leaving:
                self._sign_out()
                return
            self._lock("登录状态无法验证，正在关闭工作台…")
            self._finish_when_idle()
        elif action == "cleanup":
            # Server-side deletion has already succeeded. Never reopen this account.
            QMessageBox.warning(self.window, "账号已删除", "服务端账号已删除，请检查本机资料是否清除。")
            self._finish_when_idle()
        elif action == "recover":
            self._finish_when_idle()
        else:
            # A rejected OTP is recoverable only while this same identity is
            # still valid. Never unlock stale content on credential-store errors.
            self._recovery_message = error
            self._start("recover", self._refresh)

    @Slot()
    def _finish_when_idle(self):
        if self.window.has_pending_work():
            if not self._drain.isActive():
                self._drain.start()
            return
        self._drain.stop()
        self.window.account_busy = False
        if self.window.close():
            close_file_handlers()
            self.signed_out.emit()


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG 知识库桌面工作台")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    options, _ = parser.parse_known_args()
    application = QApplication.instance() or QApplication(sys.argv)
    theme_manager = ThemeManager()
    theme_manager.apply()
    exit_after_ms = os.environ.get("RAGDB_GUI_TEST_EXIT_MS")
    while True:
        settings = load_startup_settings(options.config)
        if settings is None:
            return 2
        state = {"again": False, "session": None}

        def accepted(session):
            state["session"] = session

        def create_runtime():
            from ragdb.runtime import ApplicationRuntime

            auth = AuthService(settings.auth)
            try:
                verified = auth.restore()
            finally:
                auth.close()
            if verified.user_id != state["session"].user_id:
                raise RuntimeError("登录账号已变更，请重新打开工作台。")
            state["session"] = verified
            runtime_settings = account_settings(settings, verified.user_id)
            sensitive_values = [
                secret.get_secret_value()
                for secret in (runtime_settings.embedding.cloud_api_key, runtime_settings.chat.cloud_api_key)
                if secret is not None
            ]
            configure_logging(
                runtime_settings.log_level,
                runtime_settings.storage.data_dir / "logs" / "ragdb.log",
                sensitive_values,
            )
            try:
                return ApplicationRuntime.from_config(options.config, settings=runtime_settings)
            except Exception:
                close_file_handlers()
                raise

        def restart():
            state["again"] = True
            application.quit()

        def create_workbench(runtime, manager):
            from ragdb.desktop.window import MainWindow

            workbench = MainWindow(runtime, manager, session=state["session"])
            workbench.account = WorkbenchSession(workbench, settings, state["session"])
            workbench.account.signed_out.connect(restart)
            return workbench

        window = WelcomeWindow(
            theme_manager, runtime_factory=create_runtime,
            workbench_factory=create_workbench,
            auth_page_factory=lambda: AuthPage(
                settings.auth, reduce_motion=theme_manager.reduce_motion
            ),
            on_authenticated=accepted,
        )
        window.show()
        if exit_after_ms:
            QTimer.singleShot(int(exit_after_ms), application.quit)
        application.setQuitOnLastWindowClosed(True)
        result = application.exec()
        application.setQuitOnLastWindowClosed(False)
        close_file_handlers()
        if not state["again"]:
            return result
        window.workbench.deleteLater()
        window.deleteLater()


if __name__ == "__main__":
    raise SystemExit(main())
