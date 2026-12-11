import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from .atomic_io import atomic_write_text, file_lock
from .runtime import runtime_dir


class ProgressManager:

    def __init__(self, state_path: str = None, save_every: int = 10, namespace: str = 'default'):
        if state_path is None:
            state_path = runtime_dir() / '.progress.json'
        self.state_path = Path(state_path)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.load_error = ''
        self.state = self._read_disk()
        self.namespace = str(namespace or 'default')

        self._snapshot: tuple[str, str] | None = None
        self._save_every = max(1, int(save_every))
        self._since_save = 0
        self._dirty: dict[str, dict[str, str]] = {}
        self._invalidated: set[str] = set()
        self._disk_signature = self._signature()

    def bind_snapshot(self, file_path: str, content) -> str:
        raw = content.encode('utf-8') if isinstance(content, str) else bytes(content)
        digest = hashlib.sha256(self.namespace.encode('utf-8') + b'\0' + raw).hexdigest()[:20]
        key = os.path.normcase(os.path.abspath(str(file_path)))
        self._snapshot = (key, digest)
        return digest

    def _signature(self):
        try:
            stat = self.state_path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    @staticmethod
    def _parse(raw: bytes) -> dict:
        data = json.loads(raw.decode('utf-8'))
        if not isinstance(data, dict):
            raise ValueError('进度文件顶层必须是 JSON 对象')
        return data

    def _quarantine(self, raw: bytes) -> None:
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        target = self.state_path.with_name(self.state_path.name + f'.corrupt-{stamp}')
        try:
            target.write_bytes(raw)
        except OSError as exc:
            self.load_error = f'进度文件损坏且无法保留副本：{self.state_path}（{exc}）'
            return
        self.load_error = f'进度文件损坏，原字节已保留到 {target}'

    def _read_disk(self, *, quarantine: bool = True) -> dict:
        if not self.state_path.exists():
            return {}
        try:
            raw = self.state_path.read_bytes()
        except OSError as exc:
            self.load_error = f'无法读取进度文件：{self.state_path}（{exc}）'
            return {}
        try:
            return self._parse(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            if quarantine:
                self._quarantine(raw)
            else:
                self.load_error = f'进度文件损坏：{self.state_path}（{exc}）'
            return {}

    def _load(self) -> dict:
        return self._read_disk()

    def _apply_pending(self, disk: dict) -> None:
        for fh in self._invalidated:
            disk.pop(fh, None)
        for fh, chunks in self._dirty.items():
            bucket = disk.get(fh)
            if not isinstance(bucket, dict):
                bucket = {}
                disk[fh] = bucket
            bucket.update(chunks)

    def _refresh(self) -> None:
        signature = self._signature()
        if signature == self._disk_signature:
            return
        disk = self._read_disk()
        self._apply_pending(disk)
        self.state = disk
        self._disk_signature = signature

    def _save(self) -> None:
        with file_lock(self.state_path):
            disk = self._read_disk()
            self._apply_pending(disk)
            atomic_write_text(
                self.state_path,
                json.dumps(disk, ensure_ascii=False, separators=(',', ':')),
            )
            self.state = disk
            self._dirty.clear()
            self._invalidated.clear()
            self._since_save = 0
            self._disk_signature = self._signature()

    def flush(self):
        if self._dirty or self._invalidated:
            self._save()

    def file_hash(self, path: str) -> str:
        key = os.path.normcase(os.path.abspath(str(path)))
        if self._snapshot is not None and self._snapshot[0] == key:
            return self._snapshot[1]
        with open(path, 'rb') as f:
            raw = f.read()
        return hashlib.sha256(self.namespace.encode('utf-8') + b'\0' + raw).hexdigest()[:20]

    def get_chunk(self, file_path: str, chunk_idx: int) -> str | None:
        fh = self.file_hash(file_path)
        self._refresh()
        bucket = self.state.get(fh, {})
        return bucket.get(str(chunk_idx)) if isinstance(bucket, dict) else None

    def set_chunk(self, file_path: str, chunk_idx: int, result: str):
        fh = self.file_hash(file_path)
        bucket = self.state.get(fh)
        if not isinstance(bucket, dict):
            bucket = {}
            self.state[fh] = bucket
        bucket[str(chunk_idx)] = result
        self._dirty.setdefault(fh, {})[str(chunk_idx)] = result
        self._invalidated.discard(fh)
        self._since_save += 1
        if self._since_save >= self._save_every:
            self._save()

    def invalidate(self, file_path: str):
        fh = self.file_hash(file_path)
        self.state.pop(fh, None)
        self._dirty.pop(fh, None)
        self._invalidated.add(fh)
        self._save()

    def clear(self):
        with file_lock(self.state_path):
            atomic_write_text(self.state_path, '{}')
            self.state = {}
            self._dirty.clear()
            self._invalidated.clear()
            self._since_save = 0
            self._disk_signature = self._signature()

    def total_cached(self, file_path: str) -> int:
        fh = self.file_hash(file_path)
        self._refresh()
        bucket = self.state.get(fh, {})
        return len(bucket) if isinstance(bucket, dict) else 0
