import os
import subprocess
import sys
import textwrap

import pytest


def test_workbench_layout_under_scaled_display() -> None:
    script = textwrap.dedent(
        """
        from PySide6.QtWidgets import QApplication
        from ragdb.desktop.window import MainWindow

        app = QApplication([])
        window = MainWindow()
        window.show()
        window.resize(768, 768)
        app.processEvents()
        assert window.navigation.collapsed
        assert window.navigation.width() == 68, window.navigation.width()
        assert window.detail_panel.isHidden()
        assert window.pages.width() >= 650, window.pages.width()
        window.close()
        app.processEvents()
        """
    )
    environment = os.environ.copy()
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_SCALE_FACTOR": "1.5",
        "QT_AUTO_SCREEN_SCALE_FACTOR": "0",
    })
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=os.getcwd(),
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode:
        pytest.fail(f"scaled Qt layout check failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")
