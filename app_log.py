"""Логирование приложения: файл %APPDATA%\\NowPlayingWidget\\app.log (UTF-8).

Ротация: 1 МБ × 3 резервных копии. Уровень INFO; с NOW_PLAYING_DEBUG=1 — DEBUG.
Настройка выполняется в main.py; остальные модули берут логгеры через getLogger.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from settings import default_config_dir

LOG_FILE_NAME = "app.log"
DEBUG_ENV_VAR = "NOW_PLAYING_DEBUG"
MAX_BYTES = 1_000_000
BACKUP_COUNT = 3

_LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"


def debug_enabled() -> bool:
    """True, если включён DEBUG-режим (NOW_PLAYING_DEBUG=1)."""
    raw = os.environ.get(DEBUG_ENV_VAR, "").strip().lower()
    return raw not in ("", "0", "false", "no", "off")


def setup_logging() -> Path:
    """Создаёт файловый обработчик с ротацией. Возвращает путь к логу."""
    path = default_config_dir() / LOG_FILE_NAME
    level = logging.DEBUG if debug_enabled() else logging.INFO

    root = logging.getLogger()
    root.setLevel(level)

    has_file_handler = any(
        isinstance(h, RotatingFileHandler) for h in root.handlers
    )
    if not has_file_handler:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                path,
                maxBytes=MAX_BYTES,
                backupCount=BACKUP_COUNT,
                encoding="utf-8",  # не-ASCII и эмодзи в названиях — без проблем
            )
            handler.setFormatter(logging.Formatter(_LOG_FORMAT))
            handler.setLevel(level)
            root.addHandler(handler)
        except OSError:
            # Нет доступа к каталогу — приложение работает без файла лога.
            root.warning("не удалось открыть файл лога: %s", path, exc_info=True)
    return path


def install_excepthook() -> None:
    """Необработанные исключения — в лог.

    В windowed-сборке (PyInstaller, console=False) stderr отсутствует, и
    исключение в Qt-слоте или потоке иначе бесследно пропадает.
    """
    log = logging.getLogger("npw.crash")
    previous = sys.excepthook

    def hook(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous(exc_type, exc, tb)
            return
        log.critical("необработанное исключение", exc_info=(exc_type, exc, tb))
        if sys.stderr is not None:
            previous(exc_type, exc, tb)

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        log.critical(
            "необработанное исключение в потоке %s",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = hook
    threading.excepthook = thread_hook
