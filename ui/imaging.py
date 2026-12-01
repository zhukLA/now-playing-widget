"""Работа с картинками, цветом и текстом — без состояния виджета."""

from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPixmap


def elide(text: str, font: QFont, width: int) -> str:
    metrics = QFontMetrics(font)
    return metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, width))


def blur_pixmap(src: QPixmap, size: QSize) -> QPixmap:
    """«Размытие» без внешних библиотек: резкое уменьшение, затем увеличение."""
    if src.isNull() or size.width() <= 0 or size.height() <= 0:
        return QPixmap()
    small = src.scaled(
        QSize(14, 14),
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    return small.scaled(
        size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


def cover_accent(pixmap: QPixmap) -> Optional[QColor]:
    """Акцентный цвет обложки для кольца прогресса (None — обложка серая).

    Обложка уменьшается до 24×24, берётся средний оттенок насыщенных
    пикселей (вес = насыщенность × яркость), затем цвет осветляется, чтобы
    кольцо читалось на тёмном размытом фоне. Считается один раз на обложку.
    """
    if pixmap is None or pixmap.isNull():
        return None
    image = pixmap.toImage().scaled(
        24, 24, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    )
    sx = sy = weight_sum = sat_sum = 0.0
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            h, s, v, _a = color.getHsvF()
            if h < 0 or s < 0.2 or v < 0.15:
                continue  # серое/чёрное — не задаёт цвет
            weight = s * v
            angle = h * 2.0 * math.pi
            sx += math.cos(angle) * weight
            sy += math.sin(angle) * weight
            sat_sum += s * weight
            weight_sum += weight
    # Цветных пикселей почти нет — кольцо остаётся белым.
    if weight_sum < image.width() * image.height() * 0.04:
        return None
    hue = (math.atan2(sy, sx) / (2.0 * math.pi)) % 1.0
    saturation = min(0.75, max(0.35, sat_sum / weight_sum))
    return QColor.fromHsvF(hue, saturation, 1.0)


def mix_colors(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor.fromRgbF(
        a.redF() + (b.redF() - a.redF()) * t,
        a.greenF() + (b.greenF() - a.greenF()) * t,
        a.blueF() + (b.blueF() - a.blueF()) * t,
        a.alphaF() + (b.alphaF() - a.alphaF()) * t,
    )


def format_time(seconds: float) -> str:
    """Секунды → «1:23» (или «1:02:03» для длинных)."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"
