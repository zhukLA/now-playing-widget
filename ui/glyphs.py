"""Векторные значки кнопок (в духе SF Symbols) и контур кольца прогресса."""

from __future__ import annotations

import math
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainterPath, QPainterPathStroker

#: Половина высоты значков play/pause, px (значок ~11 px — как SF Symbol 13 pt).
GLYPH_HALF = 5.5
#: Радиус скругления углов треугольников, px.
GLYPH_CORNER = 1.4


def _rounded_polygon(points: list[tuple[float, float]], radius: float) -> QPainterPath:
    """Многоугольник со скруглёнными углами (каждый угол — квадратичная кривая)."""
    n = len(points)

    def toward(a: tuple[float, float], b: tuple[float, float]) -> QPointF:
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy) or 1.0
        r = min(radius, length / 2.0)
        return QPointF(a[0] + dx / length * r, a[1] + dy / length * r)

    path = QPainterPath()
    for i, corner in enumerate(points):
        prev_pt = points[i - 1]
        next_pt = points[(i + 1) % n]
        start = toward(corner, prev_pt)
        end = toward(corner, next_pt)
        if i == 0:
            path.moveTo(start)
        else:
            path.lineTo(start)
        path.quadTo(QPointF(*corner), end)
    path.closeSubpath()
    return path


def _triangle_right(left: float, right: float, half: float) -> QPainterPath:
    return _rounded_polygon([(left, -half), (right, 0.0), (left, half)], GLYPH_CORNER)


def _triangle_left(left: float, right: float, half: float) -> QPainterPath:
    return _rounded_polygon([(right, -half), (left, 0.0), (right, half)], GLYPH_CORNER)


@lru_cache(maxsize=None)
def glyph_path(glyph: str) -> QPainterPath:
    """Контур значка с центром в (0, 0). Кэшируется: не изменять результат.

    * play  — play.fill: скруглённый треугольник, сдвинут вправо для
      оптического центра (у треугольника «центр тяжести» левее середины);
    * pause — pause.fill: две узкие полоски с круглыми концами;
    * next/prev — forward.fill / backward.fill: два касающихся треугольника,
      как в «Сейчас играет» macOS.
    """
    h = GLYPH_HALF
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    if glyph == "play":
        path.addPath(_triangle_right(-3.8, 5.6, h))
    elif glyph == "pause":
        bar_w, gap = 2.6, 3.0
        for x in (-gap / 2 - bar_w, gap / 2):
            path.addRoundedRect(QRectF(x, -h, bar_w, 2 * h), bar_w / 2, bar_w / 2)
    elif glyph == "next":
        half = h * 0.78
        path.addPath(_triangle_right(-6.0, 0.4, half))
        path.addPath(_triangle_right(-0.4, 6.0, half))
    else:  # prev
        half = h * 0.78
        path.addPath(_triangle_left(-6.0, 0.4, half))
        path.addPath(_triangle_left(-0.4, 6.0, half))
    if glyph in LINE_GLYPHS:
        path = _line_glyph(glyph)
    if glyph != "play":
        # Скругление «съедает» остриё — выравниваем по фактическим границам.
        path.translate(-path.boundingRect().center().x(), 0.0)
    return path


#: Линейные значки (обводка, как SF Symbols shuffle / repeat / repeat.1).
LINE_GLYPHS = ("shuffle", "repeat", "repeat_one")
GLYPH_STROKE = 1.5


def _stroked(path: QPainterPath, width: float) -> QPainterPath:
    """Обводка → заливаемый контур (рисуется тем же fillPath, что и остальные)."""
    stroker = QPainterPathStroker()
    stroker.setWidth(width)
    stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    outline = stroker.createStroke(path)
    outline.setFillRule(Qt.FillRule.WindingFill)
    return outline


def _line_glyph(glyph: str) -> QPainterPath:
    line = QPainterPath()
    if glyph == "shuffle":
        # Две пересекающиеся стрелки слева направо.
        for y in (-3.0, 3.0):
            line.moveTo(-6.0, y)
            line.lineTo(-3.2, y)
            line.cubicTo(-0.4, y, -0.4, -y, 2.4, -y)
            line.lineTo(5.4, -y)
            line.moveTo(3.4, -y - 2.0)
            line.lineTo(5.5, -y)
            line.lineTo(3.4, -y + 2.0)
    else:
        # Петля из двух стрелок: верхняя вправо, нижняя влево. Высота петли
        # с запасом — внутри должна поместиться «1» у repeat_one.
        y = 3.6
        line.moveTo(-5.6, 1.3)
        line.lineTo(-5.6, -y + 2.0)
        line.quadTo(-5.6, -y, -3.6, -y)
        line.lineTo(5.2, -y)
        line.moveTo(3.3, -y - 1.9)
        line.lineTo(5.3, -y)
        line.lineTo(3.3, -y + 1.9)
        line.moveTo(5.6, -1.3)
        line.lineTo(5.6, y - 2.0)
        line.quadTo(5.6, y, 3.6, y)
        line.lineTo(-5.2, y)
        line.moveTo(-3.3, y - 1.9)
        line.lineTo(-5.3, y)
        line.lineTo(-3.3, y + 1.9)
    path = _stroked(line, GLYPH_STROKE)
    if glyph == "repeat_one":
        # Маленькая «1» по центру петли (repeat.1).
        one = QPainterPath()
        one.moveTo(-0.8, -0.8)
        one.lineTo(0.3, -1.6)
        one.lineTo(0.3, 1.6)
        path = path.united(_stroked(one, 1.0))
        path.setFillRule(Qt.FillRule.WindingFill)
    return path


