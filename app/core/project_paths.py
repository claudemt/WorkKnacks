from __future__ import annotations

import hashlib
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .atomic_io import atomic_write_text


def _delete_file(path: Path) -> None:
    os.unlink(path)


def _delete_dir(path: Path) -> None:
    os.rmdir(path)


@dataclass(frozen=True, slots=True)
class ProjectPaths:


    root: Path

    @classmethod
    def for_root(cls, root: str | os.PathLike[str]) -> 'ProjectPaths':
        return cls(Path(root).expanduser().resolve())

    @property
    def internal(self) -> Path:
        return self.root / '.workknacks'

    @property
    def state(self) -> Path:
        return self.internal / 'state'

    @property
    def index(self) -> Path:
        return self.state / 'index.json'

    @property
    def agent_config(self) -> Path:
        return self.state / 'agent.json'

    @property
    def sessions(self) -> Path:
        return self.internal / 'sessions'

    @property
    def cache(self) -> Path:
        return self.internal / 'cache'

    @property
    def metadata_cache(self) -> Path:
        return self.cache / 'metadata'

    @property
    def backups(self) -> Path:
        return self.internal / 'backups'

    @property
    def history(self) -> Path:
        return self.internal / 'history'

    @property
    def temp(self) -> Path:
        return self.internal / 'tmp'

    @property
    def agent_worktree(self) -> Path:

        return self.temp / 'agent-worktree'

    @property
    def agent_runs(self) -> Path:
        return self.temp / 'agent-runs'

    @property
    def agent_lock(self) -> Path:
        return self.state / 'agent.lock'

    def new_agent_run_dir(self, token: str | None = None) -> Path:

        name = token or (
            datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            + f'-{os.getpid()}-{uuid.uuid4().hex[:8]}'
        )
        path = self.agent_runs / str(name)
        path.mkdir(parents=True, exist_ok=False)
        return path

    def cleanup_agent_runs(self, max_age_seconds: float = 24 * 3600) -> int:

        root = self.agent_runs
        if not root.exists():
            return 0
        removed = 0
        now = time.time()
        try:
            candidates = list(root.iterdir())
        except OSError:
            return 0
        for path in candidates:
            try:
                if not path.is_dir() or path.is_symlink():
                    continue
                stat = path.stat()
            except OSError:
                continue
            if now - stat.st_mtime < max_age_seconds:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        return removed

    def ensure(self) -> 'ProjectPaths':

        self.internal.mkdir(parents=True, exist_ok=True)
        self._ensure_runtime_ignore()
        for path in (self.state, self.sessions, self.cache, self.backups, self.temp, self.history):
            path.mkdir(parents=True, exist_ok=True)
        return self

    RUNTIME_IGNORE_HEADER = '# WorkKnacks runtime data (auto-managed, safe to keep)'
    RUNTIME_IGNORE_ENTRIES = ('history/', 'backups/', 'cache/', 'sessions/', 'state/', 'tmp/', '/*.txt')

    def ensure_runtime_gitignore(self) -> None:
        self.internal.mkdir(parents=True, exist_ok=True)
        self._ensure_runtime_ignore()

    def _ensure_runtime_ignore(self) -> None:
        target = self.internal / '.gitignore'
        existing = ''
        if target.exists():
            try:
                existing = target.read_text(encoding='utf-8')
            except OSError:
                return
        lines = {line.strip() for line in existing.replace('\r\n', '\n').split('\n')}
        missing = [entry for entry in self.RUNTIME_IGNORE_ENTRIES if entry not in lines]
        if not missing and self.RUNTIME_IGNORE_HEADER in lines:
            return
        parts = existing
        if parts and not parts.endswith('\n'):
            parts += '\n'
        if self.RUNTIME_IGNORE_HEADER not in lines:
            parts += self.RUNTIME_IGNORE_HEADER + '\n'
        for entry in missing:
            parts += entry + '\n'
        atomic_write_text(target, parts)

    def cache_file(self, namespace: str, key: str, suffix: str = '.json') -> Path:
        safe_ns = ''.join(ch for ch in str(namespace) if ch.isalnum() or ch in '-_') or 'misc'
        digest = hashlib.sha256(str(key).encode('utf-8', errors='replace')).hexdigest()
        folder = self.cache / safe_ns
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f'{digest}{suffix}'

    def cleanup_cache(self, *, max_age_days: int = 14, max_bytes: int = 256 * 1024 * 1024) -> dict[str, int]:

        cache = self.cache
        if not cache.exists():
            return {'removed_files': 0, 'removed_bytes': 0, 'remaining_bytes': 0}
        now = time.time()
        max_age = max(1, int(max_age_days)) * 86400
        files: list[tuple[float, int, Path]] = []
        removed_files = 0
        removed_bytes = 0
        for path in cache.rglob('*'):
            if not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if now - stat.st_mtime > max_age:
                try:
                    size = stat.st_size
                    path.unlink()
                    removed_files += 1
                    removed_bytes += size
                except OSError:
                    pass
                continue
            files.append((stat.st_mtime, stat.st_size, path))
        total = sum(item[1] for item in files)
        for _mtime, size, path in sorted(files, key=lambda item: item[0]):
            if total <= max_bytes:
                break
            try:
                path.unlink()
                total -= size
                removed_files += 1
                removed_bytes += size
            except OSError:
                pass

        for folder in sorted((p for p in cache.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            try:
                folder.rmdir()
            except OSError:
                pass
        return {'removed_files': removed_files, 'removed_bytes': removed_bytes, 'remaining_bytes': max(0, total)}

    def wipe_cache(self, *, skip: Iterable[str | os.PathLike[str]] = ()) -> dict:
        cache = self.cache
        report: dict = {
            'deleted_files': 0,
            'deleted_dirs': 0,
            'deleted_bytes': 0,
            'failed_paths': [],
            'skipped_active': [],
        }
        protected = {
            os.path.normcase(os.path.realpath(path))
            for path in (self.state, self.history, self.backups, self.sessions, self.temp, self.root)
        }
        try:
            cache_real = os.path.normcase(os.path.realpath(cache))
        except OSError:
            cache_real = ''
        if not cache_real or cache_real in protected:
            raise ValueError(f'拒绝清理非缓存目录：{cache}')
        if not cache.exists() or not cache.is_dir():
            return report
        skip_real = {os.path.normcase(os.path.realpath(path)) for path in skip}

        def walk(directory: Path) -> None:
            for child in sorted(directory.iterdir()):
                child_real = os.path.normcase(os.path.realpath(child))
                if child_real in skip_real:
                    report['skipped_active'].append(str(child))
                    continue
                if child.is_dir() and not child.is_symlink():
                    walk(child)
                    try:
                        _delete_dir(child)
                        report['deleted_dirs'] += 1
                    except OSError:
                        report['failed_paths'].append(str(child))
                else:
                    try:
                        size = child.stat().st_size if not child.is_symlink() else 0
                        _delete_file(child)
                        report['deleted_files'] += 1
                        report['deleted_bytes'] += size
                    except OSError:
                        report['failed_paths'].append(str(child))

        walk(cache)
        return report

    def reset_temp(self) -> None:
        if self.temp.exists():
            shutil.rmtree(self.temp, ignore_errors=True)
        self.temp.mkdir(parents=True, exist_ok=True)
        self.temp.mkdir(parents=True, exist_ok=True)
