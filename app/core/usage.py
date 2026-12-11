import json
import os
from datetime import datetime
from pathlib import Path

from .atomic_io import atomic_write_text, file_lock


class UsageLedger:

    def __init__(self, path: str | os.PathLike[str] = None):
        if path is None:
            from .runtime import runtime_dir
            path = runtime_dir() / 'usage.json'
        self.path = Path(path)
        self.load_error = ''
        self.data = self._load()
        self._signature = self._disk_signature()

    def _disk_signature(self):
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _load(self) -> dict:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                self.load_error = f'用量文件损坏：{self.path}'
        return {}

    def _refresh(self) -> None:
        if self._disk_signature() != self._signature:
            self.data = self._load()
            self._signature = self._disk_signature()

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self.path,
            json.dumps(self.data, ensure_ascii=False, indent=1),
        )

    @staticmethod
    def _month() -> str:
        return datetime.now().strftime('%Y-%m')

    def record(self, provider_id: str, chars: int):
        if chars <= 0:
            return
        month = self._month()
        with file_lock(self.path):
            disk = self._load()
            entry = disk.setdefault(str(provider_id), {})
            if not isinstance(entry, dict):
                entry = {}
                disk[str(provider_id)] = entry
            entry[month] = int(entry.get(month, 0) or 0) + int(chars)
            self.data = disk
            self._save()
            self._signature = self._disk_signature()

    def month_total(self, provider_id: str) -> int:
        self._refresh()
        bucket = self.data.get(provider_id, {})
        return int(bucket.get(self._month(), 0) or 0) if isinstance(bucket, dict) else 0

    def monthly_history(self, provider_id: str) -> dict:
        self._refresh()
        bucket = self.data.get(provider_id, {})
        return dict(bucket) if isinstance(bucket, dict) else {}
