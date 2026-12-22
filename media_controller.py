"""Работа с Windows System Media Transport Controls (SMTC) и MOCK-режим.

Архитектура:
  * ``MediaController`` (QObject) — публикует Qt-сигналы в GUI-поток;
  * ``_LoopThread`` (QThread) — отдельный поток с собственным asyncio-циклом,
    в котором выполняются ВСЕ WinRT-вызовы;
  * колбэки WinRT приходят из чужих потоков и пробрасываются в свой цикл через
    ``loop.call_soon_threadsafe``; команды из GUI — через
    ``asyncio.run_coroutine_threadsafe``;
  * импорты winrt ленивые (внутри async-методов), поэтому MOCK-режим и тесты
    работают без установленных winrt-пакетов.

ВАЖНО (причина найденного бага): в winrt-пакетах 3.x методы SMTC-сессии имеют
другие имена, чем в старом ``winsdk``:
  * ``try_get_media_properties_async()`` (await), НЕ ``try_get_media_properties()``;
  * ``try_toggle_play_pause_async()`` / ``try_skip_next_async()`` /
    ``try_skip_previous_async()``.
Вызов несуществующего имени бросал AttributeError, который ошибочно трактовался
как «сессия закрылась» и приводил к no_media() при живой сессии.
Второй уровень того же бага: async-методы возвращают ``_IAsyncOperation``,
который awaitable, НО не является coroutine — проверка ``asyncio.iscoroutine``
пропускала await, и наружу утекал объект операции без ``title``/``thumbnail``
(title_len=0). Используйте ``inspect.isawaitable`` (см. ``_await_if_needed``).

Среда: ``NOW_PLAYING_DEBUG=1`` — DEBUG-лог; ``NOW_PLAYING_MOCK=1`` — MOCK-режим.

Устройство: пакет ``media`` — ``models`` (разбор данных), ``commands``
(вызовы сессии), ``sessions`` и ``players`` (несколько плееров),
``cover`` (обложка), ``mock`` (имитация). Этот модуль — контроллер
и прежняя точка импорта.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable, Iterable, Optional

from PySide6.QtCore import QObject, QThread, Signal

from media.commands import (
    COMMAND_METHODS,
    PROPS_METHODS,
    REPEAT_METHOD,
    SEEK_METHOD,
    SHUFFLE_METHOD,
    TICKS_PER_SECOND,
    get_media_properties,
    invoke_command,
    seek_session,
    set_repeat_mode,
    set_shuffle,
)
from media.cover import COVER_READ_TIMEOUT, COVER_RETRY_DELAYS, cover_sha1, CoverMixin
from media.mock import (
    MOCK_ENV_VAR,
    MOCK_INTERVAL,
    MOCK_TRACKS,
    MockSession,
    MockTrack,
    is_mock_mode,
    make_solid_png,
)
from media.models import (
    PLAYBACK_STATUS_PLAYING,
    REPEAT_ALL,
    REPEAT_CYCLE,
    REPEAT_OFF,
    REPEAT_ONE,
    to_seconds,
    PlaybackModes,
    TrackInfo,
    has_thumbnail,
    is_playing_status,
    next_repeat_mode,
    parse_media_properties,
    parse_playback_modes,
    parse_timeline,
    repeat_mode_from_winrt,
    repeat_mode_to_winrt,
    session_playback_status,
)
from media.players import PlayersMixin
from media.sessions import (
    session_aumid,
    SessionInfo,
    app_label,
    choose_session,
    key_of,
    pick_session,
    resolve_in_list,
    session_keys,
)

logger = logging.getLogger("npw.media")

__all__ = [
    "COMMAND_METHODS",
    "COVER_READ_TIMEOUT",
    "COVER_RETRY_DELAYS",
    "MOCK_ENV_VAR",
    "MOCK_INTERVAL",
    "MOCK_TRACKS",
    "MediaController",
    "MockSession",
    "MockTrack",
    "PLAYBACK_STATUS_PLAYING",
    "PROPS_METHODS",
    "PlaybackModes",
    "REFRESH_DEBOUNCE",
    "REPEAT_ALL",
    "REPEAT_CYCLE",
    "REPEAT_METHOD",
    "REPEAT_OFF",
    "REPEAT_ONE",
    "SEEK_METHOD",
    "SHUFFLE_METHOD",
    "SessionInfo",
    "TICKS_PER_SECOND",
    "TIMELINE_POLL",
    "TrackInfo",
    "app_label",
    "choose_session",
    "get_media_properties",
    "has_thumbnail",
    "invoke_command",
    "is_mock_mode",
    "is_playing_status",
    "key_of",
    "make_solid_png",
    "next_repeat_mode",
    "parse_media_properties",
    "parse_playback_modes",
    "parse_timeline",
    "pick_session",
    "repeat_mode_from_winrt",
    "repeat_mode_to_winrt",
    "resolve_in_list",
    "seek_session",
    "session_keys",
    "session_playback_status",
    "set_repeat_mode",
    "set_shuffle",
]


#: Дебаунс refresh: события пачкой в пределах этого окна → один refresh.
REFRESH_DEBOUNCE = 0.15  # сек
#: Как часто перечитывать позицию трека у плеера, сек (между опросами
#: виджет сам двигает кольцо прогресса по своим часам).
TIMELINE_POLL = 2.0
#: Плеер не ответил, но никуда не делся (Windows: «Устройство не готово») —
#: перечитываем через эти паузы, прежде чем признать «нет медиа».
READ_RETRY_DELAYS = (0.5, 1.0, 2.0)  # сек


# ---------------------------------------------------------------------------
# Поток с asyncio-циклом
# ---------------------------------------------------------------------------


class _LoopThread(QThread):
    """Отдельный поток: создаёт asyncio-цикл и крутит его до остановки."""

    def __init__(self, controller: "MediaController") -> None:
        super().__init__(controller)
        self._controller = controller
        self.ready = threading.Event()
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    def run(self) -> None:  # noqa: D102
        logger.info("asyncio-цикл: запуск потока")
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        self._controller._loop = loop
        self.ready.set()
        try:
            loop.run_forever()
        except Exception:
            logger.exception("asyncio-цикл упал")
            raise
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                logger.exception("ошибка при остановке asyncio-цикла")
            finally:
                asyncio.set_event_loop(None)
                loop.close()
                logger.info("asyncio-цикл: поток остановлен")


class MediaController(PlayersMixin, CoverMixin, QObject):
    """Мост между SMTC (или MOCK) и UI. Все сигналы — только в GUI-поток."""

    #: (title, artist, cover_bytes | None)
    track_changed = Signal(str, str, object)
    #: (cover_bytes | None) — обложка обновилась БЕЗ смены трека
    #: (Chrome сначала отдаёт запасную картинку, настоящую — позже)
    cover_changed = Signal(object)
    #: (is_playing,)
    playback_state_changed = Signal(bool)
    #: медиа отсутствует (нет сессии / сессия закрыта / winrt недоступен)
    no_media = Signal()
    #: (PlaybackModes,) — повтор/перемешивание и их поддержка плеером
    modes_changed = Signal(object)
    #: (позиция, длительность) в секундах; длительность 0 — неизвестна
    timeline_changed = Signal(float, float)
    #: (list[SessionInfo], закреплён ли плеер вручную) — для выбора плеера
    sessions_changed = Signal(object, bool)

    def __init__(
        self,
        *,
        mock: Optional[bool] = None,
        ignored_apps: Iterable[str] = (),
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._mock = is_mock_mode() if mock is None else mock
        self._thread: Optional[_LoopThread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        # Сильные ссылки на WinRT-объекты, обработчики и токены подписок.
        self._manager: Any = None
        self._current_handler: Any = None
        self._current_token: Any = None
        self._session: Any = None
        self._mp_handler: Any = None
        self._mp_token: Any = None
        self._pi_handler: Any = None
        self._pi_token: Any = None

        self._mock_session: Optional[MockSession] = MockSession() if self._mock else None
        self._mock_task: Optional[asyncio.Task] = None

        # Сериализация refresh: счётчик поколений + отмена предыдущей задачи.
        self._refresh_seq = 0
        self._refresh_task: Optional[asyncio.Task] = None
        self._debounce_task: Optional[asyncio.Task] = None
        self._pending_cover = False
        # Сбои чтения подряд и отложенная повторная попытка.
        self._read_failures = 0
        self._read_retry_task: Optional[asyncio.Task] = None

        # Фоновые повторные попытки чтения обложки после смены трека.
        self._cover_retry_task: Optional[asyncio.Task] = None
        # Периодический опрос позиции трека.
        self._timeline_task: Optional[asyncio.Task] = None
        # Начало шкалы трека (StartTime): перемотка — в абсолютных значениях.
        self._timeline_start = 0.0
        # Несколько плееров: закреплённый пользователем и ключ текущего.
        self._pinned_key: Optional[str] = None
        self._session_key: Optional[str] = None
        # Приложения, плееры которых не показываем.
        self._ignored_apps = tuple(ignored_apps)
        self._sessions_handler: Any = None
        self._sessions_token: Any = None
        self._publish_task: Optional[asyncio.Task] = None

        self._last_key: Optional[tuple[str, str]] = None
        self._last_cover: Optional[bytes] = None
        self._last_cover_sha1: Optional[str] = None
        self._last_playing: Optional[bool] = None
        self._last_modes: Optional[PlaybackModes] = None

    # -- свойства для отладки ------------------------------------------------

    @property
    def mock(self) -> bool:
        return self._mock

    # -- жизненный цикл ------------------------------------------------------

    def start(self) -> None:
        """Запускает поток с циклом и инициализирует бэкенд (SMTC или MOCK)."""
        if self._thread is not None:
            return
        logger.info("старт MediaController (mock=%s)", self._mock)
        thread = _LoopThread(self)
        self._thread = thread
        thread.start()
        if not thread.ready.wait(timeout=5.0):
            logger.error("asyncio-цикл не поднялся за 5 секунд")
            self._thread = None
            self._loop = None
            return
        self._submit(self._run_backend())

    def shutdown(self) -> None:
        """Корректная остановка: снять подписки, остановить цикл, ждать поток."""
        thread = self._thread
        if thread is None:
            return
        logger.info("остановка MediaController")
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                future = asyncio.run_coroutine_threadsafe(self._cleanup(), loop)
                future.result(timeout=5.0)
            except Exception:
                logger.exception("ошибка при очистке перед остановкой")
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                logger.debug("цикл уже остановлен к моменту loop.stop()")
        if not thread.wait(10_000):
            logger.warning("поток не остановился за 10 с — terminate")
            thread.terminate()
            thread.wait(2_000)
        self._thread = None
        self._loop = None
        self._manager = None
        self._session = None
        self._mock_task = None
        self._refresh_task = None
        self._debounce_task = None
        self._cover_retry_task = None
        self._read_retry_task = None
        self._pending_cover = False
        logger.info("MediaController остановлен")

    # -- команды из GUI ------------------------------------------------------

    def play_pause(self) -> None:
        logger.info("команда: play_pause")
        self._submit(self._command("play_pause"))

    def next(self) -> None:
        logger.info("команда: next")
        self._submit(self._command("next"))

    def previous(self) -> None:
        logger.info("команда: previous")
        self._submit(self._command("previous"))

    def cycle_repeat(self) -> None:
        """Повтор по кругу: выкл → весь список → один трек → выкл."""
        logger.info("команда: repeat")
        self._submit(self._command("repeat"))

    def toggle_shuffle(self) -> None:
        logger.info("команда: shuffle")
        self._submit(self._command("shuffle"))

    def seek(self, position: float) -> None:
        """Перемотка на позицию (секунды от начала трека)."""
        logger.info("команда: seek")
        self._submit(self._seek(float(position)))

    def select_session(self, key: Optional[str]) -> None:
        """Закрепить плеер по ключу; None — снова выбирать автоматически."""
        logger.info("команда: выбор плеера (%s)", "авто" if key is None else "вручную")
        self._submit(self._select_session(key))

    def cycle_session(self, step: int) -> None:
        """Следующий/предыдущий плеер (колесо мыши по обложке)."""
        self._submit(self._cycle_session(int(step)))

    def set_ignored_apps(self, names: Iterable[str]) -> None:
        """Сменился список приложений, плееры которых не показываем."""
        logger.info("команда: список «не показывать» изменён")
        self._submit(self._set_ignored_apps(tuple(names)))

    # -- внутреннее: поток/цикл ---------------------------------------------

    def _submit(self, coro: Any) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            logger.warning("цикл не готов — корутина не выполнена")
            try:
                coro.close()
            except AttributeError:
                pass
            return
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            logger.warning("не удалось поставить корутину в цикл", exc_info=True)
            try:
                coro.close()
            except AttributeError:
                pass

    def _call_in_loop(self, fn: Callable[[], None]) -> None:
        """Пробросить колбэк из чужого потока в свой цикл."""
        loop = self._loop
        if loop is None or loop.is_closed():
            logger.debug("цикл закрыт — колбэк пропущен")
            return
        try:
            loop.call_soon_threadsafe(fn)
        except RuntimeError:
            logger.warning("call_soon_threadsafe не прошёл", exc_info=True)

    # -- бэкенд --------------------------------------------------------------

    async def _run_backend(self) -> None:
        if self._mock:
            self._mock_task = asyncio.ensure_future(self._mock_loop())
        else:
            self._timeline_task = asyncio.ensure_future(self._timeline_loop())
            await self._init_smtc()

    def _emit_timeline(self) -> None:
        """Читает позицию/длительность у текущей сессии и отдаёт в UI."""
        session = self._session
        if session is None:
            return
        try:
            props = session.get_timeline_properties()
            playing = bool(self._last_playing)
            self._timeline_start = to_seconds(getattr(props, "start_time", None))
        except Exception:
            logger.debug("get_timeline_properties не удался", exc_info=True)
            return
        position, duration = parse_timeline(props, playing)
        self.timeline_changed.emit(position, duration)

    async def _timeline_loop(self) -> None:
        while True:
            await asyncio.sleep(TIMELINE_POLL)
            if self._session is not None and self._last_playing:
                self._emit_timeline()

    async def _init_smtc(self) -> None:
        try:
            from winrt.windows.media.control import (  # noqa: PLC0415
                GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            )
        except Exception:
            logger.exception("импорт winrt не удался — SMTC недоступен")
            self.no_media.emit()
            return
        try:
            logger.info("запрос SMTC-менеджера (request_async)")
            manager = await SessionManager.request_async()
        except Exception:
            logger.exception("не удалось получить SMTC-менеджер")
            self.no_media.emit()
            return
        logger.info("SMTC-менеджер получен: %s", type(manager).__name__)
        # Подписка на менеджер — строго однократная: если вдруг вызван повторно,
        # сначала снимаем предыдущую по сохранённому токену (до присваивания).
        self._detach_manager()
        self._manager = manager
        try:
            self._current_handler = self._on_current_session_changed
            self._current_token = manager.add_current_session_changed(
                self._current_handler
            )
            logger.info("подписка на current_session_changed выполнена")
        except Exception:
            logger.exception("подписка на current_session_changed не удалась")
            self.no_media.emit()
            return
        try:
            # Плеер открылся/закрылся — обновить список для выбора плеера.
            self._sessions_handler = self._on_sessions_changed
            self._sessions_token = manager.add_sessions_changed(self._sessions_handler)
        except Exception:
            logger.warning("подписка на sessions_changed не удалась", exc_info=True)

        # Сессия могла существовать ДО запуска — читаем её сразу, не дожидаясь событий.
        self._apply_sessions(manager)

    async def _seek(self, position: float) -> None:
        if self._mock:
            if self._mock_session is not None:
                self._mock_session.seek(position)
                self._emit_mock()
            return
        session = self._session
        modes = self._last_modes or PlaybackModes()
        if session is None or not modes.seek_supported:
            logger.info("перемотка недоступна — команда пропущена")
            return
        try:
            ok = await seek_session(session, self._timeline_start + position)
            logger.info("перемотка: %s", "принято" if ok else "отклонено плеером")
        except Exception:
            logger.exception("перемотка не выполнена")
            return
        # Плеер применяет перемотку не мгновенно — перечитаем позицию чуть позже.
        await asyncio.sleep(0.3)
        if session is self._session:
            self._emit_timeline()

    # -- колбэки WinRT (чужие потоки!) ---------------------------------------

    def _on_current_session_changed(self, sender: Any, args: Any) -> None:
        logger.debug("событие: current_session_changed")
        self._call_in_loop(lambda: self._apply_sessions(sender))

    def _on_sessions_changed(self, sender: Any, args: Any) -> None:
        # Плеер появился или закрылся: выбор мог измениться, список — точно.
        logger.debug("событие: sessions_changed")
        self._call_in_loop(lambda: self._apply_sessions(sender))

    def _on_media_properties_changed(self, sender: Any, args: Any) -> None:
        # Свойства изменились: трек мог смениться, обложка может быть ещё не готова.
        logger.debug("событие: media_properties_changed")
        self._call_in_loop(lambda: self._schedule_refresh(with_cover=True))

    def _on_playback_info_changed(self, sender: Any, args: Any) -> None:
        # Сменилось состояние play/pause — обложку перечитывать не нужно.
        logger.debug("событие: playback_info_changed")
        self._call_in_loop(lambda: self._schedule_refresh(with_cover=False))

    # -- работа с сессией (в своём цикле) ------------------------------------

    def _set_session(self, session: Any) -> None:
        if session is self._session:
            logger.debug("сессия не изменилась — пропуск")
            return
        self._detach_session()
        self._cancel_cover_retry()  # попытки обложки старой сессии не нужны
        self._cancel_read_retry()
        self._session = session
        if session is None:
            logger.info("сессии нет — no_media")
            self._reset_track_state()
            self.no_media.emit()
            return
        logger.info(
            "подписка на сессию: auid=%s, status=%s",
            session_aumid(session),
            session_playback_status(session),
        )
        try:
            self._mp_handler = self._on_media_properties_changed
            self._pi_handler = self._on_playback_info_changed
            self._mp_token = session.add_media_properties_changed(self._mp_handler)
            self._pi_token = session.add_playback_info_changed(self._pi_handler)
        except Exception:
            logger.exception("подписка на события сессии не удалась")
            self._session = None
            self._reset_track_state()
            self.no_media.emit()
            return
        self._schedule_refresh(with_cover=True)

    def _detach_session(self) -> None:
        session, self._session = self._session, None
        if session is None:
            return
        logger.info("отписка от сессии: auid=%s", session_aumid(session))
        if self._mp_token is not None:
            try:
                session.remove_media_properties_changed(self._mp_token)
            except Exception:
                logger.warning("remove_media_properties_changed", exc_info=True)
            self._mp_token = None
            self._mp_handler = None
        if self._pi_token is not None:
            try:
                session.remove_playback_info_changed(self._pi_token)
            except Exception:
                logger.warning("remove_playback_info_changed", exc_info=True)
            self._pi_token = None
            self._pi_handler = None

    def _reset_track_state(self) -> None:
        self._last_key = None
        self._last_cover = None
        self._last_cover_sha1 = None
        self._last_playing = None
        self._last_modes = None

    def _emit_modes(self, modes: PlaybackModes) -> None:
        if modes != self._last_modes:
            self._last_modes = modes
            logger.info(
                "modes_changed: repeat=%s shuffle=%s (поддержка: %s/%s)",
                modes.repeat,
                modes.shuffle,
                modes.repeat_supported,
                modes.shuffle_supported,
            )
            self.modes_changed.emit(modes)

    def _schedule_refresh(self, *, with_cover: bool) -> None:
        """Планирует refresh с дебаунсом: пачка событий в пределах
        REFRESH_DEBOUNCE превращается в ОДИН refresh по свежайшим свойствам."""
        self._pending_cover = self._pending_cover or with_cover
        if self._debounce_task is not None and not self._debounce_task.done():
            logger.debug("refresh уже запланирован — событие слито в него")
            return
        self._debounce_task = asyncio.ensure_future(self._debounced_refresh())

    async def _debounced_refresh(self) -> None:
        await asyncio.sleep(REFRESH_DEBOUNCE)
        with_cover = self._pending_cover
        self._pending_cover = False

        # Счётчик поколений: устаревший refresh не сможет ничего эмитнуть.
        self._refresh_seq += 1
        seq = self._refresh_seq

        # Предыдущую незавершённую задачу отменяем — гонки обновлений нет.
        previous = self._refresh_task
        if previous is not None and not previous.done():
            previous.cancel()
            logger.info("refresh: предыдущая незавершённая задача отменена")

        task = asyncio.ensure_future(self._refresh(with_cover=with_cover, seq=seq))
        self._refresh_task = task
        task.add_done_callback(self._task_done_logged)

    def _task_done_logged(self, task: asyncio.Task) -> None:
        """Исключение задачи иначе «зависает» и никогда никуда не доходит."""
        if task.cancelled():
            logger.debug("задача отменена: %r", task.get_name())
            return
        exc = task.exception()
        if exc is not None:
            logger.error("задача упала: %r", exc, exc_info=exc)

    def _refresh_is_current(self, seq: Optional[int], session: Any) -> bool:
        """Проверка перед КАЖДЫМ эмитом: результат принадлежит последнему
        refresh и текущей сессии, иначе он устарел и отбрасывается."""
        if session is not self._session:
            logger.debug("refresh: сессия сменилась — результат отброшен")
            return False
        if seq is not None and seq != self._refresh_seq:
            logger.info(
                "refresh: устаревший результат отброшен (seq=%s, актуален %s)",
                seq,
                self._refresh_seq,
            )
            return False
        return True

    async def _refresh(
        self,
        *,
        with_cover: bool,
        seq: Optional[int] = None,
    ) -> None:
        session = self._session
        if session is None:
            logger.info("refresh: сессии нет — no_media")
            self.no_media.emit()
            return
        try:
            props = await get_media_properties(session)
        except Exception:
            # Пока читали, могли переключиться на другой плеер: ошибка прежнего
            # не должна отключать новый.
            if not self._refresh_is_current(seq, session):
                return
            # Сессия закрылась во время чтения (или API неожиданного вида).
            logger.warning("свойства не прочитаны — проверяем сессию", exc_info=True)
            self._handle_session_gone()
            return
        # Пока читали свойства, мог запуститься более свежий refresh.
        if not self._refresh_is_current(seq, session):
            return
        if props is None:
            logger.info("props is None — no_media")
            self._reset_track_state()
            self.no_media.emit()
            return

        key = parse_media_properties(props)
        new_track = key != self._last_key
        logger.debug(
            "refresh: title_len=%d artist_len=%d thumb=%s new_track=%s",
            len(key[0]),
            len(key[1]),
            has_thumbnail(props),
            new_track,
        )
        if new_track:
            await self._refresh_new_track(session, props, key, seq)
        elif with_cover:
            await self._refresh_same_track_cover(session, props, key, seq)
        else:
            logger.debug("без чтения обложки (with_cover=False)")

        # Пока читали обложку, результат тоже мог устареть.
        if self._refresh_is_current(seq, session):
            self._refresh_playback(session)

    async def _refresh_new_track(
        self, session: Any, props: Any, key: tuple[str, str], seq: Optional[int]
    ) -> None:
        self._cancel_cover_retry()
        prev_sha = self._last_cover_sha1
        # Обложку нового трека читаем ВСЕГДА, даже если refresh пришёл от
        # playback_info_changed (with_cover=False): иначе трек уходил в UI
        # без обложки, повторы не запускались, и заглушка оставалась
        # до следующего media_properties_changed (которого может не быть).
        cover = await self._read_thumbnail(props)
        if not self._refresh_is_current(seq, session):
            return
        # Обложка прошлого трека НЕ должна остаться: если её нет —
        # state сбрасывается, UI по track_changed(None) покажет заглушку.
        self._last_key = key
        self._set_cover_state(cover)
        sha = cover_sha1(cover)
        title, artist = key
        logger.info(
            "track_changed: title_len=%d artist_len=%d cover=%s sha1=%s",
            len(title),
            len(artist),
            f"{len(cover)}B" if cover else None,
            sha[:8] if sha else None,
        )
        self.track_changed.emit(title, artist, cover)
        # Название в меню «Плеер» тоже поменялось.
        self._schedule_publish_sessions()

        if cover is None:
            logger.info("обложка отсутствует — повторные попытки")
            self._start_cover_retry(session, key)
        elif prev_sha is not None and sha == prev_sha:
            logger.info("обложка совпала с прошлым треком — повторные попытки")
            self._start_cover_retry(session, key)

    async def _refresh_same_track_cover(
        self, session: Any, props: Any, key: tuple[str, str], seq: Optional[int]
    ) -> None:
        # Тот же трек: на КАЖДОМ media_properties_changed перечитываем
        # thumbnail и сравниваем хеш — Chrome сначала отдаёт запасную
        # картинку, настоящую обложку добавляет позже.
        cover = await self._read_thumbnail(props)
        if not self._refresh_is_current(seq, session):
            return
        if cover is None:
            if self._last_cover_sha1 is None:
                logger.info("обложки ещё нет — повторные попытки")
                self._start_cover_retry(session, key)
            else:
                logger.debug("thumbnail пока не прочитан")
            return
        sha = cover_sha1(cover)
        if sha == self._last_cover_sha1:
            logger.debug("обложка не изменилась (sha1=%s)", sha[:8])
            return
        logger.info("cover_changed: size=%d sha1=%s", len(cover), sha[:8])
        self._set_cover_state(cover)
        self.cover_changed.emit(cover)

    def _refresh_playback(self, session: Any) -> None:
        """Play/pause, режимы и позиция — после любого refresh."""
        try:
            playback_info = session.get_playback_info()
            playing = is_playing_status(getattr(playback_info, "playback_status", None))
        except Exception:
            logger.warning("get_playback_info", exc_info=True)
            self._handle_session_gone()
            return
        # Плеер прочитан целиком — прошлые сбои не в счёт.
        self._read_failures = 0
        self._cancel_read_retry()
        if playing != self._last_playing:
            self._last_playing = playing
            logger.info("playback_state_changed: %s", playing)
            self.playback_state_changed.emit(playing)
        # Повтор/перемешивание приходят тем же playback_info_changed.
        self._emit_modes(parse_playback_modes(playback_info))
        # Позиция: после любого refresh (смена трека, пауза, перемотка).
        self._emit_timeline()

    def _handle_session_gone(self) -> None:
        """Плеер не прочитался: закрылся, сменился или временно не ответил.

        Живой плеер перечитываем через READ_RETRY_DELAYS, не отписываясь:
        раньше один сбой Windows прятал виджет при играющей музыке, и помогал
        только перезапуск. Счёт сбоев общий, поэтому бесконечного цикла
        refresh → ошибка → refresh не бывает.
        """
        if self._read_retry_task is not None and not self._read_retry_task.done():
            return  # повтор уже назначен
        if self._read_failures >= len(READ_RETRY_DELAYS):
            # Подписка остаётся: оживёт плеер — придёт событие, и он вернётся.
            logger.info("плеер не отвечает после повторов — no_media")
            self._reset_track_state()
            self.no_media.emit()
            return
        delay = READ_RETRY_DELAYS[self._read_failures]
        self._read_failures += 1
        if self._session_alive():
            logger.info("плеер не ответил — повтор %d через %.1f с", self._read_failures, delay)
            self._read_retry_task = asyncio.ensure_future(self._retry_read(delay))
        elif self._manager is not None:
            logger.info("плеер закрылся — выбираем другой")
            self._apply_sessions(self._manager)
        else:
            self._set_session(None)

    async def _retry_read(self, delay: float) -> None:
        await asyncio.sleep(delay)
        self._schedule_refresh(with_cover=True)

    def _cancel_read_retry(self) -> None:
        task, self._read_retry_task = self._read_retry_task, None
        if task is not None and not task.done():
            task.cancel()

    # -- команды -------------------------------------------------------------

    async def _command(self, action: str) -> None:
        if self._mock:
            mock = self._mock_session
            if mock is None:
                return
            if action == "play_pause":
                mock.toggle()
            elif action == "next":
                mock.next()
            elif action == "previous":
                mock.previous()
            elif action == "repeat":
                mock.set_repeat(next_repeat_mode(mock.modes.repeat))
            elif action == "shuffle":
                mock.set_shuffle(not mock.modes.shuffle)
            logger.debug("mock-команда %s → index=%d playing=%s",
                         action, mock.index, mock.playing)
            self._emit_mock()
            return
        session = self._session
        if session is None:
            logger.warning("команда %s: сессии нет", action)
            return
        if action in ("repeat", "shuffle"):
            await self._mode_command(session, action)
            return
        try:
            await invoke_command(session, action)
            logger.info("команда %s выполнена (%s)", action, COMMAND_METHODS[action])
        except Exception:
            logger.exception("команда %s не выполнена", action)

    async def _mode_command(self, session: Any, action: str) -> None:
        """Повтор/перемешивание: новое значение считается от текущего."""
        modes = self._last_modes or PlaybackModes()
        try:
            if action == "repeat":
                if not modes.repeat_supported:
                    logger.info("плеер не поддерживает повтор — команда пропущена")
                    return
                target = next_repeat_mode(modes.repeat)
                ok = await set_repeat_mode(session, target)
                logger.info("повтор → %s: %s", target, "принято" if ok else "отклонено плеером")
            else:
                if not modes.shuffle_supported:
                    logger.info("плеер не поддерживает перемешивание — команда пропущена")
                    return
                target = not bool(modes.shuffle)
                ok = await set_shuffle(session, target)
                logger.info(
                    "перемешивание → %s: %s", target, "принято" if ok else "отклонено плеером"
                )
        except Exception:
            logger.exception("команда %s не выполнена", action)
            return
        # Не все плееры шлют playback_info_changed после смены режима —
        # перечитываем состояние сами, чтобы кнопка показала правду.
        self._schedule_refresh(with_cover=False)

    # -- MOCK ----------------------------------------------------------------

    async def _mock_loop(self) -> None:
        self._emit_mock()
        while True:
            await asyncio.sleep(MOCK_INTERVAL)
            mock = self._mock_session
            if mock is None:
                return
            if mock.playing:
                mock.auto_advance()
            self._emit_mock()

    def _emit_mock(self) -> None:
        mock = self._mock_session
        if mock is None:
            self.no_media.emit()
            return
        info = mock.track
        if info.key != self._last_key:
            self._last_key = info.key
            self._last_cover = info.cover_bytes
            logger.info(
                "track_changed (mock): title_len=%d artist_len=%d cover=%dB",
                len(info.title),
                len(info.artist),
                len(info.cover_bytes or b""),
            )
            self.track_changed.emit(info.title, info.artist, info.cover_bytes)
        if mock.playing != self._last_playing:
            self._last_playing = mock.playing
            self.playback_state_changed.emit(mock.playing)
        self._emit_modes(mock.modes)
        self.timeline_changed.emit(mock.position, mock.duration)

    # -- очистка -------------------------------------------------------------

    async def _cleanup(self) -> None:
        if self._mock_task is not None:
            self._mock_task.cancel()
            try:
                await self._mock_task
            except (asyncio.CancelledError, Exception):
                logger.debug("mock-задача остановлена", exc_info=True)
            self._mock_task = None
        tasks = [
            t
            for t in (
                self._refresh_task,
                self._debounce_task,
                self._cover_retry_task,
                self._read_retry_task,
                self._timeline_task,
                self._publish_task,
            )
            if t is not None
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._refresh_task = None
        self._debounce_task = None
        self._cover_retry_task = None
        self._read_retry_task = None
        self._timeline_task = None
        self._publish_task = None
        self._pending_cover = False
        if not self._mock:
            self._detach_session()
            self._detach_manager()
            logger.info("подписки сняты")

    def _detach_manager(self) -> None:
        """Однократная отписка от событий менеджера по сохранённому токену."""
        manager, self._manager = self._manager, None
        token, self._current_token = self._current_token, None
        sessions_token, self._sessions_token = self._sessions_token, None
        self._current_handler = None
        self._sessions_handler = None
        if manager is None:
            return
        if token is not None:
            try:
                manager.remove_current_session_changed(token)
            except Exception:
                logger.warning("remove_current_session_changed", exc_info=True)
        if sessions_token is not None:
            try:
                manager.remove_sessions_changed(sessions_token)
            except Exception:
                logger.warning("remove_sessions_changed", exc_info=True)
        logger.debug("подписка на менеджер снята")
