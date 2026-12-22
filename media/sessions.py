"""Несколько плееров: какую сессию показывать и как её назвать."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from media.models import is_playing_status, session_playback_status

logger = logging.getLogger("npw.media")


def session_aumid(session: Any) -> Optional[str]:
    """source_app_user_model_id сессии для логов (без названий треков)."""
    if session is None:
        return None
    try:
        return session.source_app_user_model_id
    except Exception:
        logger.debug("source_app_user_model_id недоступен", exc_info=True)
        return None


def same_session(a: Any, b: Any) -> bool:
    """Одна и та же SMTC-сессия: тот же объект или тот же непустой AUMID."""
    if a is b:
        return True
    if a is None or b is None:
        return False
    aumid = session_aumid(a)
    return bool(aumid) and aumid == session_aumid(b)


#: Понятные названия для известных AUMID (без учёта регистра, по подстроке).
_APP_NAMES = (
    ("spotify", "Spotify"),
    ("chrome", "Chrome"),
    ("msedge", "Edge"),
    ("firefox", "Firefox"),
    ("opera", "Opera"),
    ("yandex", "Яндекс Браузер"),
    ("zunemusic", "Медиаплеер"),
    ("zunevideo", "Кино и ТВ"),
    ("vlc", "VLC"),
    ("aimp", "AIMP"),
    ("foobar", "foobar2000"),
    ("telegram", "Telegram"),
    ("music.ui", "Apple Music"),
    ("applemusic", "Apple Music"),
    ("yandexmusic", "Яндекс Музыка"),
)


def app_label(aumid: Optional[str]) -> str:
    """AUMID сессии → короткое название приложения для меню."""
    if not aumid:
        return "Плеер"
    low = aumid.lower()
    # Порядок важен: «yandexmusic» раньше «yandex» (браузер).
    for needle, label in sorted(_APP_NAMES, key=lambda item: -len(item[0])):
        if needle in low:
            return label
    name = aumid.split("!")[-1]
    name = name.rsplit("\\", 1)[-1]
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return name[:24] or "Плеер"


def is_ignored(aumid: Optional[str], names: Iterable[str]) -> bool:
    """Приложение из списка «не показывать»: по части AUMID или названию из меню."""
    if not aumid:
        return False
    low, label = aumid.casefold(), app_label(aumid).casefold()
    return any(name.casefold() in low or name.casefold() == label for name in names if name)


@dataclass(frozen=True)
class SessionInfo:
    """Плеер для меню выбора: ключ, подпись, текущий ли он сейчас."""

    key: str
    label: str
    title: str = ""
    playing: bool = False
    current: bool = False


def session_keys(sessions: Iterable[Any]) -> list[tuple[str, Any]]:
    """Ключи сессий: AUMID + номер среди сессий того же приложения.

    WinRT на каждый вызов отдаёт новые Python-обёртки, сравнить сессии
    напрямую нельзя — различаем по приложению и порядку в списке
    (например, две вкладки Chrome: «Chrome#0» и «Chrome#1»).
    """
    seen: dict[str, int] = {}
    keyed: list[tuple[str, Any]] = []
    for session in sessions or ():
        if session is None:
            continue
        aumid = session_aumid(session) or "?"
        index = seen.get(aumid, 0)
        seen[aumid] = index + 1
        keyed.append((f"{aumid}#{index}", session))
    return keyed


def resolve_in_list(session: Any, keyed: list[tuple[str, Any]]) -> Any:
    """Тот же плеер, но объект из списка (чтобы у него был ключ).

    Если сессий этого приложения несколько — берём ту, у которой то же
    состояние воспроизведения; иначе первую.
    """
    if session is None:
        return None
    aumid = session_aumid(session)
    same_app = [s for k, s in keyed if session_aumid(s) == aumid]
    if not same_app:
        return session
    if len(same_app) == 1:
        return same_app[0]
    status = session_playback_status(session)
    for candidate in same_app:
        if session_playback_status(candidate) == status:
            return candidate
    return same_app[0]


def pick_session(
    keyed: list[tuple[str, Any]], current: Any, pinned_key: Optional[str]
) -> tuple[Any, Optional[str]]:
    """Какую сессию показывать: (сессия, ключ закреплённого плеера или None).

    Закреплённый пользователем плеер показывается, пока он существует;
    пропал — закрепление снимается и выбор снова автоматический.
    """
    if pinned_key is not None:
        for key, session in keyed:
            if key == pinned_key:
                return session, pinned_key
        pinned_key = None
    sessions = [s for _, s in keyed]
    chosen = choose_session(resolve_in_list(current, keyed), sessions)
    return chosen, None


def key_of(session: Any, keyed: list[tuple[str, Any]]) -> Optional[str]:
    for key, candidate in keyed:
        if candidate is session:
            return key
    return None


def choose_session(current: Any, sessions: Iterable[Any]) -> Any:
    """Выбор сессии для отображения.

    Правило: если текущая сессия PLAYING — оставляем её; иначе первая PLAYING
    из списка; иначе текущая (или None).
    """
    if current is not None and is_playing_status(session_playback_status(current)):
        return current
    for session in sessions or ():
        if session is None:
            continue
        if session is current:
            continue
        if is_playing_status(session_playback_status(session)):
            logger.info("текущая сессия не PLAYING — выбрана другая PLAYING-сессия")
            return session
    return current
