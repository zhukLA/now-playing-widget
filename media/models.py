"""Данные о треке и режимах и разбор свойств SMTC (без Qt и без winrt)."""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger("npw.media")

#: GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING
PLAYBACK_STATUS_PLAYING = 4
#: Режимы повтора в порядке переключения кнопкой (как в Apple Music):
#: выкл → весь список → один трек → выкл.
REPEAT_OFF = "off"
REPEAT_ALL = "all"
REPEAT_ONE = "one"
REPEAT_CYCLE = (REPEAT_OFF, REPEAT_ALL, REPEAT_ONE)
#: Windows.Media.MediaPlaybackAutoRepeatMode: NONE = 0, TRACK = 1, LIST = 2.
_REPEAT_TO_WINRT = {REPEAT_OFF: 0, REPEAT_ONE: 1, REPEAT_ALL: 2}
_REPEAT_FROM_WINRT = {v: k for k, v in _REPEAT_TO_WINRT.items()}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


@dataclass(frozen=True)
class TrackInfo:
    """Разобранные данные трека. Не зависит от Qt — удобно для pytest."""

    title: str = ""
    artist: str = ""
    cover_bytes: Optional[bytes] = None

    @property
    def key(self) -> tuple[str, str]:
        """Ключ дедупликации: ``(title, artist)``."""
        return (self.title, self.artist)

    @classmethod
    def from_mapping(cls, data: Any) -> "TrackInfo":
        """Строит TrackInfo из словаря (используется MOCK и в тестах).

        Обложка — bytes/bytearray/memoryview или base64-строка; некорректные
        значения отбрасываются в None.
        """
        if not isinstance(data, dict):
            return cls()
        title = _text(data.get("title"))
        artist = _text(data.get("artist"))
        cover: Any = data.get("cover_bytes", data.get("cover"))
        cover_bytes: Optional[bytes] = None
        if isinstance(cover, (bytes, bytearray, memoryview)):
            cover_bytes = bytes(cover) or None
        elif isinstance(cover, str) and cover:
            try:
                cover_bytes = base64.b64decode(cover, validate=True) or None
            except (binascii.Error, ValueError):
                cover_bytes = None
        return cls(title=title, artist=artist, cover_bytes=cover_bytes)


def parse_media_properties(props: Any) -> tuple[str, str]:
    """(title, artist) из WinRT MediaProperties — по duck typing, без импорта winrt."""
    if props is None:
        return "", ""
    title = _text(getattr(props, "title", None))
    artist = _text(getattr(props, "artist", None))
    return title, artist


def has_thumbnail(props: Any) -> bool:
    """Есть ли у properties непустой thumbnail (по duck typing)."""
    if props is None:
        return False
    try:
        return getattr(props, "thumbnail", None) is not None
    except Exception:
        logger.warning("чтение свойства thumbnail", exc_info=True)
        return False


def is_playing_status(status: Any) -> bool:
    """True, если playback_status == PLAYING (значение 4 в WinRT-перечислении)."""
    if status is None:
        return False
    try:
        return int(status) == PLAYBACK_STATUS_PLAYING
    except (TypeError, ValueError):
        return str(getattr(status, "name", "")) == "PLAYING"


def session_playback_status(session: Any) -> Any:
    """playback_status сессии или None, если прочитать не удалось."""
    if session is None:
        return None
    try:
        playback_info = session.get_playback_info()
    except Exception:
        logger.warning("get_playback_info не удался", exc_info=True)
        return None
    return getattr(playback_info, "playback_status", None)


@dataclass(frozen=True)
class PlaybackModes:
    """Повтор и перемешивание текущей сессии.

    ``repeat``/``shuffle`` — None, если плеер их не сообщает;
    ``*_supported`` — можно ли переключать режим (решает сам плеер).
    """

    repeat: Optional[str] = None
    shuffle: Optional[bool] = None
    repeat_supported: bool = False
    shuffle_supported: bool = False
    #: Можно ли перематывать (кликом по кольцу прогресса).
    seek_supported: bool = False


def _unbox(value: Any) -> Any:
    """IReference<T> может прийти как значение или как обёртка с ``.value``."""
    if value is None:
        return None
    if isinstance(value, (bool, int)):
        return value
    inner = getattr(value, "value", value)
    return inner


