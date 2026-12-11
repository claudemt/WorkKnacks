from __future__ import annotations

import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


_process_locks: dict[str, threading.RLock] = {}
_process_locks_guard = threading.Lock()


def path_lock(path: str | os.PathLike[str]) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    with _process_locks_guard:
        lock = _process_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _process_locks[key] = lock
        return lock


def _os_lock(fh, timeout: float) -> None:
    deadline = time.monotonic() + max(0.1, float(timeout))
    if os.name == 'nt':
        import msvcrt

        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b'\0')
            fh.flush()
        while True:
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'获取文件锁超时：{fh.name}')
                time.sleep(0.02)
    else:
        import fcntl

        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'获取文件锁超时：{fh.name}')
                time.sleep(0.02)


def _os_unlock(fh) -> None:
    try:
        if os.name == 'nt':
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def file_lock(path: str | os.PathLike[str], *, timeout: float = 15.0) -> Iterator[None]:
    lock_path = Path(str(path) + '.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with path_lock(lock_path):
        fh = open(lock_path, 'a+b')
        try:
            _os_lock(fh, timeout)
            try:
                yield
            finally:
                _os_unlock(fh)
        finally:
            fh.close()


def _fsync_parent(path: Path) -> None:

    if os.name == 'nt':
        return
    try:
        fd = os.open(str(path.parent), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def atomic_write_bytes(path: str | Path, data: bytes, *, fsync: bool = True) -> None:

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f'.{target.name}.',
        suffix='.tmp',
    )
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(bytes(data))
            fh.flush()
            if fsync:
                os.fsync(fh.fileno())
        if target.exists() and os.name != 'nt':
            try:
                os.chmod(temp_name, target.stat().st_mode)
            except OSError:
                pass
        os.replace(temp_name, target)
        temp_name = ''
        if fsync:
            _fsync_parent(target)
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def atomic_write_text(path: str | Path, text: str, *, encoding: str = 'utf-8', fsync: bool = True) -> None:
    atomic_write_bytes(path, str(text).encode(encoding), fsync=fsync)
