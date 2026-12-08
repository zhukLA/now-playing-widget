"""Размеры, цвета, тайминги и надписи виджета."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor

from settings import MIN_SCALE

# Геометрия (окно ~360×110 + поле под тень).
SHADOW_MARGIN = 6
WINDOW_SIZE = QSize(372, 122)  # карточка 360×110 (максимальный размер)
#: Мини-режим: карточка 151×44 — только prev / play / next, стрелка и крестик.
MINI_SIZE = QSize(163, 56)
#: Мини-режим включается, когда окно тянут уже меньше этой доли максимума.
MINI_SWITCH_SCALE = 0.5
CARD_RADIUS = 14.0
COVER_MARGIN = 14
COVER_SIZE = 82
COVER_RADIUS = 10.0
TEXT_LEFT = 116  # от левого края карточки
TEXT_RIGHT_MARGIN = 42  # отступ текста от правого края (там крестик и стрелка)

# Кольцо прогресса вокруг обложки.
RING_MARGIN = 8  # от края карточки до кольца
RING_SIZE = 94
RING_WIDTH = 2.5
RING_RADIUS = 16.0
RING_TRACK = QColor(255, 255, 255, 38)
RING_FILL = QColor(255, 255, 255, 225)
#: Насколько близко к кольцу (px) нужно навести/кликнуть для перемотки.
RING_HIT_DISTANCE = 5.0
#: Частота перерисовки кольца: у трека в ~3 мин дуга за 0,5 с сдвигается
#: примерно на пиксель — чаще перерисовывать незачем.
RING_TICK_MS = 500

# Крестик «закрыть» и громкость.
CLOSE_SIZE = 17
VOLUME_ICON_SIZE = 22
VOLUME_POPUP_W = 26
VOLUME_POPUP_H = 62
VOLUME_STEP = 0.05
GRIP_SIZE = 14  # угол для изменения размера (правый нижний)
#: Прилипание к краям экрана: на каком расстоянии (px) от края окно «липнет».
#: Тянешь дальше этого расстояния — окно отрывается и едет за мышью.
SNAP_DISTANCE = 18

# Кнопки плеера.
BUTTON_SIZE = 26
BUTTON_GAP = 8
#: Второстепенные кнопки (перемешивание, повтор) — меньше и без подложки.
SECONDARY_SIZE = 22
SECONDARY_GAP = 6
SECONDARY_BUTTONS = ("shuffle", "repeat")
#: Яркость значков второстепенных кнопок: выкл / вкл / недоступно.
MODE_ICON_OFF = 0.5
MODE_ICON_DISABLED = 0.22
MODE_MS = 200

# Надписи и цвета текста.
NO_MEDIA_TITLE = "Нет воспроизведения"
NO_MEDIA_ARTIST = "Запустите музыку или видео"
TITLE_COLOR = QColor(255, 255, 255, 245)
ARTIST_COLOR = QColor(255, 255, 255, 165)

# Тайминги анимаций, мс.
WINDOW_FADE_IN_MS = 240
WINDOW_FADE_OUT_MS = 200
TRACK_XFADE_MS = 420
TEXT_SLIDE_PX = 5.0
BUTTONS_IN_MS = 200
BUTTONS_OUT_MS = 280
HOVER_IN_MS = 120
HOVER_OUT_MS = 220
#: Полупрозрачность без мыши: плавно гаснет, чтобы не «мигать» при уходе курсора.
IDLE_FADE_MS = 450
PRESS_MS = 90
RELEASE_MS = 480
PLAY_MORPH_MS = 240
COVER_SCALE_MS = 600
COVER_SCALE_PAUSED = 0.94
BUTTON_PRESS_SCALE = 0.12  # насколько «проседает» нажатая кнопка

# Бегущая строка заголовка.
MARQUEE_SPEED = 32.0  # px/с
MARQUEE_PAUSE_MS = 2200  # пауза в начале каждого круга
MARQUEE_GAP = 48  # отступ между концом и началом текста
MARQUEE_FADE = 18  # ширина растворения текста у краёв, px
MARQUEE_FRAME_MS = 33  # ~30 кадров/с: при 32 px/с это ~1 px за кадр

# Язычок у края экрана (виджет убран на долгой паузе), px и мс.
TAB_WIDTH = 8
TAB_HEIGHT = 48
TAB_RADIUS = 6.0
TAB_IDLE_ALPHA = 140
DOCK_SLIDE_MS = 250
DOCK_DWELL_MS = 150  # навести и чуть подождать, чтобы виджет выехал
DOCK_RETRACT_MS = 2000  # мышь ушла — через столько уезжает обратно

# Имена кнопок и пункты меню.
BUTTON_NAMES = ("shuffle", "prev", "play_pause", "next", "repeat")
#: Кнопки, которые есть в мини-режиме.
MINI_BUTTONS = ("prev", "play_pause", "next")
#: Остальные «цели» мыши: крестик, стрелка «за край» и громкость (не в _button_rects).
EXTRA_NAMES = ("close", "dock", "volume")
ALL_NAMES = BUTTON_NAMES + EXTRA_NAMES
REPEAT_LABELS = {"off": "выкл", "all": "все треки", "one": "один трек"}

#: Клавиши → кнопки виджета (когда он в фокусе).
KEY_BUTTONS = {
    Qt.Key.Key_Space: "play_pause",
    Qt.Key.Key_Left: "prev",
    Qt.Key.Key_Right: "next",
    Qt.Key.Key_Return: "dock",
    Qt.Key.Key_Enter: "dock",
}
#: Сколько показывать кнопки/громкость после нажатия клавиши, мс.
KEY_PEEK_MS = 1400

#: Размеры из контекстного меню: (название, масштаб, мини-режим).
SIZE_PRESETS = (
    ("Максимальный", 1.0, False),
    ("Средний", 0.8, False),
    ("Маленький", MIN_SCALE, False),
    ("Мини (только кнопки)", 1.0, True),
)