def repeat_mode_from_winrt(value: Any) -> Optional[str]:
    """MediaPlaybackAutoRepeatMode (enum/int/None) → "off" | "one" | "all" | None."""
    value = _unbox(value)
    if value is None:
        return None
    try:
        return _REPEAT_FROM_WINRT.get(int(value))
    except (TypeError, ValueError):
        name = str(getattr(value, "name", "")).upper()
        return {"NONE": REPEAT_OFF, "TRACK": REPEAT_ONE, "LIST": REPEAT_ALL}.get(name)


def repeat_mode_to_winrt(mode: str) -> Any:
    """"off" | "one" | "all" → значение MediaPlaybackAutoRepeatMode.

    Перечисление берётся из winrt-Windows.Media (ленивый импорт); без пакета
    — целое число (IntEnum совместим с int).
    """
    index = _REPEAT_TO_WINRT[mode]
    try:
        from winrt.windows.media import MediaPlaybackAutoRepeatMode  # noqa: PLC0415

        return MediaPlaybackAutoRepeatMode(index)
    except Exception:  # noqa: BLE001 — нет пакета/другая версия: передаём int
        return index


def next_repeat_mode(current: Optional[str]) -> str:
    """Следующий режим по кругу выкл → все → один → выкл."""
    if current not in REPEAT_CYCLE:
        return REPEAT_ALL
    return REPEAT_CYCLE[(REPEAT_CYCLE.index(current) + 1) % len(REPEAT_CYCLE)]


def parse_playback_modes(playback_info: Any) -> PlaybackModes:
    """PlaybackModes из GlobalSystemMediaTransportControlsSessionPlaybackInfo."""
    if playback_info is None:
        return PlaybackModes()
    try:
        repeat = repeat_mode_from_winrt(getattr(playback_info, "auto_repeat_mode", None))
        shuffle_raw = _unbox(getattr(playback_info, "is_shuffle_active", None))
        shuffle = None if shuffle_raw is None else bool(shuffle_raw)
        controls = getattr(playback_info, "controls", None)
    except Exception:
        logger.warning("режимы повтора/перемешивания не прочитаны", exc_info=True)
        return PlaybackModes()
    if controls is not None:
        repeat_supported = bool(getattr(controls, "is_repeat_enabled", False))
        shuffle_supported = bool(getattr(controls, "is_shuffle_enabled", False))
        seek_supported = bool(getattr(controls, "is_playback_position_enabled", False))
    else:
        repeat_supported = repeat is not None
        shuffle_supported = shuffle is not None
        seek_supported = False
    return PlaybackModes(
        repeat=repeat,
        shuffle=shuffle,
        repeat_supported=repeat_supported,
        shuffle_supported=shuffle_supported,
        seek_supported=seek_supported,
    )


def to_seconds(value: Any) -> float:
    """timedelta / WinRT TimeSpan → секунды (0.0, если прочитать нельзя)."""
    if value is None:
        return 0.0
    try:
        return float(value.total_seconds())
    except AttributeError:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0


def parse_timeline(
    props: Any, playing: bool, now: Optional[datetime] = None
) -> tuple[float, float]:
    """(позиция, длительность) в секундах из TimelineProperties.

    Позиция в SMTC — на момент ``last_updated_time``; пока трек играет,
    добавляем прошедшее с тех пор время. Длительность 0.0 — неизвестна
    (стримы, плеер не сообщает).
    """
    if props is None:
        return 0.0, 0.0
    try:
        start = to_seconds(getattr(props, "start_time", None))
        end = to_seconds(getattr(props, "end_time", None))
        position = to_seconds(getattr(props, "position", None)) - start
        duration = end - start
        updated = getattr(props, "last_updated_time", None)
    except Exception:
        logger.warning("тайминг трека не прочитан", exc_info=True)
        return 0.0, 0.0
    if duration <= 0.5:
        return 0.0, 0.0
    if playing and isinstance(updated, datetime) and updated.year > 2000:
        current = now or datetime.now(timezone.utc)
        if updated.tzinfo is None:
            current = current.replace(tzinfo=None)
        elapsed = (current - updated).total_seconds()
        if 0.0 <= elapsed < 6 * 3600:
            position += elapsed
    return max(0.0, min(duration, position)), duration
