"""Окно виджета «Now Playing»: без рамки, прозрачное, со скруглением и тенью.

Ключевые решения:
  * тень и скругление рисуются вручную в ``paintEvent`` (без QGraphicsEffect,
    чтобы не конфликтовать с эффектами и не размывать текст);
  * фон — размытая копия обложки (downscale + upscale со SmoothTransformation),
    результат кэшируется и пересчитывается только при смене обложки;
  * обложка рисуется поверх фона со скруглением и мягкой тенью;
  * окно перетаскивается за любую область, позиция сохраняется в настройках.

Анимации (в духе macOS, см. ``ui/anim.py``):
  * окно плавно проявляется/гаснет (прозрачность окна);
  * смена трека — перекрёстное затухание фона, обложки и текста, текст
    слегка «въезжает» снизу;
  * обложка чуть уменьшается на паузе и пружинит обратно при воспроизведении;
  * длинный заголовок — бегущая строка: пауза в начале, плавная прокрутка
    по времени (а не по тикам), растворение текста у краёв;
  * кнопки: проявление при наведении, плавная подсветка, «нажатие» с
    пружиной, морфинг значка play ↔ pause.
Все анимации отключаются системной настройкой «Эффекты анимации» Windows
или ``NOW_PLAYING_REDUCE_MOTION=1``.

Устройство пакета ``ui``: ``theme`` (константы), ``glyphs`` (значки),
``imaging`` (картинки и цвет), ``layout`` (геометрия), ``painting``
(отрисовка), ``marquee`` (бегущая строка), ``interaction`` (ввод),
``dock`` (язычок на паузе), ``widget`` (само окно).
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

from PySide6.QtCore import QElapsedTimer, QPoint, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QCloseEvent, QColor, QFont, QPixmap, QResizeEvent
from PySide6.QtWidgets import QWidget

from audio_volume import MasterVolume
from settings import PAUSE_DOCK, PAUSE_NONE, Settings, clamp_scale
from ui.anim import Tween, ease_in_out_cubic, ease_out_cubic, spring, system_animations_enabled
from ui.dock import DockMixin, DockState
from ui.glyphs import LINE_GLYPHS, RING_SAMPLES, ring_samples, glyph_path, ring_path
from ui.imaging import blur_pixmap, cover_accent, format_time
from ui.interaction import InteractionMixin
from ui.layout import LayoutMixin
from ui.marquee import MarqueeMixin
from ui.painting import Frame, PaintingMixin
from ui.theme import (
    ALL_NAMES,
    BUTTON_SIZE,
    COVER_SCALE_MS,
    COVER_SCALE_PAUSED,
    COVER_SIZE,
    MARQUEE_FRAME_MS,
    MINI_SIZE,
    MODE_MS,
    PLAY_MORPH_MS,
    REPEAT_LABELS,
    RING_FILL,
    RING_TICK_MS,
    SECONDARY_SIZE,
    SHADOW_MARGIN,
    SNAP_DISTANCE,
    TRACK_XFADE_MS,
    WINDOW_FADE_IN_MS,
    WINDOW_FADE_OUT_MS,
    WINDOW_SIZE,
)
from ui.winstate import restore_later_if_minimized

logger = logging.getLogger("npw.ui")

__all__ = [
    "NowPlayingWidget",
    "BUTTON_SIZE",
    "COVER_SCALE_PAUSED",
    "COVER_SIZE",
    "MINI_SIZE",
    "RING_FILL",
    "SECONDARY_SIZE",
    "SHADOW_MARGIN",
    "SNAP_DISTANCE",
    "WINDOW_SIZE",
    "LINE_GLYPHS",
    "RING_SAMPLES",
    "ring_samples",
    "glyph_path",
    "ring_path",
    "cover_accent",
    "format_time",
]


class NowPlayingWidget(
    LayoutMixin, PaintingMixin, MarqueeMixin, InteractionMixin, DockMixin, QWidget
):
    """Окно «Now Playing»: состояние, данные плеера и видимость.

    Отрисовка, геометрия, бегущая строка и ввод — в миксинах.
    """

    #: Сигналы к main.py
    always_on_top_toggled = Signal(bool)
    autostart_toggled = Signal(bool)
    settings_requested = Signal()
    quit_requested = Signal()
    position_changed = Signal(int, int)
    #: (масштаб, мини-режим) — пользователь изменил размер окна
    scale_changed = Signal(float, bool)
    #: Перемотка кликом по кольцу: позиция в секундах от начала трека
    seek_requested = Signal(float)
    #: Выбор плеера в меню: ключ сессии или None — «автоматически»
    session_selected = Signal(object)
    #: Колесо мыши по обложке: +1 — следующий плеер, -1 — предыдущий
    session_cycle_requested = Signal(int)

    def __init__(
        self,
        settings: Settings,
        parent: Optional[QWidget] = None,
        *,
        animations: Optional[bool] = None,
        volume: Optional[MasterVolume] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._animations = (
            system_animations_enabled() if animations is None else bool(animations)
        )
        self._volume_backend = volume if volume is not None else MasterVolume()
        self._init_state()
        self._init_window()
        self._init_tweens()
        self._init_timers()
        self._init_text()
        self._init_dock()

    def _init_state(self) -> None:
        """Данные плеера, видимость и состояние мыши."""
        self._scale = clamp_scale(self.settings.scale)
        self._mini = self.settings.mini

        # Данные трека
        self._title = ""
        self._artist = ""
        self._has_media = False
        self._is_playing = False
        self._cover_bytes: Optional[bytes] = None
        self._cover: Optional[QPixmap] = None
        # Обложка, уже отмасштабированная под COVER_SIZE (не пересчитывать
        # SmoothTransformation на каждом кадре анимации).
        self._cover_scaled: Optional[QPixmap] = None
        self._background: Optional[QPixmap] = None
        self._bg_size = QSize()
        # Цвет кольца из обложки (None — белый).
        self._accent: Optional[QColor] = None
        # Старый слой при переходе между треками (см. _begin_transition).
        self._prev: Optional[Frame] = None
        # Позиция трека (для кольца прогресса): значение на момент _tl_clock.
        self._tl_position = 0.0
        self._tl_duration = 0.0
        self._tl_clock = QElapsedTimer()
        self._tl_clock.start()
        # Что сообщает и умеет плеер.
        self._repeat: Optional[str] = None
        self._shuffle: Optional[bool] = None
        self._repeat_supported = False
        self._shuffle_supported = False
        self._seek_supported = False
        # Плееры для меню «Плеер» (если звук идёт из нескольких источников).
        self._sessions: list = []
        self._sessions_pinned = False

        # Видимость: логическая цель (окно может ещё догорать на fade-out).
        self._target_visible = False
        self._user_hidden = False
        # Скрыт крестиком до следующего начала воспроизведения.
        self._dismissed = False
        # Скрыт по настройке «прятать на паузе через N секунд».
        self._pause_hidden = False

        # Состояние мыши/кнопок
        self._mouse_inside = False
        self._hover_button: Optional[str] = None
        self._pressed_button: Optional[str] = None
        self._button_handlers: dict = {}
        self._dragging = False
        self._drag_offset = QPoint()
        self._drag_moved = False
        self._press_global = QPoint()
        self._resizing = False
        self._resize_start_global = QPoint()
        self._resize_start_width = 0
        self._grip_active = False
        #: Доля трека под курсором на кольце (None — курсор не на кольце).
        self._ring_hover: Optional[float] = None
        self._ring_pressed = False
        self._wheel_accum = 0
        self._wheel_zone = ""
        # Громкость
        self._volume_level = 0.5
        self._volume_muted = False
        self._volume_dragging = False
        self._volume_wanted = False

    def _init_window(self) -> None:
        self.setWindowTitle("Now Playing")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self.settings.always_on_top)
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        # Клавиши (пробел, стрелки, Esc) работают, пока виджет в фокусе.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._apply_size()

    def _tween(self, initial: float, on_change: Optional[Callable[[], None]] = None) -> Tween:
        """Анимируемое значение; по умолчанию каждый шаг перерисовывает окно."""
        callback = on_change or self.update
        return Tween(
            initial, lambda _v: callback(), enabled=lambda: self._animations, parent=self
        )

    def _init_tweens(self) -> None:
        self._window_opacity = self._tween(1.0, self._apply_window_opacity)
        # Полупрозрачность без мыши: 0 — мышь не над виджетом, 1 — над ним.
        self._hover_mix = self._tween(0.0, self._apply_window_opacity)
        # Переход между треками: 0 → 1, старый слой — self._prev.
        self._xfade = self._tween(1.0)
        self._cover_scale = self._tween(COVER_SCALE_PAUSED)
        self._buttons = self._tween(0.0)
        self._hover = {name: self._tween(0.0) for name in ALL_NAMES}
        self._press = {name: self._tween(0.0) for name in ALL_NAMES}
        # 0 — значок play, 1 — pause.
        self._play_morph = self._tween(0.0)
        # Плавная индикация повтора/перемешивания.
        self._shuffle_on = self._tween(0.0)
        self._repeat_on = self._tween(0.0)
        self._repeat_one = self._tween(0.0)
        # Всплывающий вертикальный ползунок громкости и «ручка» изменения размера.
        self._volume_open = self._tween(0.0)
        self._grip_hover = self._tween(0.0)
        # Наведение на обложку/кольцо: время трека поверх обложки.
        self._cover_hover = self._tween(0.0, lambda: self.update(self._ring_update_rect()))

    def _timer(self, on_timeout: Callable[[], None], interval_ms: Optional[int] = None) -> QTimer:
        """Таймер: без интервала — одноразовый, с интервалом — периодический."""
        timer = QTimer(self)
        if interval_ms is None:
            timer.setSingleShot(True)
        else:
            timer.setInterval(interval_ms)
        timer.timeout.connect(on_timeout)
        return timer

    def _init_timers(self) -> None:
        # «Прятать на паузе через N секунд».
        self._pause_timer = self._timer(self._on_pause_timeout)
        # Отложенное «нет медиа» (см. set_no_media).
        self._no_media_timer = self._timer(self._apply_no_media)
        # После нажатия клавиши кнопки/громкость ненадолго показываются.
        self._key_peek = self._timer(self._end_key_peek)
        # Кольцо прогресса двигается по таймеру, пока трек играет.
        self._ring_timer = self._timer(self._ring_tick, RING_TICK_MS)
        # Бегущая строка: пауза → прокрутка по времени → пауза …
        self._marquee_offset = 0.0
        self._marquee_clock = QElapsedTimer()
        self._marquee_frame = self._timer(self._marquee_tick, MARQUEE_FRAME_MS)
        self._marquee_frame.setTimerType(Qt.TimerType.PreciseTimer)
        self._marquee_pause = self._timer(self._marquee_resume)

    def _init_text(self) -> None:
        # Кэши бегущей строки: ширины заголовков, полоска текста, слой кадра.
        self._width_cache: dict[str, int] = {}
        self._strip_cache: Optional[tuple[tuple[str, float], QPixmap]] = None
        self._marquee_layer: Optional[QPixmap] = None
        self._font_title = QFont("Segoe UI", 12, QFont.Weight.DemiBold)
        self._font_artist = QFont("Segoe UI", 9)
        self._font_time = QFont("Segoe UI", 15, QFont.Weight.DemiBold)
        self._font_time_small = QFont("Segoe UI", 8)

    # ------------------------------------------------------------------
    # Публичный API (вызывается из main.py)
    # ------------------------------------------------------------------

    @property
    def is_shown(self) -> bool:
        """Логическая видимость (во время fade-out уже False)."""
        return self._target_visible

    def set_settings(self, settings: Settings) -> None:
        """Применяет настройки (может пересоздать оконные флаги).

        Видимость пересчитывается заново: смена флага окна скрывает его,
        а изменение «прятать без медиа» должно сработать сразу.
        """
        self.settings = settings
        self.set_display_mode(settings.scale, settings.mini, notify=False)
        # Действие на паузе или его задержку могли поменять.
        self._pause_timer.stop()
        self._pause_hidden = False
        self._dock_reset()
        self._sync_pause_timer()
        self._apply_window_opacity()
        on_top = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if on_top != settings.always_on_top:
            was_shown = self._target_visible
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, settings.always_on_top)
            if was_shown and self._should_be_visible():
                # Окно пересоздано — вернуть сразу, без повторного проявления.
                self._window_opacity.set(1.0)
                self.show()
        self._apply_visibility()
        self.update()

    def set_track(self, title: str, artist: str, cover_bytes: Optional[bytes]) -> None:
        """Новые данные трека. Обложка пересчитывается только при её наличии."""
        logger.info(
            "UI ← track_changed: title_len=%d artist_len=%d cover=%s hidden=%s",
            len(title),
            len(artist),
            f"{len(cover_bytes)}B" if cover_bytes else None,
            self._user_hidden,
        )
        self._no_media_timer.stop()  # провал между треками закончился
        track_changed = (
            title != self._title or artist != self._artist or not self._has_media
        )
        cover_changed = bool(cover_bytes) and cover_bytes != self._cover_bytes
        # Новый трек без обложки — старую не показываем (заглушка).
        clear_cover = not cover_bytes and track_changed and self._cover_bytes is not None
        if track_changed or cover_changed or clear_cover:
            self._begin_transition()
        self._title = title
        self._artist = artist
        self._has_media = True
        if cover_changed:
            self._apply_cover(cover_bytes)
        elif clear_cover:
            self._apply_cover(None)
        if track_changed:
            self._restart_marquee()
            # Новый трек — кольцо с нуля; настоящая позиция придёт из плеера.
            self.set_timeline(0.0, 0.0)
        self._apply_visibility()
        self.update()

    def set_cover(self, cover_bytes: Optional[bytes]) -> None:
        """Обложка обновилась без смены трека (или сброс на None → заглушка)."""
        logger.info(
            "UI ← cover_changed: %s hidden=%s",
            f"{len(cover_bytes)}B" if cover_bytes else None,
            self._user_hidden,
        )
        if (cover_bytes or None) == self._cover_bytes:
            return
        self._begin_transition()
        self._apply_cover(cover_bytes)
        self._sync_dock_tab()  # цвет язычка — по новой обложке
        self.update()

    def set_playing(self, is_playing: bool) -> None:
        logger.debug("UI ← playback_state_changed: %s", is_playing)
        # На паузе кольцо замирает там, где остановился трек.
        self._tl_position = self.progress_position()
        self._tl_clock.restart()
        started = bool(is_playing) and not self._is_playing
        self._is_playing = bool(is_playing)
        if started:
            # Скрыт крестиком или долгой паузой — музыка снова играет:
            # показываемся. Смена трека без паузы сюда не попадает.
            was_hidden = (
                self._dismissed
                or self._pause_hidden
                or (self._dock_home is not None and not self._dock_manual)
            )
            self._dismissed = False
            self._pause_hidden = False
            if not self._dock_manual:
                self._dock_leave()
            if was_hidden:
                self._apply_visibility()
        self._sync_pause_timer()
        self._sync_ring_timer()
        self._play_morph.to(
            1.0 if self._is_playing else 0.0, PLAY_MORPH_MS, ease_in_out_cubic
        )
        self._cover_scale.to(
            1.0 if self._is_playing else COVER_SCALE_PAUSED, COVER_SCALE_MS, spring
        )
        self.update()

    def set_modes(self, modes) -> None:
        """Повтор/перемешивание (PlaybackModes из media_controller, duck typing)."""
        repeat = getattr(modes, "repeat", None)
        shuffle = getattr(modes, "shuffle", None)
        self._repeat = repeat if repeat in REPEAT_LABELS else None
        self._shuffle = None if shuffle is None else bool(shuffle)
        self._repeat_supported = bool(getattr(modes, "repeat_supported", False))
        self._shuffle_supported = bool(getattr(modes, "shuffle_supported", False))
        self._seek_supported = bool(getattr(modes, "seek_supported", False))
        if not self._seek_supported:
            self._ring_hover = None
        logger.debug(
            "UI ← modes_changed: repeat=%s shuffle=%s", self._repeat, self._shuffle
        )
        self._shuffle_on.to(1.0 if self._shuffle else 0.0, MODE_MS, ease_in_out_cubic)
        self._repeat_on.to(
            1.0 if self._repeat in ("all", "one") else 0.0, MODE_MS, ease_in_out_cubic
        )
        self._repeat_one.to(1.0 if self._repeat == "one" else 0.0, MODE_MS, ease_in_out_cubic)
        self._update_tooltip()
        self.update()

    # -- долгая пауза: спрятать или убрать за край ----------------------------

    def _sync_pause_timer(self) -> None:
        """На паузе (с медиа) — отсчёт до скрытия; играет — отсчёт не нужен."""
        off = self.settings.pause_action == PAUSE_NONE
        if off or self._is_playing or not self._has_media:
            self._pause_timer.stop()
            return
        away = self._pause_hidden or self._dock_state is not DockState.NORMAL
        if away or self._pause_timer.isActive():
            return
        self._pause_timer.start(max(1, self.settings.pause_delay) * 1000)

    def _on_pause_timeout(self) -> None:
        if self._is_playing or not self._has_media or not self._should_be_visible():
            return
        if self._dock_busy():
            # Пользователь сейчас работает с виджетом — не прячемся из-под курсора.
            self._pause_timer.start(2000)
            return
        if self.settings.pause_action == PAUSE_DOCK:
            self._dock()
            return
        logger.info("UI: пауза дольше заданного — виджет спрятан до воспроизведения")
        self._pause_hidden = True
        self._apply_visibility()

    # -- выбор плеера ----------------------------------------------------------

    def set_sessions(self, sessions, pinned: bool) -> None:
        """Список плееров (SessionInfo из media_controller, duck typing)."""
        self._sessions = list(sessions or [])
        self._sessions_pinned = bool(pinned)

    # -- прогресс трека ------------------------------------------------------

    def set_timeline(self, position: float, duration: float) -> None:
        """Позиция и длительность трека в секундах (0 — длительность неизвестна)."""
        self._tl_duration = max(0.0, float(duration))
        self._tl_position = max(0.0, float(position))
        self._tl_clock.restart()
        self._sync_ring_timer()
        self.update(self._ring_update_rect())

    def progress_position(self) -> float:
        """Текущая позиция с учётом времени, прошедшего с последнего обновления."""
        position = self._tl_position
        if self._is_playing and self._tl_duration > 0:
            position += self._tl_clock.elapsed() / 1000.0
        if self._tl_duration > 0:
            position = min(position, self._tl_duration)
        return max(0.0, position)

    def progress_fraction(self) -> float:
        if self._tl_duration <= 0:
            return 0.0
        return min(1.0, self.progress_position() / self._tl_duration)

    def _sync_ring_timer(self) -> None:
        want = (
            self._is_playing
            and self._tl_duration > 0
            and self._has_media
            and not self._mini
            and self.isVisible()
        )
        if want and not self._ring_timer.isActive():
            self._ring_timer.start()
        elif not want and self._ring_timer.isActive():
            self._ring_timer.stop()

    def _ring_tick(self) -> None:
        if not (self.isVisible() and self._is_playing and self._tl_duration > 0):
            self._ring_timer.stop()
            return
        self.update(self._ring_update_rect())

    def set_no_media(self) -> None:
        """Медиа нет: скрыться (по настройке) или показать заглушку.

        Между треками плеер (браузер) на ~1 с сообщает «сессии нет». Если
        пока играл трек, реакция откладывается на settings.no_media_delay: придёт
        новый трек — виджет даже не мигнёт.
        """
        # Проверяем только наличие медиа, а не видимость: виджет, скрытый
        # крестиком, иначе «просыпался» бы на каждом таком провале.
        delay_ms = round(self.settings.no_media_delay * 1000)
        if self._has_media and delay_ms > 0:
            if not self._no_media_timer.isActive():
                self._no_media_timer.start(delay_ms)
            return
        self._apply_no_media()

    def _apply_no_media(self) -> None:
        self._no_media_timer.stop()
        logger.info(
            "UI ← no_media: hide_when_no_media=%s hidden=%s",
            self.settings.hide_when_no_media,
            self._user_hidden,
        )
        if self._has_media or self._cover_bytes is not None:
            self._begin_transition()
        self._has_media = False
        self._title = ""
        self._artist = ""
        self._apply_cover(None)
        if not self._dock_manual:
            self._dock_reset()  # без медиа язычок не нужен
        elif self._dock_state is DockState.PEEK:
            self._dock()  # свёрнутый вручную так и остаётся за краем
        self.set_playing(False)
        self.set_modes(None)  # нет плеера — нет и режимов
        self.set_timeline(0.0, 0.0)
        self._restart_marquee()
        self._apply_visibility()
        self.update()

    def set_user_hidden(self, hidden: bool) -> None:
        """Скрытие/показ из трея (побеждает над настройкой «прятать без медиа»)."""
        self._user_hidden = bool(hidden)
        if not hidden:
            # «Показать» из трея/ярлыка снимает крестик и долгую паузу.
            self._dismissed = False
            self._pause_hidden = False
            self._dock_reset()
            self._sync_pause_timer()
        self._apply_visibility()

    def dismiss(self) -> None:
        """Крестик: спрятать до следующего начала воспроизведения.

        Приложение продолжает работать и следить за плеером: виджет
        появится сам, когда музыка снова заиграет (после паузы или в новом
        плеере). Полный выход — ПКМ → «Закрыть» или «Выход» в трее.
        """
        self._dismissed = True
        self._dock_manual = False
        # Совсем, без язычка; домой окно вернётся, когда погаснет (hideEvent).
        self._dock_state = DockState.NORMAL
        self._dock_retract.stop()
        self._set_hover(None)
        self._apply_visibility()

    @property
    def dismissed(self) -> bool:
        return self._dismissed

    @property
    def user_hidden(self) -> bool:
        return self._user_hidden

    def set_button_handlers(self, handlers: dict) -> None:
        """Ставит коллбэки {name: callable} для кнопок prev/play_pause/next."""
        self._button_handlers = dict(handlers)

    # ------------------------------------------------------------------
    # Видимость окна (с плавным проявлением/угасанием)
    # ------------------------------------------------------------------

    def _should_be_visible(self) -> bool:
        if self._user_hidden or self._dismissed or self._pause_hidden:
            return False
        if self._dock_state is DockState.DOCKED:
            return False
        return self._has_media or not self.settings.hide_when_no_media

    def _apply_visibility(self) -> None:
        """Единое правило видимости: скрыт пользователем > нет медиа > показ."""
        if self._should_be_visible():
            self._fade_window_in()
        else:
            self._fade_window_out()
        self._sync_dock_tab()  # крестик/трей прячут и язычок; цвет — по обложке

    def _fade_window_in(self) -> None:
        self._target_visible = True
        if not self.isVisible():
            self._window_opacity.set(0.0)
            self.show()
        self._window_opacity.to(1.0, WINDOW_FADE_IN_MS, ease_out_cubic)

    def _fade_window_out(self) -> None:
        self._target_visible = False
        if not self.isVisible():
            return
        self._window_opacity.to(
            0.0, WINDOW_FADE_OUT_MS, ease_in_out_cubic, on_done=self._finish_hide
        )

    def _finish_hide(self) -> None:
        if not self._target_visible:
            self.hide()

    def _idle_factor(self) -> float:
        """Множитель прозрачности: 1 — мышь над виджетом или функция выключена."""
        if not self.settings.idle_translucent:
            return 1.0
        idle = max(0.2, min(1.0, self.settings.idle_opacity / 100.0))
        return idle + (1.0 - idle) * self._hover_mix.value

    def _apply_window_opacity(self) -> None:
        """Проявление/угасание окна × полупрозрачность без мыши."""
        opacity = self._window_opacity.value * self._idle_factor()
        self.setWindowOpacity(max(0.0, min(1.0, opacity)))

    # ------------------------------------------------------------------
    # Обложка и переход между треками
    # ------------------------------------------------------------------

    def _snapshot(self) -> Frame:
        return Frame(
            title=self._title,
            artist=self._artist,
            has_media=self._has_media,
            cover=self._cover_scaled,
            background=self._background,
            accent=self._accent,
        )

    def _begin_transition(self) -> None:
        """Запомнить текущее содержимое как «старый» слой и начать переход."""
        if not (self._animations and self.isVisible()):
            self._prev = None
            self._xfade.set(1.0)
            return
        self._prev = self._snapshot()
        self._xfade.set(0.0)
        self._xfade.to(1.0, TRACK_XFADE_MS, ease_in_out_cubic, on_done=self._end_transition)

    def _end_transition(self) -> None:
        self._prev = None
        self.update()

    def _clear_cover(self) -> None:
        self._cover_bytes = None
        self._cover = None
        self._cover_scaled = None
        self._background = None
        self._accent = None

    def _apply_cover(self, cover_bytes: Optional[bytes]) -> None:
        """Загружает pixmap, масштабированную копию и размытый фон; None — заглушка."""
        if not cover_bytes:
            self._clear_cover()
            return
        pixmap = QPixmap()
        if not pixmap.loadFromData(cover_bytes):
            logger.warning("не удалось декодировать обложку (%dB)", len(cover_bytes))
            self._clear_cover()
            return
        self._cover_bytes = cover_bytes
        self._cover = pixmap
        self._cover_scaled = pixmap.scaled(
            QSize(COVER_SIZE, COVER_SIZE),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._background = blur_pixmap(pixmap, self._logical_size())
        self._bg_size = self._logical_size()
        self._accent = cover_accent(pixmap)

    # ------------------------------------------------------------------
    # Служебное
    # ------------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Фон считается в логических размерах: при смене масштаба (тот же
        # режим) пересчитывать его не нужно.
        if (
            self._cover is not None
            and not self._cover.isNull()
            and self._bg_size != self._logical_size()
        ):
            self._background = blur_pixmap(self._cover, self._logical_size())
            self._bg_size = self._logical_size()
        self._restart_marquee()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        restore_later_if_minimized(self, event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._restart_marquee()
        self._sync_ring_timer()
        self._refresh_volume()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._mouse_inside = False
        self._cancel_mouse()
        if self._dock_state is DockState.NORMAL:
            self._dock_restore()
        self._sync_dock_tab()
        self._ring_timer.stop()
        self._marquee_frame.stop()
        self._marquee_pause.stop()
        self._marquee_offset = 0.0

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        # Крестика у безрамочного окна нет, но Alt+F4 работает. Считаем это
        # скрытием пользователем: иначе окно само всплывало бы на следующем
        # треке. Вернуть — из трея или повторным запуском приложения.
        self.save_position()
        self._user_hidden = True
        self._target_visible = False
        self._dock_reset()
        super().closeEvent(event)
