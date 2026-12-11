from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

WINDOWS_SHELL_PATH_LIMIT = 260


def iter_pdf_files(directory: Path, *, recursive: bool = False) -> Iterator[Path]:
    pattern = '*.[pP][dD][fF]'
    matches = directory.rglob(pattern) if recursive else directory.glob(pattern)
    return (path for path in matches if path.is_file())


def windows_path_units(path) -> int:
    text = str(path)
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def ensure_pdf_openable(path, *, label: str = 'PDF') -> Path:
    p = Path(path)
    try:
        with open(p, 'rb') as f:
            head = f.read(1024)
    except OSError as exc:
        raise RuntimeError(f'{label} 无法读取：{exc}') from exc
    if b'%PDF' not in head:
        raise RuntimeError(f'{label} 校验失败：文件头 1024 字节内未找到 %PDF 标记，文件疑似损坏')
    full = str(p.resolve())
    if windows_path_units(full) >= WINDOWS_SHELL_PATH_LIMIT:
        raise RuntimeError(
            f'{label} 的完整路径达 {windows_path_units(full)} 字符，超过 {WINDOWS_SHELL_PATH_LIMIT} 字符上限，'
            '资源管理器/阅读器无法打开'
        )
    return p
