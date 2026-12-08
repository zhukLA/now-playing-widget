"""Геометрия виджета: размеры, масштаб, прямоугольники, прилипание к краям."""

from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize
from PySide6.QtGui import QFontMetrics, QGuiApplication, QScreen

from settings import clamp_scale
from ui.theme import (
    BUTTON_GAP,
    BUTTON_NAMES,
    BUTTON_SIZE,
    CLOSE_SIZE,
    COVER_MARGIN,
    COVER_SIZE,
    GRIP_SIZE,
    MINI_BUTTONS,
    MINI_SIZE,
    MINI_SWITCH_SCALE,
    RING_MARGIN,
    RING_RADIUS,
    RING_SIZE,
    RING_WIDTH,
    SECONDARY_GAP,
    SECONDARY_SIZE,
    SHADOW_MARGIN,
    SNAP_DISTANCE,
    TEXT_LEFT,
    TEXT_RIGHT_MARGIN,
    VOLUME_ICON_SIZE,
    VOLUME_POPUP_H,
    VOLUME_POPUP_W,
    WINDOW_SIZE,
)


class LayoutMixin:
    """Размеры, масштаб, прямоугольники элементов и положение окна."""

    @property
    def scale(self) -> float:
        return self._scale

    @property
    def mini(self) -> bool:
        return self._mini

    def _effective_scale(self) -> float:
        return 1.0 if self._mini else self._scale

    def _logical_size(self) -> QSize:
        return MINI_SIZE if self._mini else WINDOW_SIZE

    def _apply_size(self) -> None:
        s = self._effective_scale()
        size = self._logical_size()
        self.resize(round(size.width() * s), round(size.height() * s))

    def _to_device(self, rect: QRect) -> QRect:
        """Логический прямоугольник → координаты окна (с учётом масштаба)."""
        s = self._effective_scale()
        return QRect(
            math.floor(rect.x() * s) - 1,
            math.floor(rect.y() * s) - 1,
            math.ceil(rect.width() * s) + 3,
            math.ceil(rect.height() * s) + 3,
        )

    def _to_logical(self, point: QPointF | QPoint) -> QPoint:
        s = self._effective_scale()
        return QPoint(round(point.x() / s), round(point.y() / s))

    def set_display_mode(
        self, scale: float, mini: bool, *, notify: bool = True, clamp: bool = True
    ) -> None:
        """Размер: ``scale`` от MIN_SCALE до 1.0 (максимум) или мини-режим."""
        scale = clamp_scale(scale)
        mini = bool(mini)
        if scale == self._scale and mini == self._mini:
            return
        self._dock_reset()  # новый размер — с настоящего места, а не от края
        self._scale = scale
        self._mini = mini
        self._apply_size()
        if clamp:
            self._clamp_to_screen()
        self._set_volume_open(False)
        self._sync_pause_timer()
        self._sync_ring_timer()
        self._restart_marquee()
        self.update()
        if notify:
            self.scale_changed.emit(self._scale, self._mini)

    def _resize_to_width(self, width: float) -> None:
        """Ширина → масштаб; слишком узко — мини-режим (только три кнопки)."""
        eq = width / WINDOW_SIZE.width()
        if eq < MINI_SWITCH_SCALE:
            self.set_display_mode(self._scale, True, notify=False, clamp=False)
        else:
            self.set_display_mode(eq, False, notify=False, clamp=False)

    def _snap_position(self, pos: QPoint) -> QPoint:
        """Прилипание карточки к краям рабочей области экрана.

        ``pos`` — желаемая позиция окна по движению мыши (не текущая), поэтому
        «отрыв» получается сам собой: пока карточка в пределах SNAP_DISTANCE
        от края, она стоит у края; дальше — снова следует за мышью.
        Края, за которыми лежит соседний монитор, не липкие.
        """
        center = pos + QPoint(self.width() // 2, self.height() // 2)
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        if screen is None:
            return pos
        area = screen.availableGeometry()
        margin = round(SHADOW_MARGIN * self._effective_scale())

        def snap(start: int, size: int, lo: int, hi: int, mid: int, horizontal: bool) -> int:
            """Один из краёв (lo — левый/верхний, hi — правый/нижний, включительно)."""
            card_lo = start + margin
            card_hi = start + size - margin  # первый пиксель за карточкой
            near_lo = card_lo - lo
            near_hi = (hi + 1) - card_hi
            best: Optional[tuple[int, int]] = None  # (расстояние, новое start)
            probe_lo = QPoint(lo - 1, mid) if horizontal else QPoint(mid, lo - 1)
            probe_hi = QPoint(hi + 1, mid) if horizontal else QPoint(mid, hi + 1)
            if abs(near_lo) <= SNAP_DISTANCE and not self._has_neighbour(screen, probe_lo):
                best = (abs(near_lo), lo - margin)
            if abs(near_hi) <= SNAP_DISTANCE and not self._has_neighbour(screen, probe_hi):
                if best is None or abs(near_hi) < best[0]:
                    best = (abs(near_hi), hi + 1 - size + margin)
            return start if best is None else best[1]

        x = snap(pos.x(), self.width(), area.left(), area.right(), center.y(), True)
        y = snap(pos.y(), self.height(), area.top(), area.bottom(), center.x(), False)
        return QPoint(x, y)

    @staticmethod
    def _has_neighbour(screen: QScreen, point: QPoint) -> bool:
        """Лежит ли в точке за краем другой монитор."""
        other = QGuiApplication.screenAt(point)
        return other is not None and other is not screen

    def _clamp_to_screen(self) -> None:
        """После смены размера не даём окну уехать за край экрана."""
        screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        nx = min(max(self.x(), area.left()), max(area.left(), area.right() - self.width() + 1))
        ny = min(max(self.y(), area.top()), max(area.top(), area.bottom() - self.height() + 1))
        if (nx, ny) != (self.x(), self.y()):
            self.move(nx, ny)

    def restore_position(self, x: Optional[int], y: Optional[int]) -> None:
        """Восстанавливает позицию с клампом к экрану, на котором она лежит.

        Экран ищется по сохранённой точке (а не ``self.screen()``, который до
        первого показа всегда основной) — иначе на нескольких мониторах окно
        «перепрыгивало» на основной экран при каждом запуске. Если монитор
        с сохранённой позицией отключён — окно переносится на основной.
        """
        if x is None or y is None:
            self._center_bottom_right()
            return
        x, y = int(x), int(y)
        screen = (
            QGuiApplication.screenAt(QPoint(x + self.width() // 2, y + self.height() // 2))
            or QGuiApplication.screenAt(QPoint(x, y))
            or QGuiApplication.primaryScreen()
        )
        if screen is None:
            self.move(x, y)
            return
        area = screen.availableGeometry()
        nx = min(max(x, area.left()), area.right() - self.width() + 1)
        ny = min(max(y, area.top()), area.bottom() - self.height() + 1)
        self.move(nx, ny)

    def save_position(self) -> None:
        # Пока виджет сдвинут к краю, настоящая позиция — «дом».
        pos = self._dock_home if self._dock_home is not None else self.pos()
        self.position_changed.emit(pos.x(), pos.y())

    def _center_bottom_right(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.move(100, 100)
            return
        area = screen.availableGeometry()
        self.move(area.right() - self.width() - 16, area.bottom() - self.height() - 16)

    def _card_rect(self) -> QRect:
        size = self._logical_size()
        return QRect(
            SHADOW_MARGIN,
            SHADOW_MARGIN,
            size.width() - 2 * SHADOW_MARGIN,
            size.height() - 2 * SHADOW_MARGIN,
        )

    def _ring_rect(self) -> QRectF:
        card = self._card_rect()
        return QRectF(
            card.left() + RING_MARGIN,
            card.top() + (card.height() - RING_SIZE) / 2.0,
            RING_SIZE,
            RING_SIZE,
        )

    def _ring_cache_key(self) -> tuple[float, float, float, float, float]:
        rect = self._ring_rect().adjusted(
            RING_WIDTH / 2, RING_WIDTH / 2, -RING_WIDTH / 2, -RING_WIDTH / 2
        )
        return (rect.x(), rect.y(), rect.width(), rect.height(), RING_RADIUS - RING_WIDTH / 2)

    def _ring_update_rect(self) -> QRect:
        return self._to_device(self._ring_rect().adjusted(-4, -4, 4, 4).toAlignedRect())

    def _cover_rect(self) -> QRect:
        card = self._card_rect()
        return QRect(
            card.left() + COVER_MARGIN,
            card.top() + COVER_MARGIN,
            COVER_SIZE,
            COVER_SIZE,
        )

    def _text_rect(self) -> QRect:
        # Текст занимает всю ширину справа от обложки: кнопки живут в нижней
        # части карточки и с двумя строками текста не пересекаются.
        card = self._card_rect()
        left = card.left() + TEXT_LEFT
        return QRect(
            left,
            card.top() + 14,
            card.right() - TEXT_RIGHT_MARGIN - left,
            card.height() - 28,
        )

    def _title_baseline(self) -> int:
        return self._text_rect().top() + QFontMetrics(self._font_title).ascent() + 6

    def _title_rect(self) -> QRect:
        """Полоса заголовка — её перерисовывает бегущая строка."""
        area = self._text_rect()
        return QRect(
            area.left(), area.top(), area.width(), QFontMetrics(self._font_title).height() + 10
        )

    def _close_rect(self) -> QRect:
        card = self._card_rect()
        if self._mini:
            return QRect(
                card.right() - 8 - CLOSE_SIZE,
                card.center().y() - CLOSE_SIZE // 2,
                CLOSE_SIZE,
                CLOSE_SIZE,
            )
        return QRect(card.right() - 8 - CLOSE_SIZE, card.top() + 7, CLOSE_SIZE, CLOSE_SIZE)

    def _dock_button_rect(self) -> QRect:
        """Стрелка «убрать за край» — слева от крестика."""
        return self._close_rect().translated(-CLOSE_SIZE, 0)

    def _volume_icon_rect(self) -> QRect:
        """Значок громкости — внизу, под текстом, по левому краю текста."""
        card = self._card_rect()
        center_y = card.bottom() - 12 - BUTTON_SIZE // 2
        return QRect(
            card.left() + TEXT_LEFT - 3,
            center_y - VOLUME_ICON_SIZE // 2,
            VOLUME_ICON_SIZE,
            VOLUME_ICON_SIZE,
        )

    def _volume_popup_rect(self) -> QRect:
        icon = self._volume_icon_rect()
        return QRect(
            icon.center().x() - VOLUME_POPUP_W // 2,
            icon.top() - 4 - VOLUME_POPUP_H,
            VOLUME_POPUP_W,
            VOLUME_POPUP_H,
        )

    def _volume_track_rect(self) -> QRectF:
        pop = self._volume_popup_rect()
        return QRectF(pop.center().x() - 1.5, pop.top() + 10, 3.0, pop.height() - 20)

    def _volume_area(self) -> QRect:
        """Значок + ползунок + зазор между ними — пока курсор тут, ползунок открыт."""
        return self._volume_popup_rect().united(self._volume_icon_rect())

    def _volume_hit_area(self) -> QRect:
        """Зона громкости с небольшим запасом — чтобы ползунок не «терялся»."""
        return self._volume_area().adjusted(-4, -4, 4, 4)

    def _grip_rect(self) -> QRect:
        card = self._card_rect()
        return QRect(card.right() - GRIP_SIZE + 1, card.bottom() - GRIP_SIZE + 1, GRIP_SIZE, GRIP_SIZE)

    def _extra_rects(self) -> dict[str, QRect]:
        rects = {"close": self._close_rect(), "dock": self._dock_button_rect()}
        # Без системной громкости значок не показываем и не обрабатываем.
        if not self._mini and self._volume_backend.available:
            rects["volume"] = self._volume_icon_rect()
        return rects

    def _button_rects(self) -> dict[str, QRect]:
        """Ряд кнопок справа внизу: ⤮  ⏪ ▶ ⏩  🔁 (как в Apple Music)."""
        card = self._card_rect()
        if self._mini:
            # Мини: три кнопки по центру-слева, справа место под крестик.
            top = card.center().y() - BUTTON_SIZE // 2
            x = card.left() + 12
            mini: dict[str, QRect] = {}
            for name in MINI_BUTTONS:
                mini[name] = QRect(x, top, BUTTON_SIZE, BUTTON_SIZE)
                x += BUTTON_SIZE + BUTTON_GAP
            return mini
        top = card.bottom() - 12 - BUTTON_SIZE
        center_y = top + BUTTON_SIZE // 2
        secondary_top = center_y - SECONDARY_SIZE // 2
        rects: dict[str, QRect] = {}
        x = card.right() - 10 - SECONDARY_SIZE
        rects["repeat"] = QRect(x, secondary_top, SECONDARY_SIZE, SECONDARY_SIZE)
        x -= SECONDARY_GAP
        for name in ("next", "play_pause", "prev"):
            x -= BUTTON_SIZE
            rects[name] = QRect(x, top, BUTTON_SIZE, BUTTON_SIZE)
            x -= BUTTON_GAP
        x += BUTTON_GAP - SECONDARY_GAP - SECONDARY_SIZE
        rects["shuffle"] = QRect(x, secondary_top, SECONDARY_SIZE, SECONDARY_SIZE)
        return {name: rects[name] for name in BUTTON_NAMES}

    def _button_at(self, pos: QPoint) -> Optional[str]:
        """Цель под курсором; ``pos`` — в логических координатах."""
        for name, rect in self._button_rects().items():
            if rect.contains(pos):
                return name
        for name, rect in self._extra_rects().items():
            if rect.contains(pos):
                return name
        return None
