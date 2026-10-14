# -*- coding: utf-8 -*-
"""回归测试：build_name 的根路径自适应上限，保证 PDF 路径（含冲突后缀）< 260。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from src.library.entry import LibraryEntry, Creator
from src.library.rename import (
    build_name,
    WINDOWS_SHELL_PATH_LIMIT,
    _CONFLICT_SUFFIX_LEN,
    _PDF_SUFFIX_LEN,
    _PATH_SAFETY_MARGIN,
)


def _entry(title: str) -> LibraryEntry:
    return LibraryEntry(
        title=title,
        year=2026,
        creators=[Creator(family='Li', given='Jing'), Creator(family='Wen', given='Wu')],
    )


def _expected_cap(root: Path) -> int:
    root_len = len(str(root.expanduser().resolve()))
    return (
        WINDOWS_SHELL_PATH_LIMIT
        - root_len
        - 2 * _CONFLICT_SUFFIX_LEN
        - _PDF_SUFFIX_LEN
        - _PATH_SAFETY_MARGIN
    ) // 2


def test_build_name_root_budget_keeps_pdf_under_260():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        cap = _expected_cap(root)
        entry = _entry('X' * 200)  # 超长标题
        base = build_name(entry, root=root)
        assert len(base) <= cap
        pdf = root / base / (base + '.pdf')
        assert len(str(pdf)) < WINDOWS_SHELL_PATH_LIMIT
        # 冲突后缀“( 2)”后仍不超限
        conflicted = root / (base + ' (2)') / (base + ' (2)' + '.pdf')
        assert len(str(conflicted)) < WINDOWS_SHELL_PATH_LIMIT


def test_build_name_no_unnecessary_truncation():
    # 短名称不应被根路径预算误伤
    entry = _entry('Introduction to Quantum Optics')
    base = build_name(entry, root=Path(tempfile.mkdtemp()))
    assert base == 'Li and Wen - 2026 - Introduction to Quantum Optics'


def test_build_name_word_boundary_truncation():
    # 截断发生在词边界，不切断单词中间
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        entry = _entry('Amazing '.join(['Word']) + ' Long' * 200)
        base = build_name(entry, root=root)
        if len(base) < len(entry.title):
            assert not base.endswith(' ')


def test_build_name_long_root_more_aggressive():
    # 根路径越深，可用文件夹名越短（自适应）
    with tempfile.TemporaryDirectory() as d:
        shallow = Path(d) / 'a'
        deep = Path(d) / ('b' * 60)
        shallow.mkdir(parents=True)
        deep.mkdir(parents=True)
        entry = _entry('X' * 300)
        base_shallow = build_name(entry, root=shallow)
        base_deep = build_name(entry, root=deep)
        assert len(base_shallow) >= len(base_deep)
