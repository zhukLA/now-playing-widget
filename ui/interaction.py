"""Взаимодействие с пользователем: мышь, колесо, клавиатура, меню."""

from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QAction, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QMenu

from ui.anim import ease_in_out_cubic, ease_out_cubic, spring
from ui.dock import DockState
from ui.glyphs import ring_samples
from ui.imaging import elide
from ui.theme import (
    BUTTONS_IN_MS,
    BUTTONS_OUT_MS,
    DOCK_RETRACT_MS,
    EXTRA_NAMES,
    HOVER_IN_MS,
    HOVER_OUT_MS,
    IDLE_FADE_MS,
    KEY_BUTTONS,
    KEY_PEEK_MS,
    PRESS_MS,
    RELEASE_MS,
    REPEAT_LABELS,
    RING_HIT_DISTANCE,
    SIZE_PRESETS,
    VOLUME_STEP,
)

logger = logging.getLogger("npw.ui")


class InteractionMixin:
    """Мышь, колесо, клавиатура, подсказки и меню."""

    def _button_enabled(self, name: str) -> bool:
        if name in EXTRA_NAMES:
            return True  # закрыть и громкость работают и без медиа
        if not self._has_media:
            return False
        if name == "shuffle":
            return self._shuffle_supported
        if name == "repeat":
            return self._repeat_supported
        return True

    def _button_tooltip(self, name: str) -> str:
        if name == "close":
            return "Скрыть до следующего воспроизведения"
        if name == "dock":
            return "Вернуть на место" if self._dock_state is DockState.PEEK else "Убрать за край"
        if name == "volume":
            if not self._volume_backend.available:
                return "Громкость недоступна"
            if self._volume_muted:
                return "Включить звук"
            return f"Громкость: {round(self._volume_level * 100)}% (клик — без звука)"
        if name == "shuffle":
            if not self._shuffle_supported:
                return "Перемешивание — плеер не поддерживает"
            return "Перемешивание: " + ("вкл" if self._shuffle else "выкл")
        if name == "repeat":
            if not self._repeat_supported:
                return "Повтор — плеер не поддерживает"
            return "Повтор: " + REPEAT_LABELS.get(self._repeat or "off", "выкл")
        if name == "play_pause":
            return "Пауза" if self._is_playing else "Воспроизвести"
        return "Предыдущий трек" if name == "prev" else "Следующий трек"

    def _update_tooltip(self) -> None:
        name = self._hover_button
        show = name is not None and (self._has_media or name in EXTRA_NAMES)
        self.setToolTip(self._button_tooltip(name) if show else "")

    # ------------------------------------------------------------------
    # Мышь: hover, кнопки, перетаскивание
    # ------------------------------------------------------------------

    def enterEvent(self, event) -> None:  # noqa: N802
        self._mouse_inside = True
        # Могли подключить наушники: берём громкость текущего устройства.
        self._refresh_volume()
        self._buttons.to(1.0, BUTTONS_IN_MS, ease_out_cubic)
        self._hover_mix.to(1.0, HOVER_IN_MS, ease_out_cubic)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._mouse_inside = False
        self._set_hover(None)
        self._buttons.to(0.0, BUTTONS_OUT_MS, ease_in_out_cubic)
        self._hover_mix.to(0.0, IDLE_FADE_MS, ease_in_out_cubic)
        self._set_cover_hover(False, None)
        if not self._volume_dragging:
            self._set_volume_open(False)
        if not self._resizing:
            self._set_grip_hover(False)
        if self._dock_state is DockState.PEEK:
            self._dock_retract.start(DOCK_RETRACT_MS)
        super().leaveEvent(event)

    # -- обложка и кольцо: время трека, перемотка -----------------------------

    def _set_cover_hover(self, on: bool, ring_fraction: Optional[float]) -> None:
        """Наведение на обложку/кольцо: время поверх обложки и точка перемотки."""
        if ring_fraction != self._ring_hover:
            self._ring_hover = ring_fraction
            self.update(self._ring_update_rect())
        target = 1.0 if on else 0.0
        if self._cover_hover.target != target:
            self._cover_hover.to(target, HOVER_IN_MS if on else HOVER_OUT_MS, ease_out_cubic)
        self._update_cursor()

    def _update_cover_hover(self, lpos: QPoint) -> None:
        if self._mini or not self._mouse_inside or not self._has_media:
            self._set_cover_hover(False, None)
            return
        fraction = self._ring_fraction_at(lpos) if self._can_seek() else None
        on = fraction is not None or self._cover_rect().contains(lpos)
        self._set_cover_hover(on, fraction)

    def _can_seek(self) -> bool:
        return (
            self._seek_supported
            and self._has_media
            and self._tl_duration > 0
            and not self._mini
        )

    def _ring_fraction_at(self, pos: QPoint | QPointF) -> Optional[float]:
        """Доля трека в точке кольца под курсором (None — курсор не на кольце)."""
        if self._mini:
            return None
        samples = ring_samples(*self._ring_cache_key())
        px, py = float(pos.x()), float(pos.y())
        best_index, best_dist = -1, RING_HIT_DISTANCE**2
        for index, (sx, sy) in enumerate(samples):
            d = (sx - px) ** 2 + (sy - py) ** 2
            if d <= best_dist:
                best_index, best_dist = index, d
        if best_index < 0:
            return None
        return best_index / len(samples)

    def _request_seek(self, fraction: float) -> None:
        """Клик по кольцу: сразу двигаем кольцо и просим плеер перемотать."""
        position = max(0.0, min(1.0, fraction)) * self._tl_duration
        logger.info("UI: перемотка на %.0f%%", fraction * 100)
        self.set_timeline(position, self._tl_duration)
        self.seek_requested.emit(position)

    def _update_cursor(self) -> None:
        if self._grip_active or self._resizing:
            shape = Qt.CursorShape.SizeFDiagCursor
        elif self._ring_hover is not None and self._can_seek():
            shape = Qt.CursorShape.PointingHandCursor
        else:
            shape = Qt.CursorShape.ArrowCursor
        if self.cursor().shape() != shape:
            self.setCursor(shape)

    # -- громкость -----------------------------------------------------------

    def _refresh_volume(self) -> None:
        level = self._volume_backend.get()
        if level is not None:
            self._volume_level = level
            self._volume_muted = self._volume_backend.muted

    def _set_volume_open(self, wanted: bool) -> None:
        if wanted == self._volume_wanted:
            return
        self._volume_wanted = wanted
        if wanted:
            self._refresh_volume()
            self._volume_open.to(1.0, HOVER_IN_MS, ease_out_cubic)
        else:
            self._volume_open.to(0.0, HOVER_OUT_MS, ease_in_out_cubic)

    def _update_volume_hover(self, lpos: QPoint) -> None:
        if self._mini or not self._volume_backend.available:
            self._set_volume_open(False)
            return
        if self._volume_wanted:
            inside = self._volume_hit_area().contains(lpos)
        else:
            inside = self._volume_icon_rect().contains(lpos)
        self._set_volume_open(inside)

    def _set_volume(self, level: float) -> None:
        level = max(0.0, min(1.0, level))
        self._volume_level = level
        self._volume_backend.set(level)
        if self._volume_muted and level > 0.0:
            self._volume_muted = False
            self._volume_backend.set_muted(False)
        self.update()

    def _volume_from_y(self, y: float) -> float:
        track = self._volume_track_rect()
        return (track.bottom() - y) / max(1.0, track.height())

    def _toggle_mute(self) -> None:
        self._refresh_volume()
        self._volume_muted = not self._volume_muted
        self._volume_backend.set_muted(self._volume_muted)
        self._update_tooltip()
        self.update()

    def _wheel_steps(self, event, zone: str) -> int:
        """Целые «щелчки» колеса (по 120). Тачпад шлёт много мелких событий —
        копим; горизонтальная прокрутка (y = 0) шагов не даёт."""
        dy = event.angleDelta().y()
        if zone != self._wheel_zone or dy * self._wheel_accum < 0:
            self._wheel_accum = 0  # другая зона или разворот — счёт заново
        self._wheel_zone = zone
        self._wheel_accum += dy
        steps = int(self._wheel_accum / 120)
        self._wheel_accum -= steps * 120
        return steps

    def wheelEvent(self, event) -> None:  # noqa: N802
        lpos = self._to_logical(event.position())
        if (
            not self._mini
            and len(self._sessions) > 1
            and self._ring_rect().contains(QPointF(lpos))
        ):
            # Колесо по обложке — следующий/предыдущий плеер.
            steps = self._wheel_steps(event, "player")
            if steps:
                self.session_cycle_requested.emit(-1 if steps > 0 else 1)
            event.accept()
            return
        if (
            not self._mini
            and self._volume_backend.available
            and self._volume_hit_area().contains(lpos)
        ):
            steps = self._wheel_steps(event, "volume")
            if steps:
                self._refresh_volume()
                self._set_volume(self._volume_level + VOLUME_STEP * steps)
                self._set_volume_open(True)
            event.accept()
            return
        super().wheelEvent(event)

    def _set_grip_hover(self, on: bool) -> None:
        if on == self._grip_active:
            return
        self._grip_active = on
        self._grip_hover.to(1.0 if on else 0.0, HOVER_IN_MS if on else HOVER_OUT_MS, ease_out_cubic)
        self._update_cursor()

    def _set_hover(self, name: Optional[str]) -> None:
        if name == self._hover_button:
            return
        if self._hover_button is not None:
            self._hover[self._hover_button].to(0.0, HOVER_OUT_MS, ease_in_out_cubic)
        if name is not None:
            self._hover[name].to(1.0, HOVER_IN_MS, ease_out_cubic)
        self._hover_button = name
        self._update_tooltip()

    def _release_press(self) -> None:
        if self._pressed_button is not None:
            self._press[self._pressed_button].to(0.0, RELEASE_MS, spring)
            self._pressed_button = None

    def _cancel_mouse(self) -> None:
        """Окно скрылось с зажатой кнопкой мыши: отпускание уже не придёт, и
        без сброса окно потом ездило бы за курсором."""
        if self._volume_dragging:
            self._volume_dragging = False
            self._set_volume_open(False)
        self._dragging = self._drag_moved = self._resizing = False
        self._ring_pressed = False
        self._release_press()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._resizing:
            dx = event.globalPosition().toPoint().x() - self._resize_start_global.x()
            self._resize_to_width(self._resize_start_width + dx)
            event.accept()
            return
        if self._volume_dragging:
            self._set_volume(self._volume_from_y(self._to_logical(event.position()).y()))
            event.accept()
            return
        if self._dragging:
            delta = event.globalPosition().toPoint() - self._press_global
            if not self._drag_moved and manhattan(delta) > 3:
                self._drag_moved = True
                self._dock_forget()  # перетащили — новое место и есть настоящее
                self._release_press()  # начали тащить — это не нажатие кнопки
                self._ring_pressed = False  # и не клик по кольцу
                self._set_hover(None)
                self._set_cover_hover(False, None)
            if self._drag_moved:
                target = self._drag_offset + delta
                # Alt при перетаскивании отключает прилипание.
                if self.settings.snap_to_edges and not (
                    event.modifiers() & Qt.KeyboardModifier.AltModifier
                ):
                    target = self._snap_position(target)
                self.move(target)
            event.accept()
            return

        pos = self._to_logical(event.position())
        self._set_hover(self._button_at(pos) if self._mouse_inside else None)
        self._update_volume_hover(pos)
        self._update_cover_hover(pos)
        self._set_grip_hover(self._mouse_inside and self._grip_rect().contains(pos))
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            # Клик по виджету даёт ему фокус клавиатуры.
            self.activateWindow()
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            pos = self._to_logical(event.position())
            if self._grip_rect().contains(pos):
                # Угол: тянем — меняется размер (а не двигается окно).
                self._dock_forget()
                self._resizing = True
                self._resize_start_global = event.globalPosition().toPoint()
                self._resize_start_width = self.width()
                event.accept()
                return
            if (
                not self._mini
                and self._volume_open.value > 0.5
                and self._volume_popup_rect().adjusted(-3, -3, 3, 3).contains(pos)
            ):
                self._volume_dragging = True
                self._set_volume(self._volume_from_y(pos.y()))
                event.accept()
                return
            self._dragging = True
            self._drag_moved = False
            self._press_global = event.globalPosition().toPoint()
            self._drag_offset = self.pos()
            # Клик по кольцу = перемотка (на отпускании, если окно не тащили).
            self._ring_pressed = self._can_seek() and self._ring_fraction_at(pos) is not None
            name = self._button_at(pos)
            if name is not None and self._button_enabled(name):
                self._pressed_button = name
                self._press[name].to(1.0, PRESS_MS, ease_out_cubic)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._resizing:
            self._resizing = False
            self._clamp_to_screen()
            self.scale_changed.emit(self._scale, self._mini)
            self.save_position()
            self._set_grip_hover(self._grip_rect().contains(self._to_logical(event.position())))
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._volume_dragging:
            self._volume_dragging = False
            self._update_volume_hover(self._to_logical(event.position()))
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            pressed = self._pressed_button
            ring_pressed, self._ring_pressed = self._ring_pressed, False
            self._release_press()
            lpos = self._to_logical(event.position())
            if self._drag_moved:
                self.save_position()
            elif pressed is not None and self._button_at(lpos) == pressed:
                self._on_button_clicked(pressed)
            elif ring_pressed and self._can_seek():
                fraction = self._ring_fraction_at(lpos)
                if fraction is not None:
                    self._request_seek(fraction)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        """Двойной клик по обложке — за край и обратно."""
        pos = self._to_logical(event.position())
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not self._mini
            and self._cover_rect().contains(pos)
            and not (self._can_seek() and self._ring_fraction_at(pos) is not None)
        ):
            self._dragging = False
            self.toggle_dock()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)  # в остальных местах — обычное нажатие

    def _on_button_clicked(self, name: str) -> None:
        if name == "dock":
            self.toggle_dock()
            return
        if name == "close":
            self.dismiss()
            return
        if name == "volume":
            self._toggle_mute()
            return
        # Подключается из main.py к MediaController.
        handler = self._button_handlers.get(name)
        if handler is not None:
            handler()

    # ------------------------------------------------------------------
    # Клавиатура (только когда виджет в фокусе)
    # ------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        """Пробел — плей/пауза, ← → — треки, ↑ ↓ — громкость, Enter — за край, Esc — спрятать."""
        blocking = (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        )
        if event.modifiers() & blocking:
            super().keyPressEvent(event)  # Alt+F4 и прочие сочетания не трогаем
            return
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            # Автоповтор разрешён: удержание плавно меняет громкость.
            self._key_volume(VOLUME_STEP if key == Qt.Key.Key_Up else -VOLUME_STEP)
        elif key == Qt.Key.Key_Escape:
            self.dismiss()
        elif key in KEY_BUTTONS:
            # Удержание не должно «пролистывать» треки и мигать паузой.
            if not event.isAutoRepeat():
                self._key_button(KEY_BUTTONS[key])
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def _key_button(self, name: str) -> None:
        if not self._button_enabled(name):
            return
        # Та же «пружина», что при клике мышью, — видно, что клавиша сработала.
        self._press[name].set(1.0)
        self._press[name].to(0.0, RELEASE_MS, spring)
        self._start_key_peek()
        self._on_button_clicked(name)

    def _key_volume(self, step: float) -> None:
        # Сначала сверяем устройство: оно могло появиться или смениться.
        self._refresh_volume()
        if not self._volume_backend.available:
            return
        self._set_volume(self._volume_level + step)
        if not self._mini:
            self._set_volume_open(True)
            self._start_key_peek()

    def _start_key_peek(self) -> None:
        self._buttons.to(1.0, BUTTONS_IN_MS, ease_out_cubic)
        self._key_peek.start(KEY_PEEK_MS)

    def _end_key_peek(self) -> None:
        if self._mouse_inside:
            return  # мышь над виджетом — всё решает наведение
        self._set_volume_open(False)
        self._buttons.to(0.0, BUTTONS_OUT_MS, ease_in_out_cubic)

    # ------------------------------------------------------------------
    # Контекстное меню
    # ------------------------------------------------------------------

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu(self)
        top_action = _add_checkable(menu, "Поверх всех окон", self.settings.always_on_top)
        autostart_action = _add_checkable(menu, "Автозапуск", self.settings.autostart_enabled)
        size_actions = self._add_size_menu(menu)
        session_actions = self._add_player_menu(menu)
        menu.addSeparator()
        settings_action = menu.addAction("Настройки")
        close_action = menu.addAction("Закрыть")

        chosen = menu.exec(event.globalPos())
        # Иначе меню копились бы до выхода; удалится после этого обработчика.
        menu.deleteLater()
        if chosen in session_actions:
            self.session_selected.emit(session_actions[chosen])
        elif chosen in size_actions:
            scale, mini = size_actions[chosen]
            self.set_display_mode(scale, mini)
        elif chosen is top_action:
            self.always_on_top_toggled.emit(top_action.isChecked())
        elif chosen is autostart_action:
            self.autostart_toggled.emit(autostart_action.isChecked())
        elif chosen is settings_action:
            self.settings_requested.emit()
        elif chosen is close_action:
            self.quit_requested.emit()

    def _add_size_menu(self, menu: QMenu) -> dict:
        """Подменю «Размер»: {действие: (масштаб, мини-режим)}."""
        submenu = menu.addMenu("Размер")
        actions: dict = {}
        for label, scale, mini in SIZE_PRESETS:
            checked = mini == self._mini and (mini or abs(scale - self._scale) < 0.02)
            actions[_add_checkable(submenu, label, checked)] = (scale, mini)
        return actions

    def _add_player_menu(self, menu: QMenu) -> dict:
        """Подменю «Плеер» (если источников звука несколько): {действие: ключ}."""
        if len(self._sessions) < 2:
            return {}
        submenu = menu.addMenu("Плеер")
        auto = _add_checkable(submenu, "Автоматически (что играет)", not self._sessions_pinned)
        actions: dict = {auto: None}
        submenu.addSeparator()
        for info in self._sessions:
            label = info.label
            if info.title:
                label = f"{label} — {elide(info.title, menu.font(), 260)}"
            if info.playing:
                label = "▶  " + label
            checked = info.current and self._sessions_pinned
            actions[_add_checkable(submenu, label, checked)] = info.key
        return actions


def _add_checkable(menu: QMenu, label: str, checked: bool) -> QAction:
    action = menu.addAction(label)
    action.setCheckable(True)
    action.setChecked(bool(checked))
    return action


def manhattan(point: QPoint) -> int:
    return abs(point.x()) + abs(point.y())
