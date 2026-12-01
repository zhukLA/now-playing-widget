"""MOCK-режим: имитация плеера без Windows API."""

from __future__ import annotations

import os
import random
import struct
import time
import zlib
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional

from media.models import REPEAT_CYCLE, REPEAT_OFF, REPEAT_ONE, PlaybackModes, TrackInfo

MOCK_ENV_VAR = "NOW_PLAYING_MOCK"
#: Период смены трека в MOCK-режиме, сек.
MOCK_INTERVAL = 6.0
_MOCK_OFF_VALUES = ("", "0", "false", "no", "off")


def is_mock_mode(env: Optional[Mapping[str, str]] = None) -> bool:
    """True, если включён MOCK-режим (NOW_PLAYING_MOCK=1)."""
    source = os.environ if env is None else env
    raw = str(source.get(MOCK_ENV_VAR, "")).strip().lower()
    return raw not in _MOCK_OFF_VALUES


def make_solid_png(size: int, rgb: tuple[int, int, int]) -> bytes:
    """Валидный PNG заданного размера одного цвета (без внешних библиотек)."""
    size = max(1, int(size))
    r, g, b = (max(0, min(255, int(c))) for c in rgb)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8 бит, RGB
    row = b"\x00" + bytes((r, g, b)) * size  # фильтр 0 + пиксели
    idat = zlib.compress(row * size, 9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


@dataclass(frozen=True)
class MockTrack:
    title: str
    artist: str
    color: tuple[int, int, int]
    cover_size: int = 96


MOCK_TRACKS: tuple[MockTrack, ...] = (
    MockTrack("Midnight Drive", "Neon Waves", (45, 90, 190)),
    MockTrack("Северный ветер", "Города Дождя", (180, 60, 60)),
    MockTrack("Solar Flare", "Analog Dreams", (220, 140, 30)),
    MockTrack("Тихая гавань", "Море Внутри", (30, 140, 110)),
)


class MockSession:
    """Имитация SMTC-сессии: ротация треков, play/pause, готовые обложки."""

    def __init__(
        self,
        tracks: Optional[Iterable[MockTrack]] = None,
        index: int = 0,
        playing: bool = True,
    ) -> None:
        self._tracks = tuple(tracks) if tracks else MOCK_TRACKS
        if not self._tracks:
            raise ValueError("MockSession: пустой список треков")
        self._index = int(index) % len(self._tracks)
        self._playing = bool(playing)
        self._covers: dict[int, bytes] = {}
        self._repeat = REPEAT_OFF
        self._shuffle = False
        self._rng = random.Random(0)  # детерминированно — удобно в тестах
        # Позиция трека: накопленное + время с последнего запуска.
        self._pos_base = 0.0
        self._pos_since: Optional[float] = time.monotonic() if self._playing else None

    @property
    def duration(self) -> float:
        """Длительность mock-трека = период смены, чтобы кольцо «замыкалось»."""
        return MOCK_INTERVAL

    @property
    def position(self) -> float:
        extra = 0.0 if self._pos_since is None else time.monotonic() - self._pos_since
        return min(self.duration, self._pos_base + extra)

    def _restart_position(self) -> None:
        self._pos_base = 0.0
        self._pos_since = time.monotonic() if self._playing else None

    @property
    def index(self) -> int:
        return self._index

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def modes(self) -> PlaybackModes:
        return PlaybackModes(
            repeat=self._repeat,
            shuffle=self._shuffle,
            repeat_supported=True,
            shuffle_supported=True,
            seek_supported=True,
        )

    def seek(self, position: float) -> None:
        self._pos_base = max(0.0, min(self.duration, float(position)))
        self._pos_since = time.monotonic() if self._playing else None

    def set_repeat(self, mode: str) -> None:
        if mode not in REPEAT_CYCLE:
            raise ValueError(f"неизвестный режим повтора: {mode}")
        self._repeat = mode

    def set_shuffle(self, active: bool) -> None:
        self._shuffle = bool(active)

    def auto_advance(self) -> None:
        """Трек «доиграл»: повтор одного — тот же; без повтора в конце списка — стоп."""
        if self._repeat == REPEAT_ONE:
            self._restart_position()
            return
        last = self._index == len(self._tracks) - 1
        if self._repeat == REPEAT_OFF and last and not self._shuffle:
            self._playing = False
            self._pos_base = self.duration
            self._pos_since = None
            return
        self.next()

    @property
    def track(self) -> TrackInfo:
        mock = self._tracks[self._index]
        return TrackInfo(
            title=mock.title,
            artist=mock.artist,
            cover_bytes=self._cover(self._index),
        )

    def _cover(self, index: int) -> bytes:
        cached = self._covers.get(index)
        if cached is None:
            mock = self._tracks[index]
            cached = make_solid_png(mock.cover_size, mock.color)
            self._covers[index] = cached
        return cached

    def toggle(self) -> bool:
        now = time.monotonic()
        if self._playing and self._pos_since is not None:
            self._pos_base = min(self.duration, self._pos_base + now - self._pos_since)
            self._pos_since = None
        elif not self._playing:
            self._pos_since = now
        self._playing = not self._playing
        return self._playing

    def next(self) -> None:
        self._restart_position()
        if self._shuffle and len(self._tracks) > 1:
            choices = [i for i in range(len(self._tracks)) if i != self._index]
            self._index = self._rng.choice(choices)
            return
        self._index = (self._index + 1) % len(self._tracks)

    def previous(self) -> None:
        self._restart_position()
        self._index = (self._index - 1) % len(self._tracks)
