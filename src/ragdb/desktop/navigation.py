"""Animated sidebar and top bar for the desktop workbench."""

from random import choice
from html import escape

from PySide6.QtCore import QEasingCurve, Property, QPropertyAnimation, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QEnterEvent, QKeyEvent, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStyleOptionButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ragdb.desktop.theme import ThemeManager, ThemeMode, DARK, LIGHT
from ragdb.desktop.sidebar_fan import FanCarousel
from ragdb.desktop.profile import ProfileButton


NAV_GROUPS = (
    ("知识库", (("⌂", "概览", 0), ("▤", "集合与资料", 1), ("⌕", "检索", 2))),
    ("学习", (("◇", "问答", 3), ("☆", "学习产物", 4))),
    ("系统", (("⚙", "任务与诊断", 5),)),
)


class NavButton(QPushButton):
    hovered = Signal(object)
    # Readable light/dark variants, intentionally excluding the old blue.
    LINE_COLORS = (
        ("#b45309", "#fbbf24"), ("#15803d", "#4ade80"),
        ("#a21caf", "#e879f9"), ("#be123c", "#fb7185"),
        ("#7e22ce", "#c084fc"), ("#b93815", "#fb923c"),
    )

    def __init__(self, icon_text: str, label: str, page: int) -> None:
        super().__init__(label)
        self.icon_text, self.label, self.page = icon_text, label, page
        self._collapsed = False
        self._count = None
        self._line_index = choice(range(len(self.LINE_COLORS)))
        self.dark_mode = False
        self.setCheckable(True)
        self.setCursor(QtCursor.pointing())
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.setAccessibleDescription(f"切换到{label}页面")
        self.setFixedHeight(40)
        self.setProperty("navItem", True)
        self.count_badge = QLabel(self)
        self.count_badge.setProperty("navCount", True)
        self.count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.count_badge.hide()

    def set_count(self, count: int | None) -> None:
        self._count = count
        self.setToolTip(self.label if count is None else f"{self.label} · {count}")
        if count is None:
            self.count_badge.hide()
            return
        value = str(count)
        if self.count_badge.text() == value and not self.count_badge.isHidden():
            return
        self.count_badge.setMinimumWidth(0)
        self.count_badge.setMaximumWidth(16777215)
        self.count_badge.setText(value)
        self.count_badge.adjustSize()
        self.count_badge.setFixedSize(max(24, self.count_badge.width() + 8), 22)
        self._place_count_badge()
        self.count_badge.setVisible(not self._collapsed)

    def _place_count_badge(self) -> None:
        self.count_badge.move(self.width() - self.count_badge.width() - 9,
                              (self.height() - self.count_badge.height()) // 2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_count_badge()

    def randomize_indicator(self):
        self._line_index = choice([i for i in range(len(self.LINE_COLORS)) if i != self._line_index])
        self.update()

    @property
    def indicator_color(self):
        return QColor(self.LINE_COLORS[self._line_index][int(self.dark_mode)])

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self.setText(self.icon_text if collapsed else self.label)
        self.count_badge.setVisible(not collapsed and self._count is not None)

    def initStyleOption(self, option: QStyleOptionButton) -> None:
        super().initStyleOption(option)
        # The text of a collapsed item remains available to assistive tools,
        # while the visible icon is drawn independently of installed fonts.
        if getattr(self, "_collapsed", False):
            option.text = ""

    def enterEvent(self, event: QEnterEvent) -> None:
        self.hovered.emit(self)
        super().enterEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.isChecked():
            painter.setPen(QPen(self.indicator_color, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(2, 12, 2, self.height() - 12)
        tokens = DARK if self.dark_mode else LIGHT
        color = QColor(tokens["accent" if self.isChecked() else "muted"])
        painter.setPen(QPen(color, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        painter.translate((self.width() - 20) // 2 if self._collapsed else 12, (self.height() - 20) // 2)
        if self.page == 0:
            for x in (2, 12):
                for y in (2, 12):
                    painter.drawRoundedRect(QRectF(x, y, 6, 6), 1.4, 1.4)
        elif self.page == 1:
            for x in (2, 6, 10):
                painter.drawLine(x, 3, x, 17)
            painter.drawLine(14, 4, 18, 17)
        elif self.page == 2:
            painter.drawEllipse(QRectF(2, 2, 12, 12))
            painter.drawLine(13, 13, 18, 18)
        elif self.page == 3:
            painter.drawRoundedRect(QRectF(1.5, 2, 17, 13), 4, 4)
            painter.drawLine(6, 15, 4, 18)
            painter.drawLine(4, 18, 10, 15)
            painter.drawLine(6, 8, 14, 8)
        elif self.page == 4:
            painter.drawRoundedRect(QRectF(3, 2, 14, 16), 2, 2)
            for y, width in ((6, 13), (10, 13), (14, 10)):
                painter.drawLine(7, y, width, y)
        else:
            painter.drawLine(1, 10, 5, 10)
            painter.drawLine(5, 10, 8, 3)
            painter.drawLine(8, 3, 12, 17)
            painter.drawLine(12, 17, 15, 10)
            painter.drawLine(15, 10, 19, 10)


class QtCursor:
    @staticmethod
    def pointing():
        return Qt.CursorShape.PointingHandCursor

    @staticmethod
    def horizontal_resize():
        return Qt.CursorShape.SizeHorCursor

    @staticmethod
    def arrow():
        return Qt.CursorShape.ArrowCursor


class SidebarResizeHandle(QToolButton):
    resize_started = Signal(int)
    resized = Signal(int)
    resize_finished = Signal()
    width_adjusted_by_key = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("wetPaintDisabled", True)
        self.setCursor(QtCursor.horizontal_resize())
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("拖拽或使用左右方向键调整导航栏宽度")
        self.setAccessibleName("调整导航栏宽度")
        self.setAccessibleDescription("拖拽，或按左右方向键调整导航栏宽度")
        self.setStyleSheet("border: none; background: transparent;")

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.resize_started.emit(int(event.globalPosition().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.resized.emit(int(event.globalPosition().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.resize_finished.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Left:
            self.width_adjusted_by_key.emit(-8)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Right:
            self.width_adjusted_by_key.emit(8)
            event.accept()
            return
        super().keyPressEvent(event)


class SidebarWidget(QWidget):
    page_selected = Signal(int)
    collapsed_changed = Signal(bool)
    user_collapsed_changed = Signal(bool)
    width_adjusted = Signal(int)
    footer_visibility_changed = Signal(bool)
    profile_requested = Signal()

    def __init__(
        self,
        reduce_motion: bool = False,
        expanded_width: int = 236,
        collapsed: bool = False,
        footer_visible: bool = True,
    ) -> None:
        super().__init__()
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._collapsed = False
        self._footer_visible = footer_visible
        self._expanded_width = self._clamp_width(expanded_width)
        self._resizing = False
        self._resize_origin_x = 0
        self._resize_origin_width = self._expanded_width
        self.reduce_motion = reduce_motion
        self.setMouseTracking(True)
        self.setToolTip("拖拽右侧边缘以调整导航栏宽度")
        self.set_sidebar_width(self._expanded_width)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 14, 12, 14)
        layout.setSpacing(5)
        self.profile_button = ProfileButton(self)
        self.profile_button.clicked.connect(self.profile_requested)
        layout.addWidget(self.profile_button)
        top = QHBoxLayout()
        self.collection_count = QLabel("0")
        self.collection_count.setProperty("navCount", True)
        self.collection_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.collection_count.setMinimumSize(24, 22)
        self.collection_count.setToolTip("知识集合总数")
        self.toggle = QToolButton()
        self.toggle.setObjectName("sidebarToggle")
        self.toggle.setFixedSize(32, 30)
        self.toggle.setArrowType(Qt.ArrowType.LeftArrow)
        self.toggle.setToolTip("折叠导航")
        self.toggle.setAccessibleName("折叠导航栏")
        self.toggle.clicked.connect(self.toggle_collapsed)
        self._compact_menu = QMenu(self)
        self.compact_navigation = False
        self.collection_caption = QLabel("知识集合")
        self.collection_caption.setProperty("muted", True)
        top.addWidget(self.collection_caption)
        top.addWidget(self.collection_count)
        top.addStretch()
        top.addWidget(self.toggle)
        layout.addLayout(top)
        self.collection = QLabel("未选择集合", self)
        self.collection.setTextFormat(Qt.TextFormat.PlainText)
        self.collection.setProperty("muted", True)
        self.collection.hide()
        layout.addSpacing(8)
        self.group_labels, self.buttons = [], []
        for group, items in NAV_GROUPS:
            heading = QLabel(group.upper())
            heading.setProperty("navGroup", True)
            self.group_labels.append(heading)
            layout.addWidget(heading)
            for icon, label, page in items:
                button = NavButton(icon, label, page)
                button.clicked.connect(
                    lambda _checked=False, target=page: self.select_page(target)
                )
                button.hovered.connect(self.move_highlight)
                self.buttons.append(button)
                layout.addWidget(button)
            layout.addSpacing(8)
        self.buttons[4].count_badge.setToolTip("当前集合的学习产物数量")
        layout.addStretch(1)
        self.footer = FanCarousel(self, reduce_motion=reduce_motion)
        layout.addWidget(self.footer, 3)
        self.footer_toggle = QToolButton(self)
        self.footer_toggle.setCursor(QtCursor.pointing())
        self.footer_toggle.setMinimumHeight(30)
        self.footer_toggle.clicked.connect(self.toggle_footer)
        layout.addWidget(self.footer_toggle)
        self._update_footer()
        self.resize_handle = SidebarResizeHandle()
        self.resize_handle.setParent(self)
        self.resize_handle.resize_started.connect(self._start_resize)
        self.resize_handle.resized.connect(self._resize_to)
        self.resize_handle.resize_finished.connect(self._finish_resize)
        self.resize_handle.width_adjusted_by_key.connect(self._adjust_width_by_key)
        self.highlight = QFrame(self)
        self.highlight.setObjectName("navHover")
        self.highlight.lower()
        self.highlight.hide()
        self.hover_animation = QPropertyAnimation(self.highlight, b"geometry", self)
        self.hover_animation.setDuration(170)
        self.hover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.width_animation = QPropertyAnimation(self, b"sidebarWidth", self)
        self.width_animation.setDuration(190)
        self.width_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.select_page(0)
        for button in self.buttons:
            action = self._compact_menu.addAction(button.label)
            action.triggered.connect(lambda _=False, page=button.page: self.select_page(page))
        self._compact_menu.addSeparator()
        self._compact_menu.addAction("模型设置").triggered.connect(lambda: self.select_page(6))
        if collapsed:
            self.set_collapsed(True)

    @staticmethod
    def _clamp_width(width: int) -> int:
        return max(160, min(400, width))

    def get_sidebar_width(self) -> int:
        return self.width()

    def set_sidebar_width(self, value: int) -> None:
        self.setMinimumWidth(value)
        self.setMaximumWidth(value)

    sidebarWidth = Property(int, get_sidebar_width, set_sidebar_width)

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def select_page(self, page: int) -> None:
        for button in self.buttons:
            button.setChecked(button.page == page)
            if button.page == page:
                button.randomize_indicator()
        self.page_selected.emit(page)

    def move_highlight(self, button: NavButton) -> None:
        point = button.mapTo(self, button.rect().topLeft())
        target = QRect(10, point.y(), self.width() - 20, button.height())
        self.highlight.show()
        if self.reduce_motion:
            self.highlight.setGeometry(target)
        else:
            self.hover_animation.stop()
            self.hover_animation.setStartValue(self.highlight.geometry())
            self.hover_animation.setEndValue(target)
            self.hover_animation.start()

    def toggle_collapsed(self) -> None:
        # An expanded sidebar would push the compact workbench off screen.
        if self._collapsed and self.compact_navigation:
            self._compact_menu.popup(self.toggle.mapToGlobal(self.toggle.rect().topRight()))
            return
        collapsed = not self._collapsed
        self.set_collapsed(collapsed)
        self.user_collapsed_changed.emit(collapsed)

    def set_collapsed(self, collapsed: bool, *, animated: bool = True) -> None:
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        self._update_footer()
        target = 68 if collapsed else self._expanded_width
        self.profile_button.set_collapsed(collapsed)
        self.collection_count.setVisible(not collapsed)
        self.collection_caption.setVisible(not collapsed)
        self.resize_handle.setVisible(not collapsed)
        self.toggle.setArrowType(Qt.ArrowType.RightArrow if collapsed else Qt.ArrowType.LeftArrow)
        self.toggle.setToolTip("展开导航" if collapsed else "折叠导航")
        self.toggle.setAccessibleName("展开导航栏" if collapsed else "折叠导航栏")
        for label in self.group_labels:
            label.setVisible(not collapsed)
        for button in self.buttons:
            button.set_collapsed(collapsed)
        if self.reduce_motion or not animated:
            self.width_animation.stop()
            self.set_sidebar_width(target)
        else:
            self.width_animation.stop()
            self.width_animation.setStartValue(self.width())
            self.width_animation.setEndValue(target)
            self.width_animation.start()
        self.collapsed_changed.emit(collapsed)

    @property
    def footer_visible(self):
        return self._footer_visible

    def _update_footer(self):
        self.footer.setVisible(self._footer_visible and not self._collapsed)
        label = "移除底部卡片" if self._footer_visible else "添加底部卡片"
        self.footer_toggle.setText(("−" if self._footer_visible else "+") if self._collapsed else label)
        self.footer_toggle.setToolTip(label)
        self.footer_toggle.setAccessibleName(label)

    def toggle_footer(self):
        self._footer_visible = not self._footer_visible
        self._update_footer()
        self.footer_visibility_changed.emit(self._footer_visible)

    def update_motion_preference(self, _mode, reduce_motion):
        self.reduce_motion = reduce_motion
        self.profile_button.set_dark_mode(_mode == ThemeMode.DARK.value)
        self.footer.canvas.set_reduce_motion(reduce_motion)
        self.footer.set_dark_mode(_mode == ThemeMode.DARK.value)
        for button in self.buttons:
            button.dark_mode = _mode == ThemeMode.DARK.value
            button.update()
        colors = DARK if _mode == ThemeMode.DARK.value else LIGHT
        self.footer_toggle.setStyleSheet(f"""
            QToolButton {{ background: transparent; color: {colors['muted']}; border: 1px solid transparent; border-radius: 6px; padding: 3px 6px; font-size: 12px; }}
            QToolButton:hover {{ background: {colors['raised']}; color: {colors['text']}; }}
            QToolButton:focus {{ border-color: {colors['accent']}; }}
        """)
        if reduce_motion:
            self.width_animation.stop()
            self.set_sidebar_width(68 if self._collapsed else self._expanded_width)
            self.hover_animation.stop()

    def set_expanded_width(self, width: int) -> None:
        self._expanded_width = self._clamp_width(width)
        if not self._collapsed:
            self.set_sidebar_width(self._expanded_width)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._is_resize_edge(event):
            self._start_resize(int(event.globalPosition().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resizing:
            self._resize_to(int(event.globalPosition().x()))
            event.accept()
            return
        self.setCursor(
            QtCursor.horizontal_resize() if self._is_resize_edge(event) else QtCursor.arrow()
        )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._resizing and event.button() == Qt.MouseButton.LeftButton:
            self._finish_resize()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _is_resize_edge(self, event: QMouseEvent) -> bool:
        return not self._collapsed and event.position().x() >= self.width() - 10

    def _start_resize(self, global_x: int) -> None:
        self._resizing = True
        self._resize_origin_x = global_x
        self._resize_origin_width = self._expanded_width

    def _resize_to(self, global_x: int) -> None:
        self.set_expanded_width(
            self._resize_origin_width + global_x - self._resize_origin_x
        )

    def _finish_resize(self) -> None:
        self._resizing = False
        self.width_adjusted.emit(self._expanded_width)

    def _adjust_width_by_key(self, delta: int) -> None:
        self.set_expanded_width(self._expanded_width + delta)
        self.width_adjusted.emit(self._expanded_width)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resize_handle.setGeometry(self.width() - 8, 0, 8, self.height())


class TopBar(QWidget):
    detail_toggled = Signal()

    def __init__(self, theme_manager: ThemeManager) -> None:
        super().__init__()
        self.setObjectName("topBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 8, 10, 8)
        self.title = QLabel("当前集合")
        self.title.setProperty("muted", True)
        self.collection = QLabel("未选择集合")
        self.collection.setTextFormat(Qt.TextFormat.PlainText)
        self.collection.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.collection.setProperty("resultTitle", True)
        self.task_status = QLabel("后台空闲")
        self.task_status.setProperty("muted", True)
        from ragdb.desktop.theme_switcher import ThemeSwitcher
        self.theme = ThemeSwitcher(theme_manager)
        self.detail_button = QToolButton()
        self.detail_button.setProperty("wetPaintEnabled", True)
        self.detail_button.setText("详情")
        self.detail_button.setToolTip("显示或隐藏详情面板")
        self.detail_button.setAccessibleName("显示或隐藏详情面板")
        self.detail_button.clicked.connect(self.detail_toggled)
        layout.addWidget(self.title)
        layout.addWidget(self.collection, 1)
        layout.addWidget(self.task_status)
        layout.addWidget(self.theme)
        layout.addWidget(self.detail_button)

    def set_page(self, title: str) -> None:
        self.setAccessibleName(f"{title}工具栏")

    def set_collection(self, _collection_id, name: str, _generation: int) -> None:
        self.collection.setText(name)
        self.collection.setToolTip(escape(name))
