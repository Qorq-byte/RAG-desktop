"""Application theme tokens and persisted appearance preferences."""

from enum import StrEnum
from pathlib import Path
from weakref import ref

# Windows' image plugin may load before Qt6Svg.dll is discoverable. Importing
# the module also includes its runtime in the frozen desktop application.
import PySide6.QtSvg  # noqa: F401
from PySide6.QtCore import QObject, QSettings, Signal, Qt
from PySide6.QtGui import QPalette, QColor
from PySide6.QtWidgets import QApplication


class ThemeMode(StrEnum):
    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"


LIGHT = {
    "window": "#f6f7f9",
    "sidebar": "#f0f2f8",
    "panel": "#ffffff",
    "raised": "#f9fafb",
    "text": "#18202b",
    "muted": "#536177",
    "border": "#dce2ea",
    "primary": "#4f46e5",
    "primary_hover": "#4338ca",
    "accent": "#4940ce",
    "accent_soft": "#e4e8ff",
    "danger": "#b92345",
    "success": "#116c4c",
    "warning": "#8b530c",
}
DARK = {
    "window": "#101419",
    "sidebar": "#0b0f14",
    "panel": "#171c23",
    "raised": "#1d242d",
    "text": "#e8edf4",
    "muted": "#a3b0c3",
    "border": "#2a333f",
    "primary": "#5046d6",
    "primary_hover": "#4338ca",
    "accent": "#a6b3ff",
    "accent_soft": "#2a365c",
    "danger": "#ef7171",
    "success": "#55c596",
    "warning": "#e5aa52",
}


def default_preferences() -> QSettings:
    return QSettings("ragdb", "ragdb-gui")


class ThemeManager(QObject):
    changed = Signal(str, bool)

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        app = QApplication.instance()
        self._system_scheme = app.styleHints().colorScheme() if app else Qt.ColorScheme.Unknown
        self._fallback_dark = bool(app and app.style().standardPalette().color(QPalette.ColorRole.Window).lightness() < 128)
        if app:
            app.styleHints().colorSchemeChanged.connect(self._system_scheme_changed)
        self.settings = settings or default_preferences()
        try:
            self.mode = ThemeMode(self.settings.value("appearance/theme", ThemeMode.SYSTEM.value))
        except ValueError:
            self.mode = ThemeMode.SYSTEM
        self.reduce_motion = self.settings.value(
            "appearance/reduce_motion", False, type=bool
        )

    def resolved_mode(self) -> ThemeMode:
        if self.mode is not ThemeMode.SYSTEM:
            return self.mode
        if self._system_scheme == Qt.ColorScheme.Dark:
            return ThemeMode.DARK
        if self._system_scheme == Qt.ColorScheme.Light:
            return ThemeMode.LIGHT
        return ThemeMode.DARK if self._fallback_dark else ThemeMode.LIGHT

    def _system_scheme_changed(self, scheme):
        self._system_scheme = scheme
        app = QApplication.instance()
        owner = getattr(app, "_ragdb_theme_owner", lambda: None)
        if self.mode is ThemeMode.SYSTEM and owner() is self:
            self.apply()

    def set_mode(self, mode: ThemeMode | str) -> None:
        # QVariant converts StrEnum item data to str when read from QComboBox.
        self.mode = ThemeMode(mode)
        self.settings.setValue("appearance/theme", self.mode.value)
        self.apply()

    def set_reduce_motion(self, enabled: bool) -> None:
        self.reduce_motion = enabled
        self.settings.setValue("appearance/reduce_motion", enabled)
        app = QApplication.instance()
        if app and getattr(app, "_ragdb_theme_owner", lambda: None)() is self:
            from ragdb.desktop.wet_paint import install_wet_paint
            install_wet_paint(app, enabled)
        self.changed.emit(self.resolved_mode().value, enabled)

    def sidebar_width(self) -> int:
        """Return the persisted expanded sidebar width within safe bounds."""
        return self._bounded_int("layout/sidebar_width", 236, 160, 400)

    def set_sidebar_width(self, width: int) -> None:
        self.settings.setValue("layout/sidebar_width", max(160, min(400, width)))

    def sidebar_collapsed(self) -> bool:
        return self.settings.value("layout/sidebar_collapsed", False, type=bool)

    def set_sidebar_collapsed(self, collapsed: bool) -> None:
        self.settings.setValue("layout/sidebar_collapsed", collapsed)

    def sidebar_footer_visible(self) -> bool:
        return self.settings.value("layout/sidebar_footer_visible", True, type=bool)

    def set_sidebar_footer_visible(self, visible: bool) -> None:
        self.settings.setValue("layout/sidebar_footer_visible", visible)

    def detail_panel_visible(self) -> bool:
        return self.settings.value("layout/detail_panel_visible", True, type=bool)

    def set_detail_panel_visible(self, visible: bool) -> None:
        self.settings.setValue("layout/detail_panel_visible", visible)

    def _bounded_int(self, key: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(self.settings.value(key, default))
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, value))

    def apply(self) -> None:
        app = QApplication.instance()
        resolved = self.resolved_mode()
        if app is not None:
            app._ragdb_theme_owner = ref(self)
            colors = DARK if resolved is ThemeMode.DARK else LIGHT
            palette = QPalette(app.palette())
            roles = {
                QPalette.ColorRole.Window: "window", QPalette.ColorRole.WindowText: "text",
                QPalette.ColorRole.Base: "panel", QPalette.ColorRole.AlternateBase: "raised",
                QPalette.ColorRole.Text: "text", QPalette.ColorRole.Button: "raised",
                QPalette.ColorRole.ButtonText: "text", QPalette.ColorRole.ToolTipBase: "raised",
                QPalette.ColorRole.ToolTipText: "text", QPalette.ColorRole.Highlight: "accent_soft",
                QPalette.ColorRole.HighlightedText: "text", QPalette.ColorRole.Link: "accent",
                QPalette.ColorRole.PlaceholderText: "muted",
            }
            for role, token in roles.items():
                palette.setColor(role, QColor(colors[token]))
            app.setPalette(palette)
            app.setStyleSheet(build_stylesheet(colors))
            from ragdb.desktop.wet_paint import install_wet_paint
            install_wet_paint(app, self.reduce_motion)
        self.changed.emit(resolved.value, self.reduce_motion)



