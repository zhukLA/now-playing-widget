"""Долгая пауза: виджет уезжает за край, остаётся язычок."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent, QMouseEvent

from media_controller import make_solid_png
from settings import PAUSE_ACTIONS, Settings
from ui.dock import DockState, choose_edge
from ui.theme import SHADOW_MARGIN, TAB_WIDTH


class FakeVolume:
    available = True
    muted = False

    def get(self):
        return 0.5

    def set(self, level):
        return True

    def set_muted(self, muted):
        return True


@pytest.fixture
def make_widget(qapp):
    from ui.widget import NowPlayingWidget

    created = []

    def _make(settings=None, *, animations=False, right=True):
        w = NowPlayingWidget(settings or Settings(), animations=animations, volume=FakeVolume())
        created.append(w)
        w.set_track("Title", "Artist", make_solid_png(64, (30, 160, 220)))
        area = _area()
        x = area.right() - w.width() - 60 if right else area.left() + 60
        w.move(x, area.top() + 200)
        w.show()
        w.set_playing(True)
        return w

    yield _make
    for w in created:
        w._dock_reset()
        w.hide()
        w.deleteLater()


def _area() -> QRect:
    return QGuiApplication.primaryScreen().availableGeometry()


def _pause_long(w) -> None:
    w.set_playing(False)
    w._on_pause_timeout()  # 30 секунд прошли


def _tab_visible(w) -> bool:
    return w._dock_tab is not None and w._dock_tab.isVisible()


def _mouse(kind, widget, pos: QPoint, global_pos: QPoint, button=Qt.MouseButton.LeftButton):
    return QMouseEvent(
        kind, QPointF(pos), QPointF(global_pos), button, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


# --- настройки -------------------------------------------------------------


def test_default_is_dock_after_30_seconds(make_widget) -> None:
    w = make_widget()
    w.set_playing(False)
    assert w.settings.pause_action == "dock"
    assert w._pause_timer.isActive() and w._pause_timer.interval() == 30_000


@pytest.mark.parametrize("action", PAUSE_ACTIONS)
def test_pause_action_roundtrip(action) -> None:
    assert Settings.from_dict(Settings(pause_action=action).to_dict()).pause_action == action


def test_unknown_pause_action_falls_back_to_default() -> None:
    assert Settings.from_dict({"pause_action": "взлететь"}).pause_action == "dock"


def test_old_hide_on_pause_flag_is_migrated() -> None:
    s = Settings.from_dict({"hide_on_pause": True, "hide_on_pause_delay": 15})
    assert (s.pause_action, s.pause_delay) == ("hide", 15)
    # Флажок был выключен (значение по умолчанию) — действует новый язычок.
    s = Settings.from_dict({"hide_on_pause": False, "hide_on_pause_delay": 10})
    assert (s.pause_action, s.pause_delay) == ("dock", 30)


# --- выбор края ------------------------------------------------------------


def test_nearest_free_side_edge() -> None:
    area = QRect(0, 0, 1920, 1080)
    assert choose_edge(area, 1600, True, True) == (True, True)
    assert choose_edge(area, 300, True, True) == (False, True)


def test_edge_with_neighbour_monitor_is_avoided() -> None:
    area = QRect(0, 0, 1920, 1080)
    assert choose_edge(area, 1600, True, False) == (False, True)  # справа монитор
    assert choose_edge(area, 1600, False, False) == (True, False)  # мониторы с двух сторон


# --- уезжаем и возвращаемся ------------------------------------------------


def test_long_pause_leaves_tab_at_right_edge(make_widget) -> None:
    w = make_widget(right=True)
    home = w.pos()
    _pause_long(w)
    assert w.dock_state is DockState.DOCKED
    assert not w.isVisible() and _tab_visible(w)
    tab = w._dock_tab
    assert tab.width() == TAB_WIDTH
    assert tab.geometry().right() == _area().right()
    assert abs(tab.center_y() - (home.y() + w.height() // 2)) <= 1


def test_left_side_widget_docks_to_left_edge(make_widget) -> None:
    w = make_widget(right=False)
    _pause_long(w)
    assert w._dock_tab.x() == _area().left()


def test_hover_tab_peeks_at_edge_then_retracts(make_widget) -> None:
    w = make_widget()
    _pause_long(w)
    w._dock_tab.peek_requested.emit()
    assert w.dock_state is DockState.PEEK
    assert w.isVisible() and not _tab_visible(w)
    assert w.x() + w.width() - SHADOW_MARGIN * w.scale == pytest.approx(_area().right() + 1, abs=1)
    assert w._dock_retract.isActive()
    w._on_dock_retract()  # мышь так и не зашла
    assert w.dock_state is DockState.DOCKED and _tab_visible(w)


def test_does_not_retract_while_mouse_over_widget(make_widget) -> None:
    w = make_widget()
    _pause_long(w)
    w._dock_peek()
    w._mouse_inside = True
    w._on_dock_retract()
    assert w.dock_state is DockState.PEEK and w._dock_retract.isActive()
    w.leaveEvent(None)
    assert w._dock_retract.isActive()


@pytest.mark.parametrize("peek_first", [False, True])
def test_play_returns_widget_home(make_widget, peek_first) -> None:
    w = make_widget()
    home = w.pos()
    _pause_long(w)
    if peek_first:
        w._dock_peek()
    w.set_playing(True)
    assert w.dock_state is DockState.NORMAL
    assert w.isVisible() and not _tab_visible(w)
    assert w.pos() == home


def test_saved_position_is_home_while_docked(make_widget) -> None:
    w = make_widget()
    home = w.pos()
    seen = []
    w.position_changed.connect(lambda x, y: seen.append(QPoint(x, y)))
    _pause_long(w)
    w.save_position()
    w._dock_peek()
    w.save_position()
    assert seen == [home, home]


def test_repeated_pause_events_do_not_undo_dock(make_widget) -> None:
    w = make_widget()
    _pause_long(w)
    w.set_playing(False)
    w.set_track("Next", "Artist", None)  # переключили трек, всё ещё пауза
    assert w.dock_state is DockState.DOCKED and not w.isVisible() and _tab_visible(w)
    assert not w._pause_timer.isActive()


def test_dragging_peeked_widget_sets_new_home(make_widget) -> None:
    w = make_widget()
    _pause_long(w)
    w._dock_peek()
    start = QPoint(230, 40)
    g = w.mapToGlobal(start)
    w.mousePressEvent(_mouse(QMouseEvent.Type.MouseButtonPress, w, start, g))
    w.mouseMoveEvent(_mouse(QMouseEvent.Type.MouseMove, w, start, g + QPoint(-200, 60)))
    w.mouseReleaseEvent(
        _mouse(QMouseEvent.Type.MouseButtonRelease, w, start, g + QPoint(-200, 60))
    )
    moved = w.pos()
    assert w.dock_state is DockState.NORMAL and w._dock_home is None
    assert w._pause_timer.isActive(), "с нового места отсчёт начинается заново"
    w.set_playing(True)
    assert w.pos() == moved


def test_tab_drag_changes_peek_height(make_widget) -> None:
    w = make_widget()
    home = w.pos()
    _pause_long(w)
    tab = w._dock_tab
    g = tab.mapToGlobal(QPoint(3, 10))
    tab.mousePressEvent(_mouse(QMouseEvent.Type.MouseButtonPress, tab, QPoint(3, 10), g))
    tab.mouseMoveEvent(_mouse(QMouseEvent.Type.MouseMove, tab, QPoint(3, 10), g + QPoint(0, 150)))
    tab.mouseReleaseEvent(
        _mouse(QMouseEvent.Type.MouseButtonRelease, tab, QPoint(3, 10), g + QPoint(0, 150))
    )
    assert w.dock_state is DockState.DOCKED, "перетаскивание — не клик"
    w._dock_peek()
    assert w.y() > home.y() + 100
    w.set_playing(True)
    assert w.pos() == home


def test_click_on_tab_peeks(make_widget) -> None:
    w = make_widget()
    _pause_long(w)
    tab = w._dock_tab
    g = tab.mapToGlobal(QPoint(3, 10))
    tab.mousePressEvent(_mouse(QMouseEvent.Type.MouseButtonPress, tab, QPoint(3, 10), g))
    tab.mouseReleaseEvent(_mouse(QMouseEvent.Type.MouseButtonRelease, tab, QPoint(3, 10), g))
    assert w.dock_state is DockState.PEEK


# --- крестик, трей, настройки, нет медиа ------------------------------------


def test_close_button_hides_without_tab(make_widget) -> None:
    w = make_widget()
    home = w.pos()
    _pause_long(w)
    w._dock_peek()
    w.dismiss()
    assert not w.isVisible() and not _tab_visible(w)
    assert w.pos() == home


def test_tray_hide_removes_tab_and_show_restores_home(make_widget) -> None:
    w = make_widget()
    home = w.pos()
    _pause_long(w)
    w.set_user_hidden(True)
    assert not _tab_visible(w)
    w.set_user_hidden(False)
    assert w.isVisible() and w.pos() == home and w.dock_state is DockState.NORMAL
    assert w._pause_timer.isActive()


def test_no_media_removes_tab(make_widget) -> None:
    w = make_widget(Settings(hide_when_no_media=True))
    home = w.pos()
    _pause_long(w)
    w._apply_no_media()
    assert not _tab_visible(w) and not w.isVisible()
    assert w.pos() == home


def test_changing_settings_returns_widget(make_widget) -> None:
    w = make_widget()
    home = w.pos()
    _pause_long(w)
    w.set_settings(Settings(pause_action="none"))
    assert w.isVisible() and not _tab_visible(w) and w.pos() == home
    assert not w._pause_timer.isActive()


def test_resize_from_menu_while_peeking(make_widget) -> None:
    w = make_widget()
    home = w.pos()
    _pause_long(w)
    w._dock_peek()
    w.set_display_mode(0.6, False)
    assert w.dock_state is DockState.NORMAL and w.pos() == home
    assert w._pause_timer.isActive()


# --- с анимацией -----------------------------------------------------------


def test_animated_slide_ends_with_tab_and_back(make_widget, pump) -> None:
    w = make_widget(animations=True)
    home = w.pos()
    _pause_long(w)
    assert w.isVisible(), "ещё уезжает"
    assert pump(lambda: not w.isVisible() and _tab_visible(w), timeout=2.0)
    w._dock_peek()
    assert pump(lambda: w.pos() == w._dock_peek_pos(), timeout=2.0)
    w.set_playing(True)
    assert pump(lambda: w.pos() == home and w._dock_home is None, timeout=2.0)


def test_play_during_slide_cancels_docking(make_widget, pump) -> None:
    w = make_widget(animations=True)
    home = w.pos()
    _pause_long(w)
    w.set_playing(True)  # передумали на полпути
    assert pump(lambda: w.pos() == home and w._dock_home is None, timeout=2.0)
    pump(lambda: False, timeout=0.4)
    assert w.isVisible() and not _tab_visible(w)


# --- сворачивание вручную ---------------------------------------------------


def test_manual_dock_stays_when_music_plays(make_widget) -> None:
    w = make_widget()
    w.toggle_dock()
    assert w.dock_state is DockState.DOCKED
    assert not w.isVisible() and _tab_visible(w)
    w.set_playing(False)
    w.set_playing(True)
    w.set_track("Next", "Artist", None)
    assert w.dock_state is DockState.DOCKED and not w.isVisible()


def test_toggle_on_peeked_widget_returns_home(make_widget) -> None:
    w = make_widget()
    home = w.pos()
    w.toggle_dock()
    w._dock_peek()
    w.toggle_dock()
    assert w.dock_state is DockState.NORMAL
    assert w.isVisible() and w.pos() == home and not _tab_visible(w)


def test_peeked_manual_dock_still_retracts(make_widget) -> None:
    w = make_widget()
    w._mouse_inside = True  # нажали стрелку мышью
    w.toggle_dock()
    w._dock_peek()
    w._on_dock_retract()
    assert w.dock_state is DockState.DOCKED


def test_enter_docks(make_widget) -> None:
    w = make_widget()
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert w.dock_state is DockState.DOCKED


@pytest.mark.parametrize("mini", [False, True])
def test_dock_button_does_not_overlap_others(make_widget, mini) -> None:
    w = make_widget(Settings(mini=mini))
    button = w._dock_button_rect()
    others = [*w._button_rects().values(), w._close_rect()]
    if not mini:
        others.append(w._title_rect())
    assert w._card_rect().contains(button)
    assert not any(button.intersects(rect) for rect in others)
    assert w._button_at(button.center()) == "dock"


def test_double_click_on_cover_docks(make_widget) -> None:
    w = make_widget()
    s = w._effective_scale()
    center = w._cover_rect().center()
    pos = QPoint(round(center.x() * s), round(center.y() * s))
    w.mouseDoubleClickEvent(_mouse(QEvent.Type.MouseButtonDblClick, w, pos, w.mapToGlobal(pos)))
    assert w.dock_state is DockState.DOCKED


def test_close_clears_manual_dock(make_widget) -> None:
    w = make_widget()
    w.toggle_dock()
    w._dock_peek()
    w.dismiss()
    w.set_playing(False)
    w.set_playing(True)
    assert w.dock_state is DockState.NORMAL and w.isVisible()


@pytest.mark.parametrize("docked", [False, True], ids=["widget", "tab"])
def test_minimized_window_comes_back(make_widget, qapp, monkeypatch, docked) -> None:
    """Другая программа свернула окно: без возврата остаётся огрызок на экране."""
    from PySide6.QtTest import QTest

    from ui import winstate

    monkeypatch.setattr(winstate, "RESTORE_DELAY_MS", 0)
    w = make_widget()
    if docked:
        _pause_long(w)
    window = w._dock_tab if docked else w
    window.setWindowState(Qt.WindowState.WindowMinimized)
    assert window.isMinimized()
    QTest.qWait(50)
    assert window.isVisible() and not window.isMinimized()


def test_tab_color_follows_late_cover(make_widget) -> None:
    """Обложка пришла отдельно, после трека, — язычок берёт её цвет."""
    w = make_widget()
    w.toggle_dock()
    w.set_track("Next", "Artist", None)
    w.set_cover(make_solid_png(64, (220, 40, 40)))
    assert w._dock_tab._color == w._ring_color()
    assert w._dock_tab._color.red() > w._dock_tab._color.blue()
