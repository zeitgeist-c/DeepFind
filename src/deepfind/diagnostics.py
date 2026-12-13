"""Small, path-free lifecycle log for diagnosing packaged Windows exits."""
from __future__ import annotations

import faulthandler
import os
import time
from pathlib import Path
from . import paths

_stream = None


def _log_path() -> Path:
    base = paths.logs_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base / "lifecycle.log"


def install() -> None:
    global _stream
    if _stream is not None:
        return
    try:
        path = _log_path()
        if path.exists() and path.stat().st_size > 2_000_000:
            path.replace(path.with_suffix(".previous.log"))
        _stream = path.open("at", encoding="utf-8", buffering=1)
    except OSError:
        # Logging is optional even if a profile directory is temporarily locked.
        return
    faulthandler.enable(file=_stream, all_threads=True)
    record("start")


def record(stage: str, detail: str = "") -> None:
    if _stream is None:
        return
    # Callers pass fixed state names / exception types, never paths or messages.
    try:
        _stream.write(f"{int(time.time())} pid={os.getpid()} {stage} {detail}\n")
    except OSError:
        pass
