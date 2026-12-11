import os
import re
from pathlib import Path
from threading import RLock

from .atomic_io import atomic_write_text, file_lock


class ConfigError(ValueError):
    pass


_KEY_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_BOOL_KEYS = {'REALTIME_BACKUP'}


class Config:

    def __init__(self, project_root: str = None):
        if project_root is None:
            project_root = Path(__file__).resolve().parent.parent.parent
        self.root = Path(project_root)
        self.env_path = self.root / 'config' / '.env.local'
        self._lock = RLock()
        self._values: dict[str, str] = {}
        self._values_signature = None
        self._injected: dict[str, str] = {}
        self._current_values()

    def _file_signature(self):
        try:
            stat = self.env_path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _read_file_values(self) -> dict[str, str]:
        values: dict[str, str] = {}
        if not self.env_path.exists():
            return values
        try:
            lines = self.env_path.read_text(encoding='utf-8').splitlines()
        except (OSError, UnicodeDecodeError):
            return values
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith('#') or '=' not in stripped:
                continue
            key, val = stripped.split('=', 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if not _KEY_RE.match(key) or _CONTROL_RE.search(val):
                continue
            values[key] = val
        return values

    def _sync_environ(self, values: dict[str, str]) -> None:
        for key in list(self._injected):
            if key not in values and os.environ.get(key) == self._injected.get(key):
                os.environ.pop(key, None)
                self._injected.pop(key, None)
        for key, value in values.items():
            if not value:
                continue
            if key in os.environ and os.environ[key] != self._injected.get(key):
                continue
            os.environ[key] = value
            self._injected[key] = value

    def _current_values(self) -> dict[str, str]:
        signature = self._file_signature()
        with self._lock:
            if signature != self._values_signature:
                self._values = self._read_file_values()
                self._values_signature = signature
                self._sync_environ(self._values)
            return self._values

    def reload(self) -> None:
        with self._lock:
            self._values = {}
            self._values_signature = None
        self._current_values()

    def get(self, key: str, default: str = '') -> str:
        if key in os.environ:
            return os.environ[key]
        values = self._current_values()
        if key in values:
            return values[key]
        return default

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.get(key, str(default)))
        except (TypeError, ValueError):
            return default

    def get_float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.get(key, str(default)))
        except (TypeError, ValueError):
            return default

    def has(self, key: str) -> bool:
        return bool(self.get(key))

    @staticmethod
    def validate_values(values: dict) -> dict[str, str]:
        normalized: dict[str, str] = {}
        for key, value in (values or {}).items():
            key_text = str(key).strip()
            if not _KEY_RE.match(key_text):
                raise ConfigError(f'配置键非法：{key!r}')
            text = '' if value is None else str(value).strip()
            if _CONTROL_RE.search(text):
                raise ConfigError(f'配置值不能包含换行或控制字符：{key_text}')
            if key_text in _BOOL_KEYS and text not in ('', '0', '1'):
                raise ConfigError(f'{key_text} 只接受 0 或 1：{text!r}')
            normalized[key_text] = text
        return normalized

    def set(self, key: str, value: str):
        self.set_many({key: value})

    def _render_env_file(self, normalized: dict[str, str]) -> str:
        existing = []
        if self.env_path.exists():
            try:
                existing = self.env_path.read_text(encoding='utf-8').splitlines(keepends=True)
            except (OSError, UnicodeDecodeError):
                existing = []
        output = []
        seen = set()
        for line in existing:
            stripped = line.strip()
            if '=' in stripped and not stripped.startswith('#'):
                key = stripped.split('=', 1)[0].strip()
                if key in normalized:
                    output.append(f'{key}={normalized[key]}\n')
                    seen.add(key)
                    continue
            output.append(line if line.endswith('\n') else line + '\n')
        if output and output[-1].strip():
            output.append('\n')
        for key, value in normalized.items():
            if key not in seen:
                output.append(f'{key}={value}\n')
        return ''.join(output)

    def set_many(self, values: dict[str, str]):
        normalized = self.validate_values(values)
        if not normalized:
            return
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(self.env_path):
            payload = self._render_env_file(normalized)
            atomic_write_text(self.env_path, payload)
        with self._lock:
            self._values.update(normalized)
            self._values_signature = self._file_signature()
            for key, value in normalized.items():
                if value:
                    os.environ[key] = value
                    self._injected[key] = value
                else:
                    if os.environ.get(key) == self._injected.get(key):
                        os.environ.pop(key, None)
                    self._injected.pop(key, None)


config = Config()
