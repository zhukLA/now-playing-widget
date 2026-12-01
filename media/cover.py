"""Обложка трека: чтение потока SMTC и повторы."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any, Optional

from app_log import debug_enabled
from media.commands import get_media_properties
from settings import default_config_dir

logger = logging.getLogger("npw.media")

#: Сколько попыток перечитать обложку после смены трека, если она пуста
#: или совпала с обложкой предыдущего трека (Chrome отдаёт запасную картинку).
COVER_RETRY_DELAYS = (0.3, 0.6, 1.0, 2.0, 3.0)  # сек, нарастающая пауза
#: Таймаут одного чтения обложки.
COVER_READ_TIMEOUT = 2.0  # сек


def cover_sha1(data: Optional[bytes]) -> Optional[str]:
    """Хеш байтов обложки (для сравнения «та же картинка или новая»)."""
    if not data:
        return None
    return hashlib.sha1(data).hexdigest()


class CoverMixin:
    """Чтение обложки и повторные попытки (часть MediaController)."""

    # -- чтение обложки ------------------------------------------------------

    async def _read_cover_if(self, props: Any, *, enabled: bool) -> Optional[bytes]:
        """Одно чтение thumbnail с таймаутом (или None, если чтение не нужно)."""
        if not enabled:
            return None
        try:
            thumbnail = getattr(props, "thumbnail", None)
        except Exception:
            logger.warning("чтение свойства thumbnail", exc_info=True)
            return None
        if thumbnail is None:
            logger.debug("thumbnail отсутствует")
            return None
        try:
            return await asyncio.wait_for(
                self._read_cover(thumbnail), timeout=COVER_READ_TIMEOUT
            )
        except asyncio.TimeoutError:
            logger.warning(
                "чтение обложки не уложилось в %.1f с", COVER_READ_TIMEOUT
            )
            return None
        except Exception:
            logger.warning("чтение обложки завершилось ошибкой", exc_info=True)
            return None

    def _start_cover_retry(self, session: Any, key: tuple[str, str]) -> None:
        """Фоновые повторы после смены трека: обложка None или хеш равен
        обложке прошлого трека (Chrome отдаёт запасную картинку)."""
        self._cancel_cover_retry()
        task = asyncio.ensure_future(self._cover_retry_loop(session, key))
        self._cover_retry_task = task
        task.add_done_callback(self._task_done_logged)

    def _cancel_cover_retry(self) -> None:
        """Отмена повторов при смене трека или сессии."""
        task, self._cover_retry_task = self._cover_retry_task, None
        if task is not None and not task.done():
            task.cancel()
            logger.debug("повторные попытки обложки отменены")

    async def _cover_retry_loop(self, session: Any, key: tuple[str, str]) -> None:
        total = len(COVER_RETRY_DELAYS)
        for attempt, delay in enumerate(COVER_RETRY_DELAYS, start=1):
            await asyncio.sleep(delay)
            if session is not self._session or key != self._last_key:
                logger.debug(
                    "повторы обложки: трек/сессия сменились — стоп (попытка %d)",
                    attempt,
                )
                return
            try:
                props = await get_media_properties(session)
            except Exception:
                logger.debug(
                    "повтор %d/%d: свойства не прочитаны", attempt, total,
                    exc_info=True,
                )
                continue
            cover = await self._read_cover_if(props, enabled=True)
            if session is not self._session or key != self._last_key:
                logger.debug("повторы обложки: состояние изменилось — стоп")
                return
            if not cover:
                logger.debug("повтор %d/%d: обложки нет", attempt, total)
                continue
            sha = cover_sha1(cover)
            if sha == self._last_cover_sha1:
                logger.debug(
                    "повтор %d/%d: хеш не изменился (sha1=%s)", attempt, total, sha[:8]
                )
                continue
            logger.info(
                "обложка обновлена повтором %d/%d: size=%d sha1=%s",
                attempt,
                total,
                len(cover),
                sha[:8],
            )
            self._set_cover_state(cover)
            self.cover_changed.emit(cover)
            return
        logger.info("обложка не обновилась после %d попыток", total)

    def _set_cover_state(self, cover: Optional[bytes]) -> None:
        """Запоминает последнюю отправленную обложку (байты + sha1)."""
        self._last_cover = cover
        self._last_cover_sha1 = cover_sha1(cover) if cover else None
        if cover:
            self._dump_debug_cover(cover)

    def _dump_debug_cover(self, cover: bytes) -> None:
        """Только в DEBUG-режиме: копия последней обложки для проверки."""
        if not debug_enabled():
            return
        path = default_config_dir() / "debug_cover.bin"
        try:
            path.write_bytes(cover)
            logger.debug("debug_cover.bin сохранён: %d байт → %s", len(cover), path)
        except OSError:
            logger.warning("не удалось сохранить %s", path, exc_info=True)

    async def _read_cover(self, thumbnail: Any) -> Optional[bytes]:
        """thumbnail → open_read_async → DataReader → bytes."""
        try:
            from winrt.windows.storage.streams import DataReader  # noqa: PLC0415
        except Exception:
            logger.exception("импорт DataReader не удался")
            return None
        stream = None
        reader = None
        try:
            stream = await thumbnail.open_read_async()
            size = int(getattr(stream, "size", 0) or 0)
            if size <= 0:
                logger.debug("поток обложки пуст (size=%d)", size)
                return None
            reader = DataReader(stream)
            await reader.load_async(size)
            buffer = bytearray(size)
            reader.read_bytes(buffer)
            return bytes(buffer) or None
        except Exception:
            # Сессия/поток могли закрыться во время чтения.
            logger.warning("чтение потока обложки прервано", exc_info=True)
            return None
        finally:
            for obj in (reader, stream):
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:
                        logger.debug("закрытие потока/ридера", exc_info=True)
