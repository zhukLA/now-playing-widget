"""Бегущая строка заголовка: пауза → прокрутка по времени → пауза."""

from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPixmap

from ui.theme import MARQUEE_FADE, MARQUEE_GAP, MARQUEE_PAUSE_MS, MARQUEE_SPEED, TITLE_COLOR


class MarqueeMixin:
    """Бегущая строка для длинного названия."""

    def _title_overflows(self, title: Optional[str] = None, has_media: Optional[bool] = None) -> bool:
        """Нужна ли бегущая строка (при выключенных анимациях — elide)."""
        title = self._title if title is None else title
        has_media = self._has_media if has_media is None else has_media
        if not (self._animations and has_media and title):
            return False
        return self._title_width(title) > self._text_rect().width()

    def _title_width(self, title: str) -> int:
        """Ширина заголовка (кэш: раньше считалась несколько раз за кадр)."""
        width = self._width_cache.get(title)
        if width is None:
            if len(self._width_cache) > 16:
                self._width_cache.clear()
            width = QFontMetrics(self._font_title).horizontalAdvance(title)
            self._width_cache[title] = width
        return width

    def _marquee_strip(self, title: str, dpr: float) -> QPixmap:
        """Две копии заголовка подряд — рисуется один раз на трек/масштаб.

        На кадрах бегущей строки остаётся только сдвинуть эту картинку,
        а не рисовать текст заново.
        """
        key = (title, dpr)
        if self._strip_cache is not None and self._strip_cache[0] == key:
            return self._strip_cache[1]
        rect = self._title_rect()
        period = self._title_width(title) + MARQUEE_GAP
        width = period + self._title_width(title) + 2
        strip = QPixmap(QSize(math.ceil(width * dpr), math.ceil(rect.height() * dpr)))
        strip.setDevicePixelRatio(dpr)
        strip.fill(Qt.GlobalColor.transparent)
        baseline = self._title_baseline() - rect.top()
        p = QPainter(strip)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            p.setFont(self._font_title)
            p.setPen(TITLE_COLOR)
            p.drawText(QPointF(0.0, baseline), title)
            p.drawText(QPointF(float(period), baseline), title)
        finally:
            p.end()
        self._strip_cache = (key, strip)
        return strip

    def _draw_marquee(self, painter: QPainter, title: str) -> None:
        """Заголовок со сдвигом и растворением у краёв (маска через слой)."""
        rect = self._title_rect()
        # Слой рисуется сразу в масштабе окна — текст остаётся чётким.
        dpr = max(1.0, self.devicePixelRatioF()) * self._effective_scale()
        size = QSize(math.ceil(rect.width() * dpr), math.ceil(rect.height() * dpr))
        layer = self._marquee_layer
        if layer is None or layer.size() != size or layer.devicePixelRatio() != dpr:
            layer = QPixmap(size)
            layer.setDevicePixelRatio(dpr)
            self._marquee_layer = layer
        layer.fill(Qt.GlobalColor.transparent)

        period = self._title_width(title) + MARQUEE_GAP
        offset = self._marquee_offset
        # Сдвиг на целое число физических пикселей — без размытия при сдвиге.
        shift = round(offset * dpr) / dpr
        strip = self._marquee_strip(title, dpr)

        p = QPainter(layer)
        try:
            p.drawPixmap(QPointF(-shift, 0.0), strip)

            # Левый край растворяется, только пока у края нет начала строки —
            # иначе первая буква «мигала» бы при каждом новом круге.
            near_start = min(offset, period - offset)
            left_alpha = int(255 * (1.0 - min(1.0, near_start / MARQUEE_FADE)))
            w = float(rect.width())
            f = min(0.45, MARQUEE_FADE / w)
            mask = QLinearGradient(0.0, 0.0, w, 0.0)
            mask.setColorAt(0.0, QColor(0, 0, 0, left_alpha))
            mask.setColorAt(f, QColor(0, 0, 0, 255))
            mask.setColorAt(1.0 - f, QColor(0, 0, 0, 255))
            mask.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            p.fillRect(QRectF(0.0, 0.0, w, float(rect.height())), mask)
        finally:
            p.end()
        painter.drawPixmap(rect.topLeft(), layer)

    def _restart_marquee(self) -> None:
        """С начала: строка стоит MARQUEE_PAUSE_MS, затем поехали."""
        self._marquee_frame.stop()
        self._marquee_pause.stop()
        self._marquee_offset = 0.0
        if self.isVisible() and not self._mini and self._title_overflows():
            self._marquee_pause.start(MARQUEE_PAUSE_MS)

    def _marquee_resume(self) -> None:
        if not (self.isVisible() and not self._mini and self._title_overflows()):
            return
        self._marquee_clock.start()
        self._marquee_frame.start()

    def _marquee_tick(self) -> None:
        if not (self.isVisible() and self._title_overflows()):
            self._marquee_frame.stop()
            self._marquee_offset = 0.0
            self.update(self._to_device(self._title_rect()))
            return
        # Сдвиг по реальному времени: скорость не зависит от частоты таймера
        # и «подлагиваний» цикла событий (кламп — без скачка после зависания).
        dt = min(0.1, self._marquee_clock.restart() / 1000.0)
        self._marquee_offset += MARQUEE_SPEED * dt
        period = self._title_width(self._title) + MARQUEE_GAP
        if self._marquee_offset >= period:
            # Вторая копия ровно на месте первой — сброс незаметен.
            self._marquee_offset = 0.0
            self._marquee_frame.stop()
            self._marquee_pause.start(MARQUEE_PAUSE_MS)
        # Перерисовываем только полосу заголовка, а не всю карточку с тенью.
        self.update(self._to_device(self._title_rect()))
