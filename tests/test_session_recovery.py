"""Сбои чтения плеера, гонка при смене плеера и список «не показывать».

Случай из лога (2026-11-25): Windows один раз ответила «Устройство не готово»,
виджет отписался от играющего Chrome и пропал до перезапуска.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import media_controller as mc
from media.sessions import is_ignored
from media_controller import MediaController

PLAYING, PAUSED = 4, 5


class Session:
    """Плеер, который можно «сломать»: fail — сколько чтений подряд упадут."""

    def __init__(self, aumid: str, title: str = "", status: int = PLAYING) -> None:
        self.source_app_user_model_id = aumid
        self.title = title
        self.status = status
        self.fail = 0
        self.info_broken = False
        self.delay = 0.0
        self.reads = 0
        self.unsubscribed = 0

    async def try_get_media_properties_async(self):
        self.reads += 1
        await asyncio.sleep(self.delay)
        if self.fail > 0:
            self.fail -= 1
            raise PermissionError("Устройство не готово")
        return SimpleNamespace(title=self.title, artist="A", thumbnail=None)

    def get_playback_info(self):
        if self.info_broken:
            raise OSError("RPC server unavailable")
        return SimpleNamespace(playback_status=self.status)

    def get_timeline_properties(self):
        return None

    def add_media_properties_changed(self, handler):
        return 1

    def add_playback_info_changed(self, handler):
        return 2

    def remove_media_properties_changed(self, token):
        self.unsubscribed += 1

    def remove_playback_info_changed(self, token):
        pass


class Manager:
    def __init__(self, *sessions, current=None) -> None:
        self.sessions = list(sessions)
        self.current = current

    def get_sessions(self):
        return list(self.sessions)

    def get_current_session(self):
        if self.current is not None:
            return self.current
        return self.sessions[0] if self.sessions else None


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(mc, "REFRESH_DEBOUNCE", 0.01)
    monkeypatch.setattr(mc, "READ_RETRY_DELAYS", (0.02, 0.02, 0.02))


def _run(manager, scenario, ignored=()):
    """Контроллер без потока: сценарий идёт в своём цикле. → (контроллер, события)."""
    controller = MediaController(mock=False, ignored_apps=ignored)
    controller._manager = manager
    events: list = []
    controller.track_changed.connect(lambda t, a, c: events.append(t))
    controller.no_media.connect(lambda: events.append(None))
    controller.sessions_changed.connect(
        lambda infos, pinned: events.append([i.label for i in infos])
    )

    async def main():
        controller._apply_sessions(manager)
        await asyncio.sleep(0.08)
        await scenario(controller)

    asyncio.run(main())
    return controller, [e for e in events if not isinstance(e, list)], events


def test_single_failure_does_not_hide_playing_player() -> None:
    chrome = Session("Chrome", "Song")

    async def scenario(c):
        chrome.fail = 1
        c._schedule_refresh(with_cover=False)
        await asyncio.sleep(0.2)

    controller, shown, _ = _run(Manager(chrome), scenario)
    assert shown == ["Song"]  # ни одного «нет медиа»
    assert controller._session is chrome and chrome.unsubscribed == 0
    assert controller._read_failures == 0


def test_dead_player_gives_up_once_then_comes_back() -> None:
    chrome = Session("Chrome", "Song")

    async def scenario(c):
        before = chrome.reads
        chrome.fail = 100
        c._schedule_refresh(with_cover=False)
        await asyncio.sleep(0.4)
        assert chrome.reads - before == 4  # чтение и три повтора, без цикла
        chrome.fail = 0
        c._schedule_refresh(with_cover=False)  # пришло событие от плеера
        await asyncio.sleep(0.1)

    controller, shown, _ = _run(Manager(chrome), scenario)
    assert shown == ["Song", None, "Song"]
    assert controller._session is chrome


def test_broken_playback_info_is_bounded_too() -> None:
    chrome = Session("Chrome", "Song")

    async def scenario(c):
        before = chrome.reads
        chrome.info_broken = True
        c._schedule_refresh(with_cover=False)
        await asyncio.sleep(0.4)
        assert chrome.reads - before == 4

    _, shown, _ = _run(Manager(chrome), scenario)
    assert shown == ["Song", None]


def test_error_of_previous_player_does_not_drop_new_one(monkeypatch) -> None:
    monkeypatch.setattr(mc, "READ_RETRY_DELAYS", ())  # любая засчитанная ошибка видна
    old, new = Session("Chrome", "Old"), Session("Spotify", "New")
    manager = Manager(old)

    async def scenario(c):
        old.delay, old.fail = 0.05, 1
        c._schedule_refresh(with_cover=False)
        await asyncio.sleep(0.03)  # чтение старого плеера ещё идёт
        # Окно гонки — пока refresh нового плеера ждёт дебаунса.
        monkeypatch.setattr(mc, "REFRESH_DEBOUNCE", 0.06)
        manager.sessions = [new]
        c._apply_sessions(manager)
        await asyncio.sleep(0.25)

    controller, shown, _ = _run(manager, scenario)
    assert shown == ["Old", "New"]
    assert controller._session is new


def test_closed_player_switches_to_another() -> None:
    chrome, spotify = Session("Chrome", "One"), Session("Spotify", "Two")
    manager = Manager(chrome)

    async def scenario(c):
        manager.sessions = [spotify]
        chrome.fail = 1
        c._schedule_refresh(with_cover=False)
        await asyncio.sleep(0.15)

    controller, shown, _ = _run(manager, scenario)
    assert shown == ["One", "Two"]
    assert controller._session is spotify


# --- список «не показывать» -------------------------------------------------


def test_is_ignored_matches_app_id_and_menu_name() -> None:
    names = ["WhatsApp", "telegram", "Медиаплеер"]
    assert is_ignored("5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App", names)
    assert is_ignored("Telegram.TelegramDesktop", names)
    assert is_ignored("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic", names)
    assert not is_ignored("Chrome", names)
    assert not is_ignored(None, names)
    assert not is_ignored("Chrome", [""])


def test_voice_message_does_not_replace_paused_player() -> None:
    chrome = Session("Chrome", "Song", PAUSED)
    voice = Session("5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App", "Voice")
    manager = Manager(chrome)

    async def scenario(c):
        manager.sessions = [voice, chrome]
        manager.current = voice
        c._apply_sessions(manager)
        await asyncio.sleep(0.08)

    controller, shown, events = _run(manager, scenario, ignored=("WhatsApp",))
    assert shown == ["Song"]
    assert controller._session is chrome
    assert voice.reads == 0
    assert events[-1] == ["Chrome"]  # и в меню «Плеер» его нет


def test_only_ignored_player_means_no_media() -> None:
    voice = Session("Telegram.TelegramDesktop", "Voice")

    async def scenario(c):
        pass

    controller, shown, _ = _run(Manager(voice), scenario, ignored=("Telegram",))
    assert controller._session is None
    assert "Voice" not in shown


def test_ignored_apps_can_change_at_runtime() -> None:
    chrome, spotify = Session("Chrome", "One"), Session("Spotify", "Two")

    async def scenario(c):
        await c._set_ignored_apps(("chrome",))
        await asyncio.sleep(0.08)

    controller, shown, _ = _run(Manager(chrome, spotify), scenario)
    assert shown == ["One", "Two"]
    assert controller._session is spotify
