"""Main desktop workbench window."""

from PySide6.QtCore import QObject, QPoint, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from ragdb.desktop.pages import CollectionsPage, OverviewPage
from ragdb.desktop.study_pages import ArtifactsPage, ChatPage, SearchPage
from ragdb.desktop.operations_page import OperationsPage
from ragdb.desktop.model_settings_page import ModelSettingsPage
from ragdb.desktop.components import DetailPanel
from ragdb.desktop.navigation import SidebarWidget, TopBar
from ragdb.desktop.theme import ThemeManager
from ragdb.desktop.chat_widgets import ConversationView
from ragdb.desktop.profile import ProfileDialog, ProfileStore, add_profile_menu_row


PAGES = ("概览", "集合与资料", "检索", "问答", "学习产物", "任务与诊断", "模型设置")


class CollectionContext(QObject):
    changed = Signal(object, str, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.collection_id = None
        self.collection_name = ""
        self.generation = 0
        self.locked = False

    def select(self, collection_id, name: str) -> None:
        if self.locked:
            return
        self.collection_id, self.collection_name = collection_id, name
        self.generation += 1
        self.changed.emit(collection_id, name, self.generation)


class MainWindow(QMainWindow):
    closed = Signal()
    logout_requested = Signal()
    account_deletion_requested = Signal(str)

    def __init__(self, runtime=None, theme_manager: ThemeManager | None = None,
                 session=None) -> None:
        super().__init__()
        self.runtime = runtime
        self._runtime_closed = False
        self.account_busy = False
        self.session = session
        self.account_email = session.email if session is not None else ""
        account_dir = getattr(getattr(runtime, "settings", None), "storage", None)
        self.profile_store = ProfileStore(account_dir.data_dir if account_dir is not None else None)
        self.theme_manager = theme_manager or ThemeManager()
        self.setWindowTitle("ragdb 学习工作台")
        self.setMinimumSize(720, 520)
        self.resize(1280, 800)
        self.collection_context = CollectionContext(self)
        self.navigation = SidebarWidget(
            self.theme_manager.reduce_motion,
            expanded_width=self.theme_manager.sidebar_width(),
            collapsed=self.theme_manager.sidebar_collapsed(),
            footer_visible=self.theme_manager.sidebar_footer_visible(),
        )
        self.pages = QStackedWidget()
        self.pages.setMinimumWidth(0)
        self.detail_panel = DetailPanel()
        self._page_details = {}
        self._detail_dialog = None
        self._detail_panel_preference = self.theme_manager.detail_panel_visible()
        self._narrow_layout = False
        self.details = self.detail_panel.content
        self.top_bar = TopBar(self.theme_manager)
        self.collection_context.changed.connect(
            lambda _id, name, _generation: self.navigation.collection.setText(name)
        )
        self.collection_context.changed.connect(self.top_bar.set_collection)
        self.collection_context.changed.connect(lambda *_: self.refresh_navigation_counts())
        for index, name in enumerate(PAGES):
            if runtime is not None and index == 0:
                page = OverviewPage(runtime)
                self.overview_page = page
                page.action_requested.connect(self._overview_action)
                self.collection_context.changed.connect(page.show_collection)
                self.pages.addWidget(page)
                continue
            if runtime is not None and index == 1:
                page = CollectionsPage(runtime)
                self.collections_page = page
                page.collection_selected.connect(self.collection_context.select)
                page.busy_changed.connect(self._refresh_task_status)
                page.records_changed.connect(self.overview_page.refresh)
                self.pages.addWidget(page)
                continue
            if runtime is not None and index in (2, 3, 4):
                page_type = {2: SearchPage, 3: ChatPage, 4: ArtifactsPage}[index]
                page = page_type(runtime)
                if index == 3:
                    self.chat_page = page
                    page.busy_changed.connect(self._chat_busy_changed)
                    page.collection_switch_requested.connect(self.choose_chat_collection)
                if index == 4:
                    self.artifacts_page = page
                    page.count_changed.connect(self.refresh_navigation_counts)
                self.collection_context.changed.connect(page.set_collection)
                page.details_requested.connect(lambda text, owner=page: self._show_page_details(owner, text))
                if index in (2, 4):
                    page.busy_changed.connect(self._refresh_task_status)
                    page.details_cleared.connect(lambda owner=page: self._clear_page_details(owner))
                    items = page.results if index == 2 else page.items
                    items.itemActivated.connect(self._open_hidden_details)
                self.pages.addWidget(page)
                continue
            if runtime is not None and index == 5:
                page = OperationsPage(runtime)
                self.operations_page = page
                page.busy_changed.connect(self._refresh_task_status)
                self.collection_context.changed.connect(page.set_collection)
                self.collections_page.records_changed.connect(page.refresh)
                self.pages.addWidget(page)
                continue
            if runtime is not None and index == 6:
                page = ModelSettingsPage(runtime)
                self.model_settings_page = page
                page.busy_changed.connect(self._refresh_task_status)
                self.pages.addWidget(page)
                continue
            page = QWidget()
            layout = QVBoxLayout(page)
            title = QLabel(name)
            title.setObjectName("pageTitle")
            layout.addWidget(title)
            layout.addStretch()
            self.pages.addWidget(page)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.pages)
        splitter.addWidget(self.detail_panel)
        splitter.setStretchFactor(1, 0)
        splitter.setStretchFactor(0, 1)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(12, 10, 12, 10)
        content_layout.addWidget(self.top_bar)
        content_layout.addWidget(splitter, 1)
        root = QWidget()
        root.setObjectName("appRoot")
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self.navigation)
        root_layout.addWidget(content, 1)
        self.setCentralWidget(root)
        self.navigation.page_selected.connect(self.select_page)
        self._create_profile_menu()
        self.navigation.user_collapsed_changed.connect(
            self.theme_manager.set_sidebar_collapsed
        )
        self.navigation.width_adjusted.connect(self.theme_manager.set_sidebar_width)
        self.navigation.footer_visibility_changed.connect(self.theme_manager.set_sidebar_footer_visible)
        self.theme_manager.changed.connect(self.navigation.update_motion_preference)
        self.navigation.update_motion_preference(self.theme_manager.resolved_mode().value, self.theme_manager.reduce_motion)
        self.top_bar.detail_toggled.connect(self.toggle_detail_preference)
        self.detail_panel.closed.connect(self.close_detail_preference)
        self._shortcuts = self._create_shortcuts()
        self.navigation.select_page(0)
        self.navigation_count_timer = QTimer(self)
        self.navigation_count_timer.setInterval(2000)
        self.navigation_count_timer.timeout.connect(self.refresh_navigation_counts)
        self.refresh_navigation_counts()
        self._apply_responsive_layout()
        self.statusBar().showMessage("就绪")
        self.logout_button = QPushButton("退出登录")
        self.logout_button.setAccessibleName("退出当前账号")
        self.logout_button.clicked.connect(self.logout_requested.emit)
        self.statusBar().addPermanentWidget(self.logout_button)

    def _create_profile_menu(self) -> None:
        self.profile_menu = QMenu(self)
        self.profile_menu.setObjectName("profileMenu")
        self.profile_menu.setMinimumWidth(284)
        self.profile_action, self.profile_row = add_profile_menu_row(
            self.profile_menu, "个人资料", "profile"
        )
        self.model_action, self.model_row = add_profile_menu_row(
            self.profile_menu, "模型", "model"
        )
        self.settings_action, self.settings_row = add_profile_menu_row(
            self.profile_menu, "设置", "settings"
        )
        self.profile_menu.addSeparator()
        self.signout_action, self.signout_row = add_profile_menu_row(
            self.profile_menu, "退出登录", "logout", danger=True
        )
        self.profile_action.triggered.connect(self.open_profile)
        self.model_action.triggered.connect(lambda: self.navigation.select_page(6))
        self.settings_action.triggered.connect(self.open_account_settings)
        self.signout_action.triggered.connect(self.logout_requested.emit)
        self.profile_menu.aboutToShow.connect(self._refresh_profile_menu)
        self.profile_menu.aboutToShow.connect(lambda: self.navigation.profile_button.set_menu_open(True))
        self.profile_menu.aboutToHide.connect(lambda: self.navigation.profile_button.set_menu_open(False))
        # This manager outlives the account window. A QObject slot disconnects
        # automatically when a previous account's widget tree is destroyed.
        self.theme_manager.changed.connect(self._refresh_profile_menu)
        self.navigation.profile_requested.connect(self._show_profile_menu)
        self._refresh_profile_button()
        self._refresh_profile_menu()

    def _refresh_profile_button(self) -> None:
        self.navigation.profile_button.set_profile(
            self.profile_store.load(), self.account_email, self.profile_store.avatar()
        )

    @Slot()
    def _refresh_profile_menu(self) -> None:
        dark = self.theme_manager.resolved_mode().value == "dark"
        for row in (self.profile_row, self.model_row, self.settings_row, self.signout_row):
            row.set_dark_mode(dark)
        settings = getattr(self.runtime, "settings", None)
        if settings is not None:
            from ragdb.desktop.model_settings_page import model_caption
            self.model_row.set_value(model_caption(settings.chat))
        else:
            self.model_row.set_value("")

    def _show_profile_menu(self) -> None:
        button = self.navigation.profile_button
        point = button.mapToGlobal(QPoint(0, button.height() + 4))
        screen = QApplication.screenAt(point) or QApplication.primaryScreen()
        if screen is not None:
            bounds = screen.availableGeometry()
            width = self.profile_menu.sizeHint().width()
            height = self.profile_menu.sizeHint().height()
            point.setX(max(bounds.left() + 8, min(point.x(), bounds.right() - width - 8)))
            if point.y() + height > bounds.bottom() - 8:
                point.setY(button.mapToGlobal(QPoint(0, 0)).y() - height - 4)
        self.profile_menu.popup(point)

    def open_profile(self) -> None:
        dialog = ProfileDialog(self.profile_store, self.account_email, self)
        dialog.saved.connect(lambda _profile: self._refresh_profile_button())
        dialog.exec()

    def open_account_settings(self) -> None:
        from ragdb.desktop.account_settings import AccountSettingsDialog

        auth_settings = getattr(getattr(self.runtime, "settings", None), "auth", None)
        dialog = AccountSettingsDialog(self.theme_manager, self.account_email,
                                       auth_settings, self)
        dialog.logout_requested.connect(self.logout_requested.emit)
        dialog.delete_requested.connect(self.account_deletion_requested.emit)
        dialog.exec()

    def select_page(self, index: int) -> None:
        if self._detail_dialog is not None:
            self._detail_dialog.reject()
        self.pages.setCurrentIndex(index)
        self._render_details(self.detail_panel)
        self.top_bar.set_page(PAGES[index])
        self._apply_detail_visibility(index in (2, 3, 4))
        self.refresh_navigation_counts()

    def _show_page_details(self, page, text: str) -> None:
        if not text:
            self._clear_page_details(page)
            return
        self._page_details[page] = text
        if self.pages.currentWidget() is page:
            self._render_details(self.detail_panel)
            if isinstance(page, ChatPage):
                self._open_hidden_details()
            elif self._detail_dialog is not None and self._detail_dialog.isVisible():
                self._render_details(self._dialog_panel)

    def _clear_page_details(self, page) -> None:
        self._page_details.pop(page, None)
        if self.pages.currentWidget() is page:
            self._render_details(self.detail_panel)
            if self._detail_dialog is not None:
                self._detail_dialog.reject()

    def _render_details(self, panel: DetailPanel) -> None:
        page = self.pages.currentWidget()
        title, hint = {
            2: ("检索原文", "选择检索结果后查看原文和匹配信息。"),
            3: ("回答引用", "点击回答下方的引用查看来源。"),
            4: ("产物引用", "选择学习产物后查看引用来源。"),
        }.get(self.pages.currentIndex(), ("详情", ""))
        query = page.query.text().strip() if isinstance(page, SearchPage) else ""
        panel.content.setPlaceholderText(hint)
        panel.show_text(self._page_details.get(page, ""), title, query)

    def _open_hidden_details(self) -> None:
        if not self.detail_panel.isHidden() or self.account_busy:
            return
        if self._detail_dialog is None:
            self._detail_dialog = QDialog(self)
            self._dialog_panel = DetailPanel()
            self._dialog_panel.closed.connect(self._detail_dialog.reject)
            layout = QVBoxLayout(self._detail_dialog)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self._dialog_panel)
        self._render_details(self._dialog_panel)
        self._dialog_panel.show()
        self._detail_dialog.setWindowTitle(self._dialog_panel.title.text())
        self._detail_dialog.resize(min(self.width() - 48, 640), min(self.height() - 64, 600))
        self._detail_dialog.open()

    def _overview_action(self, action: str) -> None:
        page = {"ask": 3, "search": 2, "settings": 6}.get(action, 1)
        self.navigation.select_page(page)
        if page == 1:
            library = self.collections_page
            if library._import_in_flight or not library.isEnabled():
                return
            if action == "create":
                library.create_collection()
            elif action == "import":
                library.import_file()
        elif page == 2:
            self.pages.widget(2).query.setFocus()
        elif page == 3:
            self.chat_page.question.setFocus()

    def refresh_navigation_counts(self) -> None:
        if self.runtime is None:
            return
        try:
            total = self.runtime.collections.count()
            self.navigation.collection_count.setText(str(total))
            self.navigation.collection_count.setToolTip(f"知识集合总数：{total}")
        except Exception:
            self.navigation.collection_count.setText("—")
            self.navigation.collection_count.setToolTip("知识集合数量暂不可用")
        collection_id = self.collection_context.collection_id
        if collection_id is None:
            self.navigation.buttons[4].set_count(None)
            return
        try:
            self.navigation.buttons[4].set_count(
                self.runtime.artifacts.count_for_collection(collection_id)
            )
        except Exception:
            self.navigation.buttons[4].set_count(None)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_navigation_counts()
        self.navigation_count_timer.start()

    def hideEvent(self, event) -> None:
        self.navigation_count_timer.stop()
        super().hideEvent(event)

    def _chat_busy_changed(self, busy):
        self.collection_context.locked = busy
        self.collections_page.setEnabled(not busy)
        self._refresh_task_status()

    def _refresh_task_status(self) -> None:
        messages = []
        if self.collection_context.locked:
            messages.append("正在回答问题")
        for index, message in (
            (1, "正在导入资料"), (2, "正在检索"), (4, "正在生成产物"), (5, "正在诊断"),
        ):
            page = self.pages.widget(index)
            if getattr(page, "_tasks", None) or getattr(page, "_import_in_flight", False):
                messages.append(message)
        label = self.top_bar.task_status
        settings = getattr(self, "model_settings_page", None)
        if settings is not None and settings.busy:
            messages.append({
                "test": "正在测试连接", "rebuild": "正在重建索引", "models": "正在获取模型",
                "clear": "正在清除密钥", "reload": "正在加载配置",
            }.get(settings._action, "正在保存配置"))
        label.setText(messages[0] if messages else "后台空闲")
        label.setToolTip("、".join(messages))

    def choose_chat_collection(self):
        if self.chat_page.busy or self.collection_context.locked:
            return
        try:
            collections = list(self.runtime.collections.list_all())
        except Exception:
            self.chat_page.feedback.setText("读取知识集合失败，请稍后重试。")
            return
        if not collections:
            self.navigation.select_page(1)
            self.collections_page.feedback.setText("暂无知识集合，请先点击“新建集合”。")
            return
        current = next((index for index, collection in enumerate(collections)
                        if collection.id == self.collection_context.collection_id), 0)
        name, accepted = QInputDialog.getItem(
            self, "切换提问集合", "选择知识集合", [item.name for item in collections], current, False,
        )
        if not accepted or self.chat_page.busy or self.collection_context.locked:
            return
        selected = next((item for item in collections if item.name == name), None)
        if selected is None:
            return
        try:
            if selected.id == self.collection_context.collection_id:
                # Keep retry tokens valid when the user confirms the same collection.
                current_collection = next((item for item in self.runtime.collections.list_all()
                                           if item.id == selected.id), None)
                if current_collection is not None and current_collection.name == self.collection_context.collection_name:
                    self.chat_page.question.setFocus()
                    return
            found = self.collections_page.refresh(selected_id=selected.id)
        except Exception:
            self.chat_page.feedback.setText("刷新知识集合失败，请稍后重试。")
            return
        if not found:
            self.chat_page.feedback.setText("所选集合已不存在，请重新选择。")
            return
        self.chat_page.question.setFocus()

    def toggle_detail_preference(self) -> None:
        if self._narrow_layout:
            self._open_hidden_details()
            return
        self.set_detail_preference(not self._detail_panel_preference)

    def close_detail_preference(self) -> None:
        self.set_detail_preference(False)

    def set_detail_preference(self, visible: bool) -> None:
        self._detail_panel_preference = visible
        self.theme_manager.set_detail_panel_visible(visible)
        self._apply_detail_visibility(self.pages.currentIndex() in (2, 3, 4))

    def _apply_detail_visibility(self, page_supports_details: bool) -> None:
        self.top_bar.detail_button.setVisible(page_supports_details)
        action = "打开详情" if self._narrow_layout else "显示或隐藏详情面板"
        self.top_bar.detail_button.setToolTip(action)
        self.top_bar.detail_button.setAccessibleName(action)
        if not self._narrow_layout and self._detail_dialog is not None:
            self._detail_dialog.reject()
        self.detail_panel.setVisible(
            page_supports_details
            and self._detail_panel_preference
            and not self._narrow_layout
        )

    def _apply_responsive_layout(self) -> None:
        narrow = self.width() < 1100
        compact = self.width() < 900
        self._narrow_layout = narrow
        self.navigation.compact_navigation = narrow
        if narrow:
            self.navigation.set_collapsed(True, animated=False)
        else:
            self.navigation.set_collapsed(self.theme_manager.sidebar_collapsed(), animated=False)
        for page in (self.pages.widget(index) for index in range(self.pages.count())):
            setter = getattr(page, "set_compact", None)
            if setter is not None:
                setter(compact)
        self._apply_detail_visibility(self.pages.currentIndex() in (2, 3, 4))

    def _create_shortcuts(self) -> tuple[QShortcut, ...]:
        shortcuts = []
        for index in range(len(PAGES)):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(
                lambda target=index: self._select_page_from_shortcut(target)
            )
            shortcuts.append(shortcut)
        toggle = QShortcut(QKeySequence("Ctrl+B"), self)
        toggle.activated.connect(self._toggle_sidebar_from_shortcut)
        shortcuts.append(toggle)
        return tuple(shortcuts)

    def _can_use_window_shortcut(self) -> bool:
        return not isinstance(QApplication.focusWidget(), (QTextEdit, ConversationView))

    def _select_page_from_shortcut(self, index: int) -> None:
        if self._can_use_window_shortcut():
            self.navigation.select_page(index)

    def _toggle_sidebar_from_shortcut(self) -> None:
        if self._can_use_window_shortcut():
            self.navigation.toggle_collapsed()

    def handle_escape(self) -> bool:
        if self.detail_panel.isVisible():
            self.close_detail_preference()
            return True
        modal = QApplication.activeModalWidget()
        if isinstance(modal, QDialog):
            modal.reject()
            return True
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.handle_escape():
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout()

    def has_pending_work(self) -> bool:
        """Include superseded requests, whose widgets no longer look busy."""
        for index in range(self.pages.count()):
            page = self.pages.widget(index)
            if (getattr(page, "busy", False) or getattr(page, "_tasks", None)
                    or getattr(page, "_import_in_flight", False)):
                return True
        operations = getattr(self, "operations_page", None)
        if operations and (operations.index_maintenance.busy or operations.backup.busy):
            return True
        return any(getattr(dialog, "_task", None) is not None for dialog in self.findChildren(QDialog))

    def cancel_pending_work(self) -> None:
        chat = getattr(self, "chat_page", None)
        if chat and chat.busy:
            chat.cancel()
        collections = getattr(self, "collections_page", None)
        if collections and collections._import_in_flight:
            collections.cancel_import()
        settings = getattr(self, "model_settings_page", None)
        if settings and settings.busy and settings._action == "rebuild":
            settings.cancel_rebuild()

    def set_workspace_locked(self, locked: bool, message: str) -> None:
        if locked:
            self.profile_menu.hide()
            for dialog in self.findChildren(QDialog):
                if dialog.isVisible():
                    dialog.reject()
                    dialog.hide()
            self.navigation_count_timer.stop()
        else:
            self.navigation_count_timer.start()
        self.setEnabled(not locked)
        self.centralWidget().setVisible(not locked)
        self.logout_button.setVisible(not locked)
        self.statusBar().showMessage(message)

    def release_runtime(self) -> None:
        if self._runtime_closed:
            return
        self._runtime_closed = True
        if hasattr(self.runtime, "close"):
            self.runtime.close()

    def closeEvent(self, event) -> None:
        if self.account_busy:
            self.statusBar().showMessage("正在处理账号请求，请等待完成。")
            event.ignore()
            return
        if self.has_pending_work():
            self.cancel_pending_work()
            self.statusBar().showMessage("后台任务尚未结束，请等待完成后关闭窗口。")
            event.ignore()
            return
        self.release_runtime()
        self.closed.emit()
        event.accept()
