from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path


def rotate_log(path: Path, max_bytes: int, backups: int = 3) -> bool:
    """Rotate a log file when it reaches max_bytes. Returns True if rotated.

    Keeps path -> path.1 -> path.2 ... up to `backups` old files.
    """
    try:
        if max_bytes <= 0 or backups < 1 or not path.is_file():
            return False
        if path.stat().st_size < max_bytes:
            return False
        for idx in range(backups - 1, 0, -1):
            src = path.with_name(f"{path.name}.{idx}")
            dst = path.with_name(f"{path.name}.{idx + 1}")
            if src.exists():
                os.replace(src, dst)
        oldest = path.with_name(f"{path.name}.{backups + 1}")
        if oldest.exists():
            oldest.unlink()
        os.replace(path, path.with_name(f"{path.name}.1"))
        return True
    except Exception:
        return False


@contextmanager
def file_lock(path: Path):
    """Cross-process lock for a file. Uses a sidecar .lock file."""
    lock_path = path.with_name(path.name + ".lock")
    with lock_path.open("w") as lock_file:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)
