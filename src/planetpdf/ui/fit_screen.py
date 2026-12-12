"""Windows that fit small screens: the part that can grow scrolls, and the window is never taller
than the screen's free space, so its buttons stay where they can be clicked (at 1024 x 768 the Apply
Redactions window's buttons were under the taskbar, and Preferences was taller than the screen;
review 2026-12-11)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QScrollArea, QWidget

MARGIN = 48  # (the window's own title bar and frame)


def scrolling(content: QWidget, parent: QWidget) -> QScrollArea:
    """``content`` in a frameless area that scrolls up and down when it doesn't fit."""
    area = QScrollArea(parent)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    return area


def available_height(widget: QWidget) -> int:
    screen = widget.screen() if widget.screen() is not None else QGuiApplication.primaryScreen()
    return screen.availableGeometry().height() if screen is not None else 10_000


def cap_height(window: QWidget) -> None:
    """No taller than the free space of the screen it's on."""
    window.setMaximumHeight(max(200, available_height(window) - MARGIN))
