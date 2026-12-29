"""Виджет уезжает за край экрана, остаётся «язычок».

Два повода: долгая пауза (вернётся сам, когда заиграет) и ручное
сворачивание (стрелка, двойной клик по обложке, Enter) — тогда остаётся
за краем, пока пользователь его не вернёт.

Три состояния:
  * NORMAL — виджет на своём месте;
  * DOCKED — виджет за краем и скрыт, виден только язычок;
  * PEEK   — навели на язычок: виджет выехал у края, уедет сам.

Настоящая позиция («дом») хранится отдельно и не меняется, пока
пользователь сам не перетащит виджет. Всё на одноразовых таймерах.
"""

from __future__ import annotations

import logging
from enum import Enum
from typing import Optional

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QScreen
from PySide6.QtWidgets import QApplication, QWidget

from ui.anim import ease_in_out_cubic, ease_out_cubic
from ui.theme import (
    DOCK_DWELL_MS,
    DOCK_RETRACT_MS,
    DOCK_SLIDE_MS,
    RING_FILL,
    SHADOW_MARGIN,
    TAB_HEIGHT,
    TAB_IDLE_ALPHA,
    TAB_RADIUS,
    TAB_WIDTH,
)
from ui.winstate import restore_later_if_minimized

logger = logging.getLogger("npw.ui")


class DockState(Enum):
    NORMAL = "normal"
    DOCKED = "docked"
    PEEK = "peek"


def choose_edge(area: QRect, center_x: int, left_free: bool, right_free: bool) -> tuple[bool, bool]:
    """(край правый?, край внешний?) — ближайший боковой край экрана.

    Край, за которым соседний монитор, не подходит: виджет «переехал» бы на
    другой экран. Если соседи с обеих сторон — ближайший край, но без
    сдвига за него (второе значение False).
    """
    nearest_right = center_x >= area.center().x()
    free = {True: right_free, False: left_free}
    if free[nearest_right]:
        return nearest_right, True
    if free[not nearest_right]:
        return not nearest_right, True
    return nearest_right, False


