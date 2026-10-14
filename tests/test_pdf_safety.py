# -*- coding: utf-8 -*-
"""PDF 底线保障回归测试：字节完好 + 路径可打开。"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from src.library.archive import archive_pdf, rename_archived_entry
from src.core.project_paths import ProjectPaths
from src.library.entry import LibraryEntry, Creator
from src.library.index import LibraryIndex
from src.library.pdf_safety import ensure_pdf_openable, WINDOWS_SHELL_PATH_LIMIT


def _entry(title='测试', year=2020):
    return LibraryEntry(title=title, year=year, creators=[Creator.from_any('张三')])


def _pdf_bytes() -> bytes:
    return b'%PDF-1.4\n%%EOF\n'


def test_ensure_accepts_valid_pdf():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'a.pdf'
        p.write_bytes(_pdf_bytes())
        assert ensure_pdf_openable(p) == p


def test_ensure_rejects_corrupt_content():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'fake.pdf'
        p.write_bytes(b'<html>not a pdf</html>')
        with pytest.raises(RuntimeError, match='%PDF'):
            ensure_pdf_openable(p)


def test_ensure_rejects_empty_file():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'empty.pdf'
        p.write_bytes(b'')
        with pytest.raises(RuntimeError, match='%PDF'):
            ensure_pdf_openable(p)


def test_ensure_rejects_overlong_path():
    # 构造超 260 字符的真实文件路径，校验必须抛出明确错误
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        parts = ['x' * 30] * 12  # 12 层深目录
        cur = base
        for part in parts:
            cur = cur / part
        cur.mkdir(parents=True)
        p = cur / 'a.pdf'
        p.write_bytes(_pdf_bytes())
        assert len(str(p.resolve())) >= WINDOWS_SHELL_PATH_LIMIT
        with pytest.raises(RuntimeError, match='260'):
            ensure_pdf_openable(p)


def test_archive_rejects_corrupt_source_before_move():
    # 坏源 PDF：必须报错且文件原地不动，绝不进入归档
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = root / 'broken.pdf'
        src.write_bytes(b'just some text, not a pdf')
        ProjectPaths.for_root(root).ensure()
        with pytest.raises(RuntimeError, match='%PDF'):
            archive_pdf(root, src, _entry())
        assert src.read_bytes() == b'just some text, not a pdf'


def test_archive_preserves_pdf_bytes_and_openable():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = root / 'draft.pdf'
        src.write_bytes(_pdf_bytes())
        ProjectPaths.for_root(root).ensure()
        res = archive_pdf(root, src, _entry())
        assert res.pdf.read_bytes() == _pdf_bytes()
        ensure_pdf_openable(res.pdf)  # 归档后自动校验已通过
        assert len(str(res.pdf)) < WINDOWS_SHELL_PATH_LIMIT


def test_rename_preserves_pdf_bytes_and_openable():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = root / 'draft.pdf'
        src.write_bytes(_pdf_bytes())
        ProjectPaths.for_root(root).ensure()
        idx = LibraryIndex(root)
        res = archive_pdf(root, src, _entry(title='旧标题', year=2020), index=idx)
        entry = idx.get(res.entry.id)
        entry.title = '一个完全不同的新标题'  # 触发文件夹改名
        new_res = rename_archived_entry(root, entry, index=idx)
        assert new_res.pdf.read_bytes() == _pdf_bytes()
        ensure_pdf_openable(new_res.pdf)
        assert len(str(new_res.pdf)) < WINDOWS_SHELL_PATH_LIMIT
