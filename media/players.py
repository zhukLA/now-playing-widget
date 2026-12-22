"""Выбор плеера, когда источников звука несколько."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from media.commands import get_media_properties
from media.models import is_playing_status, parse_media_properties, session_playback_status
from media.sessions import (
    SessionInfo,
    app_label,
    is_ignored,
    key_of,
    pick_session,
    same_session,
    session_aumid,
    session_keys,
)

logger = logging.getLogger("npw.media")


class PlayersMixin:
    """Какую сессию показывать и список плееров (часть MediaController)."""

    def _keyed_sessions(self, manager: Any) -> list[tuple[str, Any]]:
        """Плееры с ключами — без приложений из списка «не показывать»."""
        return session_keys(
            s
            for s in manager.get_sessions()
            if not is_ignored(session_aumid(s), self._ignored_apps)
        )

    def _current_session(self, manager: Any, keyed: list[tuple[str, Any]]) -> Any:
        """Главная для Windows сессия. Если это приложение из списка «не
        показывать» — прежний плеер (или первый из оставшихся)."""
        try:
            current = manager.get_current_session()
        except Exception:
            logger.exception("get_current_session не удался")
            return None
        if not is_ignored(session_aumid(current), self._ignored_apps):
            return current
        by_key = dict(keyed)
        first = keyed[0][1] if keyed else None
        return by_key.get(self._session_key, first)

    def _read_sessions(self, manager: Any) -> tuple[list[tuple[str, Any]], Any]:
        """(плееры с ключами, главный из них)."""
        try:
            keyed = self._keyed_sessions(manager)
        except Exception:
            logger.exception("get_sessions не удался")
            keyed = []
        return keyed, self._current_session(manager, keyed)

    def _session_alive(self) -> bool:
        """Показываемый плеер ещё есть у Windows (пусть и не ответил)."""
        if self._manager is None or self._session is None:
            return False
        keyed, current = self._read_sessions(self._manager)
        if any(key == self._session_key for key, _ in keyed):
            return True
        return same_session(current, self._session)

    async def _set_ignored_apps(self, names: tuple[str, ...]) -> None:
        self._ignored_apps = names
        self._apply_sessions(self._manager)

    def _apply_sessions(self, manager: Any) -> None:
        """Выбрать сессию для показа (с учётом закреплённого плеера)."""
        if manager is None:
            return
        keyed, current = self._read_sessions(manager)
        chosen, pinned = pick_session(keyed, current, self._pinned_key)
        if self._pinned_key is not None and pinned is None:
            logger.info("закреплённый плеер пропал — снова автоматический выбор")
        self._pinned_key = pinned
        key = key_of(chosen, keyed)
        if key != self._session_key:
            self._read_failures = 0  # у другого плеера свой счёт сбоев
        self._session_key = key
        logger.info(
            "сессий: %d, current=%s, показываем=%s%s",
            len(keyed),
            session_aumid(current),
            session_aumid(chosen),
            " (закреплён)" if pinned else "",
        )
        self._set_session(chosen)
        self._schedule_publish_sessions()

    def _schedule_publish_sessions(self) -> None:
        if self._publish_task is not None and not self._publish_task.done():
            self._publish_task.cancel()
        self._publish_task = asyncio.ensure_future(self._publish_sessions())

    async def _publish_sessions(self) -> None:
        """Список плееров для меню. Названия треков читаем, только если
        плееров больше одного (иначе выбирать не из чего)."""
        manager = self._manager
        if manager is None:
            return
        try:
            keyed = self._keyed_sessions(manager)
        except Exception:
            logger.debug("get_sessions для списка плееров", exc_info=True)
            return
        infos: list[SessionInfo] = []
        for key, session in keyed:
            title = ""
            if len(keyed) > 1:
                try:
                    props = await asyncio.wait_for(get_media_properties(session), 1.0)
                    title = parse_media_properties(props)[0]
                except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                    title = ""
            infos.append(
                SessionInfo(
                    key=key,
                    label=app_label(session_aumid(session)),
                    title=title,
                    playing=is_playing_status(session_playback_status(session)),
                    current=key == self._session_key,
                )
            )
        self.sessions_changed.emit(infos, self._pinned_key is not None)

    async def _select_session(self, key: Optional[str]) -> None:
        self._pinned_key = key
        self._apply_sessions(self._manager)

    async def _cycle_session(self, step: int) -> None:
        manager = self._manager
        if manager is None:
            return
        try:
            keyed = self._keyed_sessions(manager)
        except Exception:
            logger.debug("get_sessions для переключения плеера", exc_info=True)
            return
        if len(keyed) < 2:
            return
        keys = [k for k, _ in keyed]
        index = keys.index(self._session_key) if self._session_key in keys else 0
        self._pinned_key = keys[(index + step) % len(keys)]
        logger.info("переключение плеера колесом → %d из %d", keys.index(self._pinned_key) + 1, len(keys))
        self._apply_sessions(manager)
