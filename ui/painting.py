"""Отрисовка виджета: фон, кольцо, обложка, текст, кнопки, громкость."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPaintEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

from ui.glyphs import chevron_glyph, close_glyph, glyph_path, ring_geometry, volume_glyph
from ui.imaging import elide, format_time, mix_colors
from ui.theme import (
    ARTIST_COLOR,
    BUTTON_PRESS_SCALE,
    CARD_RADIUS,
    COVER_RADIUS,
    MODE_ICON_DISABLED,
    MODE_ICON_OFF,
    NO_MEDIA_ARTIST,
    NO_MEDIA_TITLE,
    RING_FILL,
    RING_TRACK,
    RING_WIDTH,
    SECONDARY_BUTTONS,
    SHADOW_MARGIN,
    TEXT_SLIDE_PX,
    TITLE_COLOR,
)


@dataclass(frozen=True)
class Frame:
    """Снимок отображаемого содержимого — «старый» слой при переходе."""

    title: str
    artist: str
    has_media: bool
    cover: Optional[QPixmap]
    background: Optional[QPixmap]
    accent: Optional[QColor] = None

    @property
    def text_key(self) -> tuple[str, str, bool]:
        return (self.title, self.artist, self.has_media)


class PaintingMixin:
    """Всё рисование карточки (paintEvent и его части)."""

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            # Обновляемая область в логических координатах: части карточки,
            # которые её не задевают, не рисуются вовсе (Qt всё равно обрезал
            # бы их, но Python-код отрисовки при этом выполнялся бы впустую).
            s = self._effective_scale()
            r = event.rect()
            dirty = QRectF(r.x() / s, r.y() / s, r.width() / s, r.height() / s).adjusted(
                -2, -2, 2, 2
            )
            self._paint(painter, dirty)
        finally:
            if painter.isActive():
                painter.end()

    def _paint(self, painter: QPainter, dirty: Optional[QRectF] = None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        s = self._effective_scale()
        if s != 1.0:
            painter.scale(s, s)

        def needs(rect: QRect | QRectF, pad: float = 0.0) -> bool:
            if dirty is None:
                return True
            area = QRectF(rect).adjusted(-pad, -pad, pad, pad)
            return area.intersects(dirty)

        card = self._card_rect()
        radius = CARD_RADIUS
        prev = self._prev
        t = self._xfade.value if prev is not None else 1.0
        # Тень и рамка живут у краёв карточки. Если обновляется только
        # середина (бегущая строка, кольцо), их можно не трогать — фон
        # непрозрачный и тень под ним не видна.
        inner = QRectF(card).adjusted(radius + 2, radius + 2, -radius - 2, -radius - 2)
        bg = self._background
        bg_opaque = bg is None or not bg.hasAlphaChannel()
        edges = dirty is None or not inner.contains(dirty) or not bg_opaque

        if edges:
            # --- тень (рисуется вручную, слоями) ---
            steps = SHADOW_MARGIN
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(steps, 0, -1):
                alpha = int(90 * ((steps - i + 1) / steps) ** 2)
                painter.setBrush(QColor(0, 0, 0, alpha))
                painter.drawRoundedRect(card.adjusted(-i, -i, i, i), radius + i, radius + i)

        painter.save()
        try:
            if edges:
                path = QPainterPath()
                path.addRoundedRect(QRectF(card), radius, radius)
                painter.setClipPath(path)
            else:
                painter.setClipRect(card)

            # --- фон: старый слой целиком, новый проявляется поверх ---
            if prev is not None and prev.background is not self._background:
                self._draw_background(painter, card, prev.background, 1.0)
                self._draw_background(painter, card, self._background, t)
            else:
                self._draw_background(painter, card, self._background, 1.0)

            if edges:
                # лёгкая рамка
                painter.setPen(QPen(QColor(255, 255, 255, 26), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(card, radius, radius)

            if not self._mini:
                # Кольцо + обложка с тенью целиком лежат в рамке кольца.
                if needs(self._ring_rect(), 4):
                    self._draw_ring(painter, prev, t)
                    self._draw_cover(painter, prev, t)
                    self._draw_time_overlay(painter)
                # Текст при смене трека сдвигается на TEXT_SLIDE_PX.
                if needs(self._text_rect(), TEXT_SLIDE_PX + 3):
                    self._draw_texts(painter, prev, t)
            # Кнопки «всплывают» на 3 px и сжимаются при нажатии.
            buttons = self._button_rects().values()
            if any(needs(rect, 5) for rect in buttons):
                self._draw_buttons(painter)
            if not self._mini and needs(self._volume_area(), 8):
                self._draw_volume(painter)
            if needs(self._close_rect(), 2):
                self._draw_close(painter)
            if needs(self._dock_button_rect(), 2):
                self._draw_dock_button(painter)
            if needs(self._grip_rect(), 2):
                self._draw_grip(painter)
        finally:
            painter.restore()

    # -- кольцо прогресса ----------------------------------------------------

    def _ring_outline(self) -> tuple[QPainterPath, float]:
        return ring_geometry(*self._ring_cache_key())

    def _ring_color(self, prev: Optional[Frame] = None, t: float = 1.0) -> QColor:
        """Цвет дуги: из обложки (если включено), при смене трека — плавно."""
        if not self.settings.ring_from_cover:
            return RING_FILL
        current = self._accent or RING_FILL
        if prev is not None and t < 1.0:
            return mix_colors(prev.accent or RING_FILL, current, t)
        return current

    def _draw_ring(self, painter: QPainter, prev: Optional[Frame] = None, t: float = 1.0) -> None:
        """Прогресс трека: кольцо вокруг обложки, старт сверху, по часовой."""
        path, total = self._ring_outline()
        if total <= 1.0:
            return
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        track = QPen(RING_TRACK, RING_WIDTH)
        track.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(track)
        painter.drawPath(path)

        color = self._ring_color(prev, t)
        fraction = self.progress_fraction() if self._has_media else 0.0
        length = total * fraction
        if length >= 0.5:
            pen = QPen(color, RING_WIDTH)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            # Штрих длиной «прогресс» и пропуск до конца контура (в единицах ширины).
            pen.setDashPattern([length / RING_WIDTH, (total + 10.0) / RING_WIDTH])
            painter.setPen(pen)
            painter.drawPath(path)
            # «Головка» на конце дуги — светлее самой дуги.
            head = path.pointAtPercent(path.percentAtLength(length))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(mix_colors(color, QColor(255, 255, 255), 0.6))
            painter.drawEllipse(head, RING_WIDTH * 0.95, RING_WIDTH * 0.95)

        hover = self._ring_hover
        if hover is not None and self._can_seek():
            # Куда перемотаем: кружок на кольце под курсором.
            point = path.pointAtPercent(path.percentAtLength(total * hover))
            painter.setPen(QPen(QColor(0, 0, 0, 120), 1.0))
            painter.setBrush(QColor(255, 255, 255, 245))
            painter.drawEllipse(point, RING_WIDTH * 1.6, RING_WIDTH * 1.6)
        painter.restore()

    def _draw_time_overlay(self, painter: QPainter) -> None:
        """При наведении на обложку — «1:23 / 3:45», на кольцо — куда перемотаем."""
        value = self._cover_hover.value
        if value <= 0.01 or not self._has_media:
            return
        hover = self._ring_hover if self._can_seek() else None
        if hover is not None:
            big = format_time(hover * self._tl_duration)
            small = "перемотать"
        else:
            big = format_time(self.progress_position())
            small = f"из {format_time(self._tl_duration)}" if self._tl_duration > 0 else ""
        rect = QRectF(self._cover_rect())
        painter.save()
        painter.setOpacity(value)
        # Та же «пружина», что у обложки (на паузе она чуть меньше).
        scale = self._cover_scale.value
        center = rect.center()
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-center)
        path = QPainterPath()
        path.addRoundedRect(rect, COVER_RADIUS, COVER_RADIUS)
        painter.fillPath(path, QColor(0, 0, 0, 140))
        painter.setPen(QColor(255, 255, 255, 245))
        painter.setFont(self._font_time)
        big_rect = QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.62)
        painter.drawText(big_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, big)
        if small:
            painter.setPen(QColor(255, 255, 255, 180))
            painter.setFont(self._font_time_small)
            small_rect = QRectF(rect.left(), big_rect.bottom() + 1, rect.width(), rect.height() * 0.3)
            painter.drawText(small_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, small)
        painter.restore()

    def _draw_background(
        self, painter: QPainter, card: QRect, background: Optional[QPixmap], opacity: float
    ) -> None:
        if opacity <= 0.0:
            return
        painter.save()
        painter.setOpacity(opacity)
        if background is not None and not background.isNull():
            painter.drawPixmap(card.topLeft(), background)
            painter.fillRect(card, QColor(0, 0, 0, 140))
        else:
            gradient = QLinearGradient(QPointF(card.topLeft()), QPointF(card.bottomRight()))
            gradient.setColorAt(0.0, QColor(32, 36, 44))
            gradient.setColorAt(1.0, QColor(18, 20, 25))
            painter.fillRect(card, gradient)
        painter.restore()

    # -- обложка -------------------------------------------------------------

    def _draw_cover(self, painter: QPainter, prev: Optional[Frame], t: float) -> None:
        rect = QRectF(self._cover_rect())
        scale = self._cover_scale.value
        painter.save()
        center = rect.center()
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-center)

        # Мягкая тень под обложкой — «приподнята» над фоном, как в macOS.
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(4, 0, -1):
            painter.setBrush(QColor(0, 0, 0, 14 + (4 - i) * 6))
            painter.drawRoundedRect(
                rect.adjusted(-i, -i + 2, i, i + 2), COVER_RADIUS + i, COVER_RADIUS + i
            )

        path = QPainterPath()
        path.addRoundedRect(rect, COVER_RADIUS, COVER_RADIUS)
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        if prev is not None and prev.cover is not self._cover_scaled:
            self._draw_cover_layer(painter, rect, prev.cover, 1.0)
            self._draw_cover_layer(painter, rect, self._cover_scaled, t)
        else:
            self._draw_cover_layer(painter, rect, self._cover_scaled, 1.0)
        painter.restore()

    def _draw_cover_layer(
        self, painter: QPainter, rect: QRectF, cover: Optional[QPixmap], opacity: float
    ) -> None:
        if opacity <= 0.0:
            return
        painter.save()
        painter.setOpacity(opacity)
        if cover is not None and not cover.isNull():
            x = rect.left() + (rect.width() - cover.width()) / 2
            y = rect.top() + (rect.height() - cover.height()) / 2
            painter.drawPixmap(QPointF(x, y), cover)
        else:
            gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
            gradient.setColorAt(0.0, QColor(48, 54, 66))
            gradient.setColorAt(1.0, QColor(30, 34, 42))
            painter.fillRect(rect, gradient)
            painter.setPen(QColor(255, 255, 255, 120))
            painter.setFont(QFont("Segoe UI", 26))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "♪")
        painter.restore()

    # -- текст ---------------------------------------------------------------

    def _draw_texts(self, painter: QPainter, prev: Optional[Frame], t: float) -> None:
        current = (self._title, self._artist, self._has_media)
        if prev is not None and prev.text_key != current:
            # Старый текст уходит вверх и гаснет, новый въезжает снизу.
            self._draw_text_block(
                painter, *prev.text_key, opacity=1.0 - t, dy=-TEXT_SLIDE_PX * t, marquee=False
            )
            self._draw_text_block(
                painter, *current, opacity=t, dy=TEXT_SLIDE_PX * (1.0 - t), marquee=True
            )
        else:
            self._draw_text_block(painter, *current, opacity=1.0, dy=0.0, marquee=True)

    def _draw_text_block(
        self,
        painter: QPainter,
        title: str,
        artist: str,
        has_media: bool,
        *,
        opacity: float,
        dy: float,
        marquee: bool,
    ) -> None:
        if opacity <= 0.0:
            return
        area = self._text_rect()
        metrics_title = QFontMetrics(self._font_title)
        metrics_artist = QFontMetrics(self._font_artist)
        if not has_media:
            title, artist = NO_MEDIA_TITLE, NO_MEDIA_ARTIST

        painter.save()
        painter.setOpacity(opacity)
        painter.translate(0.0, dy)

        if marquee and self._title_overflows(title, has_media):
            self._draw_marquee(painter, title)
        else:
            painter.setFont(self._font_title)
            painter.setPen(TITLE_COLOR)
            painter.drawText(
                QPointF(area.left(), self._title_baseline()),
                elide(title, self._font_title, area.width()),
            )

        painter.setFont(self._font_artist)
        painter.setPen(ARTIST_COLOR)
        artist_y = area.top() + metrics_title.height() + metrics_artist.ascent() + 8
        painter.drawText(
            QPointF(area.left(), artist_y),
            elide(artist, self._font_artist, area.width()),
        )
        painter.restore()

    # -- кнопки --------------------------------------------------------------

    def _draw_buttons(self, painter: QPainter) -> None:
        # В мини-режиме кнопки — единственное содержимое и видны всегда.
        alpha = 1.0 if self._mini else self._buttons.value
        if alpha <= 0.001:
            return
        painter.save()
        # Кнопки слегка всплывают при проявлении.
        painter.translate(0.0, 3.0 * (1.0 - alpha))
        for name, rect in self._button_rects().items():
            hover = self._hover[name].value
            press = self._press[name].value
            scale = 1.0 - BUTTON_PRESS_SCALE * press
            center = QRectF(rect).center()

            painter.save()
            painter.translate(center)
            painter.scale(scale, scale)
            painter.translate(-center)

            if name in SECONDARY_BUTTONS:
                self._draw_mode_button(painter, name, QRectF(rect), center, alpha, hover)
                painter.restore()
                continue

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int((30 + 55 * hover) * alpha)))
            painter.drawEllipse(QRectF(rect))

            icon_alpha = (235 if self._has_media else 90) * alpha
            if name == "play_pause":
                m = self._play_morph.value
                self._draw_glyph(painter, "play", center, icon_alpha * (1.0 - m), 0.55 + 0.45 * (1.0 - m))
                self._draw_glyph(painter, "pause", center, icon_alpha * m, 0.55 + 0.45 * m)
            else:
                self._draw_glyph(painter, name, center, icon_alpha, 1.0)
            painter.restore()
        painter.restore()

    def _draw_mode_button(
        self,
        painter: QPainter,
        name: str,
        rect: QRectF,
        center: QPointF,
        alpha: float,
        hover: float,
    ) -> None:
        """Перемешивание/повтор: без подложки, яркий значок и точка — «включено»."""
        enabled = self._button_enabled(name)
        on = (self._shuffle_on if name == "shuffle" else self._repeat_on).value
        if enabled:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(55 * hover * alpha)))
            painter.drawEllipse(rect)
            brightness = MODE_ICON_OFF + (1.0 - MODE_ICON_OFF) * max(on, 0.35 * hover)
        else:
            brightness = MODE_ICON_DISABLED
            on = 0.0
        icon_alpha = 255.0 * brightness * alpha

        if name == "shuffle":
            self._draw_glyph(painter, "shuffle", center, icon_alpha, 1.0)
        else:
            one = self._repeat_one.value if enabled else 0.0
            self._draw_glyph(painter, "repeat", center, icon_alpha * (1.0 - one), 1.0)
            self._draw_glyph(painter, "repeat_one", center, icon_alpha * one, 1.0)

        if on > 0.01:
            # Точка под значком — режим включён (как в Apple Music).
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, int(235 * on * alpha)))
            radius = 1.4 * (0.6 + 0.4 * on)
            painter.drawEllipse(QPointF(center.x(), rect.bottom() - 1.5), radius, radius)

    def _draw_glyph(
        self, painter: QPainter, glyph: str, center: QPointF, alpha: float, scale: float
    ) -> None:
        if alpha <= 0.5:
            return
        color = QColor(255, 255, 255, int(min(255.0, alpha)))
        painter.save()
        painter.translate(center)
        painter.scale(scale, scale)
        painter.fillPath(glyph_path(glyph), color)
        painter.restore()

    # -- крестик, громкость, ручка размера -----------------------------------

    def _draw_close(self, painter: QPainter) -> None:
        # Всегда чуть виден (полупрозрачный), ярче при наведении на окно/значок.
        alpha = 0.32 + 0.28 * self._buttons.value + 0.40 * self._hover["close"].value
        self._draw_corner_button(painter, "close", self._close_rect(), close_glyph(), alpha)

    def _draw_dock_button(self, painter: QPainter) -> None:
        # Виден только при наведении на окно, чтобы не загромождать карточку.
        alpha = 0.60 * self._buttons.value + 0.40 * self._hover["dock"].value
        if alpha < 0.01:
            return
        glyph = chevron_glyph(self._dock_arrow_right())
        self._draw_corner_button(painter, "dock", self._dock_button_rect(), glyph, alpha)

    def _draw_corner_button(self, painter: QPainter, name: str, area, glyph, alpha: float) -> None:
        rect = QRectF(area)
        hover = self._hover[name].value
        press = self._press[name].value
        painter.save()
        center = rect.center()
        scale = 1.0 - BUTTON_PRESS_SCALE * press
        painter.translate(center)
        painter.scale(scale, scale)
        painter.setPen(Qt.PenStyle.NoPen)
        if hover > 0.01:
            painter.setBrush(QColor(255, 255, 255, int(60 * hover)))
            painter.drawEllipse(QPointF(0, 0), rect.width() / 2, rect.height() / 2)
        painter.fillPath(glyph, QColor(255, 255, 255, int(255 * min(1.0, alpha))))
        painter.restore()

    def _volume_value(self) -> float:
        return 0.0 if self._volume_muted else self._volume_level

    def _draw_volume(self, painter: QPainter) -> None:
        if not self._volume_backend.available:
            return
        alpha = self._buttons.value
        popup = self._volume_open.value
        if alpha <= 0.001 and popup <= 0.001:
            return
        icon = QRectF(self._volume_icon_rect())
        hover = max(self._hover["volume"].value, popup)
        brightness = 0.5 + 0.5 * hover
        painter.save()
        painter.translate(0.0, 3.0 * (1.0 - alpha))
        glyph_alpha = 255.0 * brightness * max(alpha, popup)
        if glyph_alpha > 0.5:
            painter.fillPath(
                volume_glyph(self._volume_level, self._volume_muted).translated(icon.center()),
                QColor(255, 255, 255, int(min(255.0, glyph_alpha))),
            )
        painter.restore()

        if popup <= 0.001:
            return
        # Вертикальный ползунок: «таблетка» над значком.
        pop = QRectF(self._volume_popup_rect())
        painter.save()
        painter.setOpacity(popup)
        painter.translate(0.0, 4.0 * (1.0 - popup))
        painter.setPen(QPen(QColor(255, 255, 255, 30), 1))
        painter.setBrush(QColor(18, 20, 26, 225))
        painter.drawRoundedRect(pop, pop.width() / 2, pop.width() / 2)

        track = self._volume_track_rect()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 55))
        painter.drawRoundedRect(track, 1.5, 1.5)
        level = max(0.0, min(1.0, self._volume_value()))
        fill_h = track.height() * level
        fill = QRectF(track.left(), track.bottom() - fill_h, track.width(), fill_h)
        painter.setBrush(QColor(255, 255, 255, 235))
        painter.drawRoundedRect(fill, 1.5, 1.5)
        painter.drawEllipse(QPointF(track.center().x(), track.bottom() - fill_h), 4.5, 4.5)
        painter.restore()

    def _draw_grip(self, painter: QPainter) -> None:
        """Три косые чёрточки в правом нижнем углу при наведении — «тяни, чтобы изменить размер»."""
        value = self._grip_hover.value
        if value <= 0.01:
            return
        grip = self._grip_rect()
        painter.save()
        pen = QPen(QColor(255, 255, 255, int(150 * value)), 1.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        x1, y1 = grip.right() - 1.5, grip.bottom() - 1.5
        for d in (3.0, 6.5, 10.0):
            painter.drawLine(QPointF(x1, y1 - d), QPointF(x1 - d, y1))
        painter.restore()