def build_stylesheet(tokens: dict[str, str]) -> str:
    assets = (Path(__file__).parent / "assets").as_posix()
    return f"""
    * {{ font-family: "Segoe UI", "Microsoft YaHei UI"; color: {tokens["text"]}; }}
    QMainWindow, QWidget#appRoot {{ background: {tokens["window"]}; }}
    QWidget#sidebar {{ background: {tokens["sidebar"]}; border-right: 1px solid {tokens["border"]}; }}
    QLabel[navCount="true"] {{ background: {tokens["primary"]}; color: #ffffff; border-radius: 10px; padding: 1px 4px; font-size: 12px; font-weight: 700; }}
    QLabel[navGroup="true"] {{ color: {tokens["muted"]}; font-size: 12px; font-weight: 650; padding: 6px 10px 3px 10px; }}
    QFrame#navHover {{ background: {tokens["accent_soft"]}; border: none; border-radius: 7px; }}
    QWidget#topBar, QFrame[card="true"], QFrame[resultCard="true"], QWidget#detailPanel {{ background: {tokens["panel"]}; border: 1px solid {tokens["border"]}; border-radius: 10px; }}
    QFrame[resultCard="true"]:hover {{ border-color: {tokens["accent"]}; background: {tokens["raised"]}; }}
    QFrame[resultCard="true"][activeResult="true"] {{ border-color: {tokens["accent"]}; background: {tokens["accent_soft"]}; }}
    QFrame#chatUserBubble {{ background: {tokens["accent_soft"]}; border: none; border-radius: 16px; }}
    QFrame#chatAssistantBubble {{ background: transparent; border: none; }}
    QFrame#chatAssistantBubble QPushButton {{ background: transparent; color: {tokens["muted"]}; border: none; padding: 4px 8px; min-height: 20px; }}
    QFrame#chatAssistantBubble QPushButton:hover {{ background: {tokens["raised"]}; color: {tokens["text"]}; }}
    QTextBrowser#chatMessageText {{ background: transparent; border: none; padding: 0; font-size: 15px; }}
    QScrollArea#conversationView {{ background: transparent; border: none; }}
    QLabel[resultTitle="true"] {{ font-size: 14px; font-weight: 650; }}
    QLabel[muted="true"] {{ color: {tokens["muted"]}; }}
    QLabel[pageTitle="true"] {{ font-size: 24px; font-weight: 650; }}
    QLabel[status="success"] {{ color: {tokens["success"]}; background: {tokens["raised"]}; padding: 3px 8px; border-radius: 8px; }}
    QLabel[status="warning"] {{ color: {tokens["warning"]}; background: {tokens["raised"]}; padding: 3px 8px; border-radius: 8px; }}
    QLabel[status="failure"] {{ color: {tokens["danger"]}; background: {tokens["raised"]}; padding: 3px 8px; border-radius: 8px; }}
    QLabel[status="info"] {{ color: {tokens["muted"]}; padding: 3px 0; }}
    QPushButton, QToolButton {{ background: {tokens["panel"]}; color: {tokens["text"]}; border: 1px solid {tokens["border"]}; border-radius: 7px; padding: 8px 13px; font-weight: 600; }}
    QPushButton:hover, QToolButton:hover {{ background: {tokens["accent_soft"]}; border-color: {tokens["accent"]}; }}
    QPushButton[primary="true"], QToolButton[primary="true"] {{ background: {tokens["primary"]}; color: white; border-color: {tokens["primary"]}; }}
    QPushButton[primary="true"]:hover, QToolButton[primary="true"]:hover,
    QPushButton[wetNear="true"], QToolButton[wetNear="true"] {{ background: {tokens["primary_hover"]}; color: white; }}
    QPushButton:focus, QToolButton:focus {{ border-color: {tokens["accent"]}; outline: none; }}
    QPushButton[danger="true"] {{ color: {tokens["danger"]}; }}
    QPushButton[danger="true"]:hover, QPushButton[danger="true"][wetNear="true"] {{ background: #be123c; color: white; border-color: #be123c; }}
    QWidget#sidebar QPushButton[navItem="true"] {{ text-align: left; padding: 7px 6px 7px 41px; background: transparent; color: {tokens["muted"]}; border: none; font-weight: 400; }}
    QWidget#sidebar QPushButton[navItem="true"]:checked {{ color: {tokens["accent"]}; background: {tokens["accent_soft"]}; font-weight: 650; }}
    QWidget#sidebar QPushButton[navItem="true"]:focus {{ border: 1px solid {tokens["accent"]}; }}
    QWidget#sidebar QToolButton {{ background: transparent; color: {tokens["text"]}; border: none; padding: 0; border-radius: 0; font-weight: 400; }}
    QWidget#sidebar QToolButton:focus {{ border: 2px solid {tokens["accent"]}; }}
    QWidget#sidebar QToolButton#sidebarToggle {{ border-radius: 6px; }}
    QWidget#sidebar QToolButton#sidebarToggle:hover {{ background: {tokens["accent_soft"]}; }}
    QToolButton[themeIcon="true"] {{ padding: 0; background: transparent; }}
    QToolButton[themeIcon="true"]:checked {{ background: {tokens["primary"]}; }}
    QToolButton[themeIcon="true"][wetNear="true"] {{ background: #4f46e5; }}
    QPushButton:disabled, QToolButton:disabled {{ background: {tokens["raised"]}; color: {tokens["muted"]}; border-color: {tokens["border"]}; }}
    QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QTextBrowser, QListWidget, QTableWidget, QTabWidget::pane {{ background: {tokens["panel"]}; border: 1px solid {tokens["border"]}; border-radius: 8px; padding: 7px; selection-color: {tokens["text"]}; selection-background-color: {tokens["accent_soft"]}; }}
    QComboBox::drop-down {{ width: 23px; border: none; }}
    QComboBox::down-arrow {{ image: url("{assets}/chevron-down.svg"); width: 12px; height: 12px; }}
    QComboBox QAbstractItemView {{ background: {tokens["panel"]}; color: {tokens["text"]}; selection-background-color: {tokens["accent_soft"]}; selection-color: {tokens["text"]}; }}
    QAbstractSpinBox {{ background: {tokens["panel"]}; border: 1px solid {tokens["border"]}; border-radius: 7px; padding: 6px 8px; }}
    QAbstractSpinBox:focus {{ border-color: {tokens["accent"]}; }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 22px; border: none; }}
    QAbstractSpinBox::up-arrow {{ image: url("{assets}/chevron-up.svg"); width: 10px; height: 10px; }}
    QAbstractSpinBox::down-arrow {{ image: url("{assets}/chevron-down.svg"); width: 10px; height: 10px; }}
    QMenu {{ background: {tokens["panel"]}; border: 1px solid {tokens["border"]}; padding: 5px; }}
    QMenu::item {{ padding: 7px 18px; border-radius: 5px; }}
    QMenu::item:selected {{ background: {tokens["accent_soft"]}; color: {tokens["text"]}; }}
    QMenu::separator {{ height: 1px; background: {tokens["border"]}; margin: 5px; }}
    QListWidget::item:selected, QTableWidget::item:selected {{ background: {tokens["accent_soft"]}; color: {tokens["text"]}; }}
    QListWidget#collectionList::item {{ padding: 8px 6px; border-radius: 5px; }}
    QProgressBar {{ background: {tokens["border"]}; border: none; border-radius: 2px; }}
    QProgressBar::chunk {{ background: {tokens["primary"]}; border-radius: 2px; }}
    QComboBox:focus, QListWidget:focus, QTableWidget:focus, QPlainTextEdit:focus {{ outline: none; border: 1px solid {tokens["accent"]}; }}
    QTabBar::tab {{ padding: 8px 16px; color: {tokens["muted"]}; border-bottom: 2px solid transparent; }}
    QTabBar::tab:selected {{ color: {tokens["text"]}; border-bottom-color: {tokens["accent"]}; font-weight: 650; }}
    QHeaderView::section {{ background: {tokens["raised"]}; color: {tokens["muted"]}; border: none; border-bottom: 1px solid {tokens["border"]}; padding: 8px; }}
    QLineEdit:focus, QComboBox:focus, QTextEdit:focus {{ border-color: {tokens["accent"]}; }}
    QToolTip {{ background: {tokens["raised"]}; color: {tokens["text"]}; border: 1px solid {tokens["border"]}; padding: 5px; }}
    QMenu#profileMenu {{ background: {tokens["panel"]}; color: {tokens["text"]}; border: 1px solid {tokens["border"]}; border-radius: 16px; padding: 8px; }}
    QMenu#profileMenu::item {{ padding: 0; border-radius: 11px; }}
    QMenu#profileMenu::separator {{ height: 1px; background: {tokens["border"]}; margin: 9px 8px; }}
    """