def volume_glyph(level: float, muted: bool) -> QPainterPath:
    """Динамик (speaker.wave) с центром в (0, 0): 0–2 «волны» по уровню."""
    if muted or level <= 0.001:
        return _volume_glyph(0)
    return _volume_glyph(1 if level < 0.5 else 2)


@lru_cache(maxsize=None)
def _volume_glyph(waves_count: int) -> QPainterPath:
    """0 — без звука (крестик), 1–2 — число «волн». Кэшируется."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    body = _rounded_polygon(
        [(-6.0, -2.2), (-3.2, -2.2), (0.8, -5.6), (0.8, 5.6), (-3.2, 2.2), (-6.0, 2.2)], 1.0
    )
    path.addPath(body)
    waves = QPainterPath()
    if waves_count == 0:
        # Крестик вместо волн.
        waves.moveTo(3.4, -2.6)
        waves.lineTo(7.4, 2.6)
        waves.moveTo(7.4, -2.6)
        waves.lineTo(3.4, 2.6)
    else:
        for i in range(waves_count):
            r = 3.4 + 3.2 * i
            waves.arcMoveTo(QRectF(1.2 - r, -r, 2 * r, 2 * r), 40.0)
            waves.arcTo(QRectF(1.2 - r, -r, 2 * r, 2 * r), 40.0, -80.0)
    path.addPath(_stroked(waves, 1.3))
    path.translate(-0.5, 0.0)
    return path


@lru_cache(maxsize=None)
def close_glyph() -> QPainterPath:
    line = QPainterPath()
    d = 3.2
    line.moveTo(-d, -d)
    line.lineTo(d, d)
    line.moveTo(d, -d)
    line.lineTo(-d, d)
    return _stroked(line, 1.5)


@lru_cache(maxsize=None)
def chevron_glyph(right: bool) -> QPainterPath:
    """Стрелка «‹» или «›»."""
    d = 3.2 if right else -3.2
    line = QPainterPath()
    line.moveTo(-d / 2, -3.4)
    line.lineTo(d / 2, 0.0)
    line.lineTo(-d / 2, 3.4)
    return _stroked(line, 1.5)


def ring_path(rect: QRectF, radius: float) -> QPainterPath:
    """Контур скруглённого прямоугольника: старт сверху по центру, по часовой."""
    r = min(radius, rect.width() / 2, rect.height() / 2)
    cx = rect.center().x()
    path = QPainterPath()
    path.moveTo(cx, rect.top())
    path.lineTo(rect.right() - r, rect.top())
    path.arcTo(QRectF(rect.right() - 2 * r, rect.top(), 2 * r, 2 * r), 90.0, -90.0)
    path.lineTo(rect.right(), rect.bottom() - r)
    path.arcTo(QRectF(rect.right() - 2 * r, rect.bottom() - 2 * r, 2 * r, 2 * r), 0.0, -90.0)
    path.lineTo(rect.left() + r, rect.bottom())
    path.arcTo(QRectF(rect.left(), rect.bottom() - 2 * r, 2 * r, 2 * r), 270.0, -90.0)
    path.lineTo(rect.left(), rect.top() + r)
    path.arcTo(QRectF(rect.left(), rect.top(), 2 * r, 2 * r), 180.0, -90.0)
    path.lineTo(cx, rect.top())
    return path


@lru_cache(maxsize=8)
def ring_geometry(
    x: float, y: float, w: float, h: float, radius: float
) -> tuple[QPainterPath, float]:
    """Контур кольца и его длина — геометрия постоянная, считаем один раз."""
    path = ring_path(QRectF(x, y, w, h), radius)
    return path, path.length()


#: Точек на кольце для попадания курсором (≈1,5 px между точками).
RING_SAMPLES = 240


@lru_cache(maxsize=8)
def ring_samples(x: float, y: float, w: float, h: float, radius: float) -> tuple:
    """Равномерные по длине точки кольца: i-я точка — доля i / RING_SAMPLES."""
    path, total = ring_geometry(x, y, w, h, radius)
    points = []
    for i in range(RING_SAMPLES):
        point = path.pointAtPercent(path.percentAtLength(total * i / RING_SAMPLES))
        points.append((point.x(), point.y()))
    return tuple(points)
