"""Verify readable native selections and essential navigation at compact widths."""

import os
from importlib.resources import files

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QListWidget
import pytest

from ragdb.desktop.theme import DARK, LIGHT, ThemeManager
from ragdb.desktop.window import MainWindow, PAGES


APP = QApplication.instance() or QApplication([])


@pytest.mark.parametrize("direction", ["up", "down"])
def test_dropdown_indicators_load_in_desktop_process(direction):
    asset = files("ragdb").joinpath(f"desktop/assets/chevron-{direction}.svg")
    icon = QPixmap(str(asset))
    assert not icon.isNull() and icon.width() == icon.height() == 12


def contrast(left, right):
    def luminance(value):
        def channel(v):
            return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
        color = QColor(value)
        return sum(weight * channel(component) for weight, component in zip(
            (.2126, .7152, .0722), (color.redF(), color.greenF(), color.blueF()), strict=True
        ))
    lo, hi = sorted((luminance(left), luminance(right)))
    return (hi + .05) / (lo + .05)


@pytest.mark.parametrize("mode, colors", [("light", LIGHT), ("dark", DARK)])
def test_selection_contrast_in_both_themes(mode, colors, tmp_path):
    previous, palette = APP.styleSheet(), QPalette(APP.palette())
    manager = ThemeManager(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    manager.set_reduce_motion(True)
    manager.set_mode(mode)
    listing = QListWidget()
    try:
        listing.addItem("选中的集合")
        listing.setCurrentRow(0)
        listing.show()
        APP.processEvents()
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            foreground = listing.palette().color(group, QPalette.ColorRole.HighlightedText)
            background = listing.palette().color(group, QPalette.ColorRole.Highlight)
            assert contrast(foreground, background) >= 4.5
        for token in ("text", "muted", "warning", "success", "danger"):
            assert contrast(colors[token], colors["raised"]) >= 4.5
        assert contrast(colors["primary"], "#ffffff") >= 4.5
    finally:
        listing.close()
        listing.deleteLater()
        APP.setStyleSheet(previous)
        APP.setPalette(palette)


def test_long_collection_name_is_plain_text_and_does_not_move_actions(tmp_path):
    manager = ThemeManager(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    manager.set_reduce_motion(True)
    window = MainWindow(theme_manager=manager)
    window.resize(720, 520)
    window.show()
    try:
        window.navigation.select_page(2)
        name = "<b>" + "中英文档Data" * 20 + "</b>"
        window.collection_context.select("test", name)
        APP.processEvents()
        label = window.top_bar.collection
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert label.text() == name
        assert window.width() == 720
        assert window.top_bar.detail_button.isVisible()
        assert window.top_bar.rect().contains(window.top_bar.detail_button.geometry())
        assert window.navigation.toggle.accessibleName() == "展开导航栏"
        assert all(button.accessibleName() for button in window.navigation.buttons)
    finally:
        window.close()
        window.deleteLater()


def test_compact_navigation_menu_keeps_workspace_width_and_preferences(tmp_path):
    manager = ThemeManager(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    manager.set_reduce_motion(True)
    manager.set_sidebar_collapsed(False)
    window = MainWindow(theme_manager=manager)
    window.resize(720, 520)
    window.show()
    try:
        APP.processEvents()
        sidebar = window.navigation
        sidebar.toggle.click()
        APP.processEvents()
        assert sidebar.collapsed and sidebar.width() == 68
        assert sidebar._compact_menu.isVisible()
        targets = [a for a in sidebar._compact_menu.actions() if not a.isSeparator()]
        assert [action.text() for action in targets] == list(PAGES)
        targets[-1].trigger()
        sidebar._compact_menu.hide()
        assert window.pages.currentIndex() == 6
        assert not manager.sidebar_collapsed()
        window.resize(1280, 720)
        APP.processEvents()
        assert not sidebar.collapsed
    finally:
        window.close()
        window.deleteLater()