class DockTab(QWidget):
    """Язычок у края экрана. Наведение или клик — показать виджет."""

    peek_requested = Signal()
    #: Пользователь перетащил язычок вдоль края
    moved = Signal()

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowTitle("Now Playing")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.resize(TAB_WIDTH, TAB_HEIGHT)
        self._color = QColor(RING_FILL)
        self._right = True
        self._area = QRect()
        self._hovered = False
        self._press_y: Optional[int] = None
        self._press_top = 0
        self._dragged = False
        # Задержка, чтобы виджет не выскакивал от случайного касания края.
        self._dwell = QTimer(self)
        self._dwell.setSingleShot(True)
        self._dwell.setInterval(DOCK_DWELL_MS)
        self._dwell.timeout.connect(self.peek_requested)

    def place(self, area: QRect, right: bool, center_y: int, color: QColor, on_top: bool) -> None:
        """Прижать к краю ``area`` на высоте ``center_y``."""
        if bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) != on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on_top)
        self._area = QRect(area)
        self._right = right
        self._color = QColor(color)
        self._move_to(center_y - TAB_HEIGHT // 2)
        self.update()

    def center_y(self) -> int:
        return self.y() + TAB_HEIGHT // 2

    def _move_to(self, top: int) -> None:
        x = self._area.right() + 1 - TAB_WIDTH if self._right else self._area.left()
        lowest = max(self._area.top(), self._area.bottom() + 1 - TAB_HEIGHT)
        self.move(x, min(max(top, self._area.top()), lowest))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Скруглён только внутренний край: внешний «уходит» за экран.
        rect = QRectF(self.rect())
        grow = TAB_RADIUS
        rect = rect.adjusted(0, 0, grow, 0) if self._right else rect.adjusted(-grow, 0, 0, 0)
        path = QPainterPath()
        path.addRoundedRect(rect, TAB_RADIUS, TAB_RADIUS)
        color = QColor(self._color)
        color.setAlpha(255 if self._hovered else TAB_IDLE_ALPHA)
        painter.fillPath(path, color)
        painter.end()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        restore_later_if_minimized(self, event)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._dwell.start()
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._dwell.stop()
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._press_y = None
        self._dwell.stop()
        super().hideEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dwell.stop()  # тянут или кликают — решит отпускание
            self._press_y = event.globalPosition().toPoint().y()
            self._press_top = self.y()
            self._dragged = False

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_y is None:
            return
        dy = event.globalPosition().toPoint().y() - self._press_y
        if abs(dy) > 3:
            self._dragged = True
        if self._dragged:
            self._move_to(self._press_top + dy)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._press_y is None:
            return
        self._press_y = None
        if self._dragged:
            self.moved.emit()
        else:
            self.peek_requested.emit()


class DockMixin:
    """Уезжание за край и возвращение (часть NowPlayingWidget)."""

    def _init_dock(self) -> None:
        self._dock_state = DockState.NORMAL
        #: Свёрнут пользователем: воспроизведение его не возвращает.
        self._dock_manual = False
        #: Настоящая позиция окна, пока оно сдвинуто (None — окно дома).
        self._dock_home: Optional[QPoint] = None
        self._dock_screen: Optional[QScreen] = None
        self._dock_right = True
        self._dock_outer = True
        self._dock_center_y = 0
        self._dock_from = QPoint()
        self._dock_to = QPoint()
        self._dock_tab: Optional[DockTab] = None
        self._dock_slide = self._tween(1.0, self._on_dock_slide)
        self._dock_retract = self._timer(self._on_dock_retract)
        QGuiApplication.instance().screenRemoved.connect(self._on_dock_screen_removed)

    @property
    def dock_state(self) -> DockState:
        return self._dock_state

    # -- переходы ------------------------------------------------------------

    def toggle_dock(self) -> None:
        """Убрать за край вручную; выехавший у края — вернуть на место."""
        if self._dock_state is DockState.PEEK:
            self._dock_leave()
            self._sync_pause_timer()
        elif self._dock_state is DockState.NORMAL and self._should_be_visible():
            self._dock_manual = True
            self._set_hover(None)
            self._dock()

    def _dock(self) -> None:
        """NORMAL/PEEK → DOCKED: уехать за край и оставить язычок."""
        if self._dock_home is None:
            self._dock_home = self.pos()
            self._pick_dock_edge()
        self._dock_state = DockState.DOCKED
        self._pause_timer.stop()
        self._dock_retract.stop()
        self._set_volume_open(False)
        logger.info("UI: виджет убран за край (вручную=%s)", self._dock_manual)
        if self._dock_outer:
            self._slide_to(self._dock_hidden_pos(), self._finish_docking)
        else:
            # С обеих сторон мониторы: гаснем на месте, не заезжая на соседний.
            self._forget_mouse()
            self._apply_visibility()

    def _finish_docking(self) -> None:
        if self._dock_state is not DockState.DOCKED:
            return
        self._target_visible = False
        self._forget_mouse()
        self.hide()  # язычок покажет hideEvent → _sync_dock_tab

    def _forget_mouse(self) -> None:
        """Виджет уехал из-под курсора: Qt может не прислать leaveEvent."""
        self._mouse_inside = False
        self._buttons.set(0.0)
        self._hover_mix.set(0.0)
        self._set_cover_hover(False, None)

    def _dock_peek(self) -> None:
        """DOCKED → PEEK: выехать у края на высоте язычка."""
        if self._dock_state is not DockState.DOCKED:
            return
        self._dock_state = DockState.PEEK
        target = self._dock_peek_pos()
        if not self.isVisible():
            self.move(self._dock_hidden_pos() if self._dock_outer else target)
        self._apply_visibility()
        self._sync_dock_tab()
        self._slide_to(target)
        # Если мышь так и не зайдёт на виджет, он уедет обратно.
        self._dock_retract.start(DOCK_RETRACT_MS)

    def _dock_leave(self) -> None:
        """Плавно вернуться домой (музыка заиграла или вернули вручную)."""
        self._dock_manual = False
        self._dock_retract.stop()
        self._dock_state = DockState.NORMAL
        self._sync_dock_tab()
        if self._dock_home is None:
            return
        if self.isVisible():
            self._slide_to(self._dock_home, self._dock_restore)
        else:
            self._dock_restore()

    def _dock_reset(self) -> None:
        """Мгновенно домой (смена настроек, медиа пропало, показ из трея)."""
        self._dock_manual = False
        self._dock_retract.stop()
        self._dock_state = DockState.NORMAL
        self._dock_restore()
        self._sync_dock_tab()

    def _dock_forget(self) -> None:
        """Пользователь сам двигает виджет: новое место и есть дом."""
        if self._dock_home is None:
            return
        self._stop_slide()
        self._dock_manual = False
        self._dock_home = None
        self._watch_dock_screen(None)
        self._dock_retract.stop()
        self._dock_state = DockState.NORMAL
        self._sync_dock_tab()
        self._sync_pause_timer()

    def _dock_restore(self) -> None:
        self._stop_slide()
        home, self._dock_home = self._dock_home, None
        if home is not None:
            self.move(home)
        self._watch_dock_screen(None)

    # -- движение ------------------------------------------------------------

    def _slide_to(self, target: QPoint, on_done=None) -> None:
        self._stop_slide()
        self._dock_to = QPoint(target)
        self._dock_slide.set(0.0)
        # Выезд мягко тормозит, уезд — разгоняется и тормозит.
        ease = ease_in_out_cubic if self._dock_state is DockState.DOCKED else ease_out_cubic
        self._dock_slide.to(1.0, DOCK_SLIDE_MS, ease, on_done=on_done)

    def _stop_slide(self) -> None:
        """Остановить движение там, где окно сейчас."""
        self._dock_from = self.pos()
        self._dock_to = self.pos()
        self._dock_slide.set(1.0)

    def _on_dock_slide(self) -> None:
        t = self._dock_slide.value
        a, b = self._dock_from, self._dock_to
        pos = QPoint(round(a.x() + (b.x() - a.x()) * t), round(a.y() + (b.y() - a.y()) * t))
        if pos != self.pos():
            self.move(pos)

    # -- геометрия -----------------------------------------------------------

    def _pick_dock_edge(self) -> None:
        screen, self._dock_right, self._dock_outer = self._edge_here()
        self._watch_dock_screen(screen)
        self._dock_center_y = self.geometry().center().y()

    def _edge_here(self) -> tuple[QScreen, bool, bool]:
        """(экран, край правый?, край внешний?) для нынешнего места окна."""
        center = self.geometry().center()
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        full = screen.geometry()
        left_free = not self._has_neighbour(screen, QPoint(full.left() - 1, center.y()))
        right_free = not self._has_neighbour(screen, QPoint(full.right() + 1, center.y()))
        return (screen, *choose_edge(full, center.x(), left_free, right_free))

    def _dock_arrow_right(self) -> bool:
        """Куда смотрит стрелка: к краю, а у выехавшего виджета — обратно."""
        if self._dock_state is DockState.PEEK:
            return not self._dock_right
        return self._edge_here()[1]

    def _dock_area(self) -> QRect:
        screen = self._dock_screen or QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def _dock_top(self) -> int:
        area = self._dock_area()
        lowest = max(area.top(), area.bottom() + 1 - self.height())
        return min(max(self._dock_center_y - self.height() // 2, area.top()), lowest)

    def _dock_peek_pos(self) -> QPoint:
        """У края: карточка вплотную, поле под тень — за экраном."""
        area = self._dock_area()
        margin = round(SHADOW_MARGIN * self._effective_scale())
        if self._dock_right:
            return QPoint(area.right() + 1 - self.width() + margin, self._dock_top())
        return QPoint(area.left() - margin, self._dock_top())

    def _dock_hidden_pos(self) -> QPoint:
        area = self._dock_area()
        x = area.right() + 1 if self._dock_right else area.left() - self.width()
        return QPoint(x, self._dock_top())

    # -- язычок --------------------------------------------------------------

    def _sync_dock_tab(self) -> None:
        """Язычок виден, только когда виджет убран за край и не скрыт совсем."""
        want = (
            self._dock_state is DockState.DOCKED
            and not self.isVisible()
            and not (self._user_hidden or self._dismissed)
            # Свёрнутый вручную без плеера: язычок остаётся, если виджет
            # не настроен прятаться «без медиа».
            and (self._has_media or (self._dock_manual and not self.settings.hide_when_no_media))
        )
        if not want:
            if self._dock_tab is not None:
                self._dock_tab.hide()
            return
        if self._dock_tab is None:
            self._dock_tab = DockTab()
            self._dock_tab.peek_requested.connect(self._dock_peek)
            self._dock_tab.moved.connect(self._on_dock_tab_moved)
        self._dock_tab.place(
            self._dock_area(),
            self._dock_right,
            self._dock_center_y,
            self._ring_color(),
            self.settings.always_on_top,
        )
        self._dock_tab.show()

    def _on_dock_tab_moved(self) -> None:
        self._dock_center_y = self._dock_tab.center_y()

    # -- события -------------------------------------------------------------

    def _dock_busy(self) -> bool:
        """Пользователь сейчас работает с виджетом — не уезжать."""
        return bool(
            self._mouse_inside
            or self._dragging
            or self._resizing
            or self._volume_dragging
            or self._key_peek.isActive()
            or QApplication.activePopupWidget() is not None
            or QApplication.activeModalWidget() is not None
        )

    def _on_dock_retract(self) -> None:
        if self._dock_state is not DockState.PEEK:
            return
        if self._dock_busy():
            self._dock_retract.start(DOCK_RETRACT_MS)
            return
        self._dock()

    def _watch_dock_screen(self, screen: Optional[QScreen]) -> None:
        old, self._dock_screen = self._dock_screen, screen
        if old is screen:
            return
        if old is not None:
            try:
                old.availableGeometryChanged.disconnect(self._on_dock_geometry_changed)
            except (RuntimeError, TypeError):
                logger.debug("экран уже удалён", exc_info=True)
        if screen is not None:
            screen.availableGeometryChanged.connect(self._on_dock_geometry_changed)

    def _on_dock_geometry_changed(self, *_args) -> None:
        # Сменилось разрешение или панель задач: язычок — к новому краю.
        self._sync_dock_tab()

    def _on_dock_screen_removed(self, screen: QScreen) -> None:
        if screen is not self._dock_screen or self._dock_home is None:
            return
        # Монитор с язычком отключили — вернуть виджет на оставшийся экран.
        home = QPoint(self._dock_home)
        self._dock_screen = None
        self._dock_reset()
        self.restore_position(home.x(), home.y())
        self._apply_visibility()
        self._sync_pause_timer()
