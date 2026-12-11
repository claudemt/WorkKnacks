from __future__ import annotations

import os
import re
from pathlib import Path


class ProjectPathError(ValueError):
    pass


_RESERVED_NAMES = {
    'con', 'prn', 'aux', 'nul', 'clock$', 'conin$', 'conout$',
    *(f'com{i}' for i in range(1, 10)),
    *(f'lpt{i}' for i in range(1, 10)),
}
_DRIVE_RE = re.compile(r'^[A-Za-z]:')
_INVALID_CHARS = set('<>:"|?*')
_CONTROL_CHARS = {chr(code) for code in range(32)}


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    checker = getattr(path, 'is_junction', None)
    if checker is None:
        return False
    try:
        return bool(checker())
    except OSError:
        return True


class ProjectPathPolicy:

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).expanduser().resolve()

    @classmethod
    def for_root(cls, root: str | os.PathLike[str]) -> 'ProjectPathPolicy':
        return cls(root)

    def _validate_component(self, part: str, rel: str) -> None:
        if part in ('', '.', '..'):
            raise ProjectPathError(f'路径组件非法：{rel!r}')
        if part.endswith('.') or part.endswith(' '):
            raise ProjectPathError(f'路径组件不能以点或空格结尾：{rel!r}')
        for ch in part:
            if ch in _INVALID_CHARS or ch in _CONTROL_CHARS:
                raise ProjectPathError(f'路径包含非法字符 {ch!r}：{rel!r}')
        stem = part.split('.', 1)[0].strip().casefold()
        if stem in _RESERVED_NAMES:
            raise ProjectPathError(f'路径使用了系统保留名：{rel!r}')

    def validate_relative(self, rel: str | os.PathLike[str], *, allow_empty: bool = False) -> str:
        raw = rel if isinstance(rel, str) else str(rel)
        if '\x00' in raw:
            raise ProjectPathError('路径不能包含 NUL 字符')
        text = raw.replace('\\', '/')
        if text in ('', '.'):
            if allow_empty:
                return ''
            raise ProjectPathError('路径不能为空')
        if text.startswith('/') or _DRIVE_RE.match(text) or raw.startswith('\\\\'):
            raise ProjectPathError(f'只接受项目内相对路径：{raw!r}')
        parts = [part for part in text.split('/') if part != '']
        if not parts:
            if allow_empty:
                return ''
            raise ProjectPathError('路径不能为空')
        for part in parts:
            self._validate_component(part, raw)
        return '/'.join(parts)

    def _relative_inside_root(self, target: Path) -> Path:
        try:
            return target.relative_to(self.root)
        except ValueError as exc:
            raise ProjectPathError(f'路径越出项目根目录：{target}') from exc

    def _reject_reparse_components(self, target: Path) -> None:
        current = self.root
        for part in self._relative_inside_root(target).parts:
            current = current / part
            if _is_reparse_point(current):
                raise ProjectPathError(f'拒绝经过符号链接/junction 的路径：{target}')

    def _real_within_root(self, target: Path) -> None:
        try:
            real_root = os.path.normcase(os.path.realpath(self.root))
            real_target = os.path.normcase(os.path.realpath(target))
        except OSError as exc:
            raise ProjectPathError(f'无法解析真实路径：{target}') from exc
        if real_target != real_root and not real_target.startswith(real_root + os.sep):
            raise ProjectPathError(f'真实路径越出项目根目录：{target}')

    def _checked(self, target: Path) -> Path:
        self._reject_reparse_components(target)
        self._real_within_root(target)
        return target

    def resolve_read(self, path: str | os.PathLike[str], *, must_exist: bool = False) -> Path:
        target = self._coerce(path)
        self._checked(target)
        if must_exist and not target.exists():
            raise FileNotFoundError(str(target))
        return target

    def resolve_write(self, path: str | os.PathLike[str]) -> Path:
        return self._checked(self._coerce(path))

    def validate_manifest_path(self, rel: str | os.PathLike[str]) -> str:
        checked = self.validate_relative(rel)
        target = self.root / checked
        self._reject_reparse_components(target)
        self._real_within_root(target)
        return checked

    def _coerce(self, path: str | os.PathLike[str]) -> Path:
        raw = path if isinstance(path, str) else str(path)
        candidate = Path(raw).expanduser()
        if candidate.is_absolute() or _DRIVE_RE.match(raw):
            return candidate
        return self.root / self.validate_relative(raw)

    def relative(self, path: str | os.PathLike[str]) -> str:
        candidate = Path(str(path)).expanduser()
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = Path(os.path.abspath(str(candidate)))
        rel = self._relative_inside_root(resolved)
        posix = rel.as_posix()
        return '' if posix == '.' else posix

    def contains(self, path: str | os.PathLike[str]) -> bool:
        try:
            self.relative(path)
        except (ProjectPathError, OSError):
            return False
        return True
