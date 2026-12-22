"""Настройки приложения: JSON-файл в %APPDATA%\\NowPlayingWidget\\settings.json.

Модуль не зависит от Qt, поэтому тесты могут работать без QApplication.
Для тестов каталог хранения принимается через конструктор (tmp_path),
а обращения к реестру — через подменяемый модуль winreg.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

logger = logging.getLogger("npw.settings")

APP_DIR_NAME = "NowPlayingWidget"
SETTINGS_FILE_NAME = "settings.json"

# Имя значения в ветке Run. Должно совпадать с installer.iss.
AUTOSTART_RUN_VALUE_NAME = "NowPlayingWidget"
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def default_config_dir() -> Path:
    """Каталог настроек: %APPDATA%\\NowPlayingWidget (с фолбэком на домашнюю папку)."""
    base = os.environ.get("APPDATA")
    root = Path(base) if base else Path.home()
    return root / APP_DIR_NAME


#: Минимальный масштаб полного режима (дальше — мини-режим из трёх кнопок).
MIN_SCALE = 0.6


def clamp_scale(value: float) -> float:
    """Масштаб в допустимых пределах: MIN_SCALE…1.0."""
    return min(1.0, max(MIN_SCALE, float(value)))


#: Булевы поля настроек.
_BOOL_FIELDS = (
    "always_on_top",
    "hide_when_no_media",
    "autostart_enabled",
    "mini",
    "snap_to_edges",
    "idle_translucent",
    "ring_from_cover",
)
#: Числовые поля: (тип, минимум, максимум) — значения вне диапазона зажимаются.
_NUMBER_FIELDS: dict[str, tuple[type, float, float]] = {
    "scale": (float, MIN_SCALE, 1.0),
    "no_media_delay": (float, 0.0, 10.0),
    "pause_delay": (int, 1, 600),
    "idle_opacity": (int, 20, 100),
}


#: Что делать на долгой паузе: ничего / спрятать / убрать за край (язычок).
PAUSE_NONE = "none"
PAUSE_HIDE = "hide"
PAUSE_DOCK = "dock"
PAUSE_ACTIONS = (PAUSE_NONE, PAUSE_HIDE, PAUSE_DOCK)

#: Координаты окна дальше этого — мусор в файле, а не монитор.
MAX_COORDINATE = 100_000

#: Приложения, которые виджет не показывает (голосовые сообщения и т. п.).
DEFAULT_IGNORED_APPS = ("WhatsApp", "Telegram")


def parse_app_names(value: Any) -> list[str]:
    """Список названий из JSON или строка «a, b» из окна настроек — без повторов."""
    parts = value.split(",") if isinstance(value, str) else value
    names: dict[str, str] = {}
    for part in parts:
        if isinstance(part, str) and part.strip():
            names.setdefault(part.strip().casefold(), part.strip())
    return list(names.values())


def _coordinate(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if abs(number) <= MAX_COORDINATE else None


@dataclass
class Settings:
    always_on_top: bool = True
    hide_when_no_media: bool = False
    autostart_enabled: bool = False
    x: int | None = None
    y: int | None = None
    #: Масштаб виджета: 1.0 — максимальный размер, меньше — уменьшенный.
    scale: float = 1.0
    #: Мини-режим: только кнопки prev / play / next.
    mini: bool = False
    #: Прилипать к краям экрана при перетаскивании.
    snap_to_edges: bool = True
    #: Сколько ждать (с), прежде чем признать «медиа нет» — провал между треками.
    no_media_delay: float = 2.5
    #: Что делать, если трек стоит на паузе дольше pause_delay секунд.
    pause_action: str = PAUSE_DOCK
    pause_delay: int = 30
    #: Полупрозрачность, когда мышь не над виджетом (idle_opacity — в процентах).
    idle_translucent: bool = True
    idle_opacity: int = 60
    #: Цвет кольца прогресса берётся из обложки.
    ring_from_cover: bool = True
    #: Плееры этих приложений не показываются (часть названия, без учёта регистра).
    ignored_apps: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORED_APPS))

    @classmethod
    def from_dict(cls, data: Any) -> "Settings":
        """Строит настройки из (возможно битого) словаря: неизвестные ключи игнорируются."""
        if not isinstance(data, dict):
            return cls()
        data = _migrate(data)
        known = {f.name for f in fields(cls)}
        values: dict[str, Any] = {}
        for key, value in data.items():
            if key not in known:
                continue
            if key in _BOOL_FIELDS:
                values[key] = bool(value)
            elif key in _NUMBER_FIELDS:
                kind, low, high = _NUMBER_FIELDS[key]
                try:
                    number = kind(float(value))
                except (TypeError, ValueError, OverflowError):
                    continue  # битое значение — остаётся значение по умолчанию
                values[key] = kind(min(high, max(low, number)))
            elif key == "pause_action":
                if value in PAUSE_ACTIONS:
                    values[key] = value
            elif key in ("x", "y"):
                values[key] = _coordinate(value)
            elif key == "ignored_apps":
                if isinstance(value, (list, str)):
                    values[key] = parse_app_names(value)
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def _migrate(data: dict[str, Any]) -> dict[str, Any]:
    """Старый флажок «прятать на паузе» → pause_action/pause_delay."""
    if "pause_action" in data or not data.get("hide_on_pause"):
        return data
    migrated = {**data, "pause_action": PAUSE_HIDE}
    if "hide_on_pause_delay" in data:
        migrated.setdefault("pause_delay", data["hide_on_pause_delay"])
    return migrated


class SettingsStore:
    """Чтение/запись настроек. Запись атомарная (через временный файл)."""

    def __init__(self, config_dir: Path | str | None = None) -> None:
        self.config_dir = Path(config_dir) if config_dir is not None else default_config_dir()

    @property
    def path(self) -> Path:
        return self.config_dir / SETTINGS_FILE_NAME

    def load(self) -> Settings:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            logger.debug("файла настроек ещё нет: %s", self.path)
            return Settings()
        except OSError:
            logger.warning("не удалось прочитать настройки: %s", self.path, exc_info=True)
            return Settings()
        try:
            # utf-8-sig: Блокнот и PowerShell могут дописать в начало файла BOM.
            data = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("ожидался JSON-объект")
        except (ValueError, RecursionError):  # не UTF-8, битый JSON или не объект
            logger.warning(
                "битый файл настроек (%s) — значения по умолчанию", self.path,
                exc_info=True,
            )
            self._backup(raw)
            return Settings()
        return Settings.from_dict(data)

    def _backup(self, raw: bytes) -> None:
        """Копия битого файла рядом: следующее сохранение его перезапишет."""
        backup = self.path.with_suffix(".json.bak")
        try:
            backup.write_bytes(raw)
            logger.info("битый файл настроек сохранён: %s", backup)
        except OSError:
            logger.warning("не удалось сохранить копию настроек: %s", backup, exc_info=True)

    def save(self, settings: Settings) -> None:
        try:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(settings.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except OSError:
            logger.warning("не удалось сохранить настройки: %s", self.path, exc_info=True)


# ---------------------------------------------------------------------------
# Автозапуск (HKCU\\...\\Run)
# ---------------------------------------------------------------------------


def autostart_command() -> str | None:
    """Команда для ключа Run.

    В frozen-режиме (PyInstaller) — путь к sys.executable.
    В dev-режиме возвращаем None: python main.py в реестр не пишем.
    """
    if getattr(sys, "frozen", False):
        exe = sys.executable
        if not exe:
            return None
        return f'"{exe}"'
    return None


def _import_winreg(winreg_module: Any | None):
    if winreg_module is not None:
        return winreg_module
    import winreg  # noqa: PLC0415 — ленивый импорт, чтобы тесты не зависели от winreg

    return winreg


def set_autostart(
    enabled: bool,
    *,
    winreg_module: Any | None = None,
    command: str | None | object = ...,
) -> bool:
    """Включает/выключает автозапуск.

    Возвращает True, если реестр реально изменён.
    В dev-режиме (command is None) реестр не трогаем — возвращаем False.
    """
    if command is ...:
        command = autostart_command()
    if command is None:
        # Dev-режим: не регистрируем `python main.py`.
        return False
    winreg = _import_winreg(winreg_module)
    if enabled:
        try:
            key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY)
            try:
                winreg.SetValueEx(
                    key, AUTOSTART_RUN_VALUE_NAME, 0, winreg.REG_SZ, command
                )
            finally:
                winreg.CloseKey(key)
        except OSError:
            logger.warning("не удалось записать автозапуск в реестр", exc_info=True)
            return False
        logger.info("автозапуск включён в реестре")
        return True
    try:
        # Нужен доступ KEY_SET_VALUE: с KEY_READ DeleteValue падает с PermissionError.
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0, winreg.KEY_SET_VALUE
        )
    except FileNotFoundError:
        logger.debug("ветки Run нет — удалять нечего")
        return False
    try:
        winreg.DeleteValue(key, AUTOSTART_RUN_VALUE_NAME)
    except FileNotFoundError:
        logger.debug("значения автозапуска нет — удалять нечего")
        return False
    except OSError:
        logger.warning("не удалось удалить автозапуск из реестра", exc_info=True)
        return False
    finally:
        winreg.CloseKey(key)
    logger.info("автозапуск удалён из реестра")
    return True


def is_autostart_enabled(*, winreg_module: Any | None = None) -> bool:
    """Есть ли значение Run с нашим именем (независимо от режима dev/frozen)."""
    winreg = _import_winreg(winreg_module)
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY)
    except FileNotFoundError:
        return False
    try:
        winreg.QueryValueEx(key, AUTOSTART_RUN_VALUE_NAME)
    except FileNotFoundError:
        return False
    except OSError:
        logger.warning("не удалось прочитать автозапуск из реестра", exc_info=True)
        return False
    finally:
        winreg.CloseKey(key)
    return True
