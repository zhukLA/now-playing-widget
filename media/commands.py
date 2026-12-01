"""Вызовы методов SMTC-сессии: свойства, управление, режимы, перемотка."""

from __future__ import annotations

import inspect
import logging
from typing import Any, Optional

from media.models import repeat_mode_to_winrt

logger = logging.getLogger("npw.media")

#: Имена методов winrt 3.x для команд управления.
COMMAND_METHODS = {
    "play_pause": "try_toggle_play_pause_async",
    "next": "try_skip_next_async",
    "previous": "try_skip_previous_async",
}
#: Методы получения свойств: сначала современный async-вариант winrt 3.x.
PROPS_METHODS = ("try_get_media_properties_async", "try_get_media_properties")
REPEAT_METHOD = "try_change_auto_repeat_mode_async"
SHUFFLE_METHOD = "try_change_shuffle_active_async"
#: Методы перемотки (позиция в «тиках» TimeSpan по 100 нс).
SEEK_METHOD = "try_change_playback_position_async"
TICKS_PER_SECOND = 10_000_000


async def _await_if_needed(result: Any) -> Any:
    """Await для любых awaitable, включая winrt ``_IAsyncOperation``.

    ВАЖНО: ``asyncio.iscoroutine()`` НЕ распознаёт winrt-операции (они имеют
    только ``__await__``) — из-за этого наружу утекал сам объект операции,
    у которого нет ``title``/``thumbnail`` (пустой трек при живой сессии).
    """
    if inspect.isawaitable(result):
        return await result
    return result


async def get_media_properties(session: Any) -> Any:
    """properties сессии: поддерживает winrt 3.x (async) и старый sync-API."""
    last_error: Optional[Exception] = None
    for name in PROPS_METHODS:
        method = getattr(session, name, None)
        if method is None:
            continue
        try:
            return await _await_if_needed(method())
        except Exception as exc:
            last_error = exc
            logger.warning("%s завершился ошибкой", name, exc_info=True)
    if last_error is not None:
        raise last_error
    raise AttributeError(
        "у сессии нет ни одного метода свойств из " + ", ".join(PROPS_METHODS)
    )


async def invoke_command(session: Any, action: str) -> None:
    """Выполняет команду управления по правильному имени метода winrt 3.x."""
    name = COMMAND_METHODS.get(action)
    if name is None:
        raise ValueError(f"неизвестная команда: {action}")
    method = getattr(session, name, None)
    if method is None:
        raise AttributeError(f"у сессии нет метода {name}")
    await _await_if_needed(method())


async def set_repeat_mode(session: Any, mode: str) -> bool:
    """Просит плеер сменить режим повтора. True — плеер согласился."""
    method = getattr(session, REPEAT_METHOD, None)
    if method is None:
        raise AttributeError(f"у сессии нет метода {REPEAT_METHOD}")
    return bool(await _await_if_needed(method(repeat_mode_to_winrt(mode))))


async def set_shuffle(session: Any, active: bool) -> bool:
    """Просит плеер включить/выключить перемешивание. True — плеер согласился."""
    method = getattr(session, SHUFFLE_METHOD, None)
    if method is None:
        raise AttributeError(f"у сессии нет метода {SHUFFLE_METHOD}")
    return bool(await _await_if_needed(method(bool(active))))


async def seek_session(session: Any, position_s: float) -> bool:
    """Просит плеер перемотать на абсолютную позицию (сек). True — согласился."""
    method = getattr(session, SEEK_METHOD, None)
    if method is None:
        raise AttributeError(f"у сессии нет метода {SEEK_METHOD}")
    ticks = max(0, int(round(position_s * TICKS_PER_SECOND)))
    return bool(await _await_if_needed(method(ticks)))
