"""Виджет и язычок не остаются свёрнутыми.

Кнопки «свернуть» у них нет, но другая программа может свернуть чужие окна.
Без места на панели задач Windows превращает свёрнутое окно в огрызок слева
внизу экрана, и ни язычок, ни виджет там не работают — возвращаем окно сами.
"""

from __future__ import annotations

import ctypes

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

#: Пауза перед возвратом, чтобы не спорить с тем, кто ещё сворачивает окна.
RESTORE_DELAY_MS = 300
_SW_SHOWNOACTIVATE = 4


def restore(widget: QWidget) -> None:
    """Вернуть свёрнутое окно на место, не отбирая фокус."""
    if not (widget.isVisible() and widget.isMinimized()):
        return
    if QGuiApplication.platformName() == "windows":
        ctypes.windll.user32.ShowWindow(int(widget.winId()), _SW_SHOWNOACTIVATE)
    else:
        widget.showNormal()


def restore_later_if_minimized(widget: QWidget, event: QEvent) -> None:
    """Для ``changeEvent``: окно свернули — вернуть чуть позже."""
    if event.type() == QEvent.Type.WindowStateChange and widget.isMinimized():
        QTimer.singleShot(RESTORE_DELAY_MS, widget, lambda: restore(widget))
