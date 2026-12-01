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
    key_of,
    pick_session,
    session_aumid,
    session_keys,
)

logger = logging.getLogger("npw.media")


class PlayersMixin:
    """Какую сессию показывать и список плееров (часть MediaController)."""

    def _apply_sessions(self, manager: Any) -> None:
        """Выбрать сессию для показа (с учётом закреплённого плеера)."""
        if manager is None:
            return
        try:
            sessions = list(manager.get_sessions())
        except Exception:
            logger.exception("get_sessions не удался")
            sessions = []
        try:
            current = manager.get_current_session()
        except Exception:
            logger.exception("get_current_session не удался")
            current = None
        keyed = session_keys(sessions)
        chosen, pinned = pick_session(keyed, current, self._pinned_key)
        if self._pinned_key is not None and pinned is None:
            logger.info("закреплённый плеер пропал — снова автоматический выбор")
        self._pinned_key = pinned
        self._session_key = key_of(chosen, keyed)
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
            keyed = session_keys(list(manager.get_sessions()))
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
            keyed = session_keys(list(manager.get_sessions()))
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
