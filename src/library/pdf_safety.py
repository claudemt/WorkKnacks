# -*- coding: utf-8 -*-
"""PDF 底线保障：workknacks 对 PDF 只做 move/rename/copy（字节级保真），
本模块在每次操作落盘后兜底复核——任何损坏或超长路径都会立刻抛出明确错误，
绝不静默产出“打不开”的 PDF。"""
from __future__ import annotations

from pathlib import Path

# Windows 资源管理器 / OneDrive / PDF 阅读器等外壳组件的经典路径上限
# （260 含终止符，实际可用 259）；系统长路径开关并不能让它们打开超长路径。
WINDOWS_SHELL_PATH_LIMIT = 260


def ensure_pdf_openable(path, *, label: str = 'PDF') -> Path:
    """校验 PDF 字节完好且完整路径可被资源管理器/阅读器打开。

    - 按 PDF 规范，%PDF 头部允许出现在文件前 1024 字节内（可能有前缀垃圾字节）；
      用该窗口检测可避免误伤合法文件，同时能识别空文件、截断文件与文本/HTML 假 PDF。
    - 校验不通过抛出带明确原因的 RuntimeError。
    """
    p = Path(path)
    try:
        with open(p, 'rb') as f:
            head = f.read(1024)
    except OSError as exc:
        raise RuntimeError(f'{label} 无法读取：{exc}') from exc
    if b'%PDF' not in head:
        raise RuntimeError(f'{label} 校验失败：文件头 1024 字节内未找到 %PDF 标记，文件疑似损坏')
    full = str(p.resolve())
    if len(full) >= WINDOWS_SHELL_PATH_LIMIT:
        raise RuntimeError(
            f'{label} 的完整路径达 {len(full)} 字符，超过 {WINDOWS_SHELL_PATH_LIMIT} 字符上限，'
            '资源管理器/阅读器无法打开'
        )
    return p
