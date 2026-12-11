from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

_CJK_NUM = '一二三四五六七八九十'
_TRAIL_QUOTE = r'[》」』]*'

_MARKER_PATTERNS = [
    (re.compile(rf'^(?P<base>.+?)\s*(?P<marker>[（(](?:上|中|下|续|续一|续二|续三|[{_CJK_NUM}])[)）]){_TRAIL_QUOTE}$'), False),
    (re.compile(rf'^(?P<base>.+?)\s*(?P<marker>上册|中册|下册|上篇|中篇|下篇){_TRAIL_QUOTE}$'), False),
    (re.compile(rf'^(?P<base>.+?)\s*(?P<marker>之[{_CJK_NUM}百]+){_TRAIL_QUOTE}$'), False),
    (re.compile(rf'^(?P<base>.+?)\s*(?P<marker>第[{_CJK_NUM}百]+[卷辑]){_TRAIL_QUOTE}$'), False),
    (re.compile(r'^(?P<base>.+?)\s*Part\s*(?P<marker>[IVX]+|[1-9]\d*)\s*$', re.I), True),
    (re.compile(r'^(?P<base>.+?)\s*(?P<marker>[（(](?:[1-9]|I{1,3}|IV|V|[IVX]+)[)）])\s*$'), False),
]

_CJK_ORDER = {
    '一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
    '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
    '上': 1, '中': 2, '下': 3,
    '续': 98, '续一': 99, '续二': 100, '续三': 101,
}


@dataclass(slots=True)
class Part:
    base: str = ''
    marker: str = ''
    order: int | None = None
    raw_marker: str = ''
    display_suffix: str = ''

    @property
    def canonical_order(self) -> int | None:
        return self.order


def _clean_text(value: Any) -> str:
    return re.sub(r'\s+', ' ', str(value or '').replace('　', ' ')).strip()


_CJK_DIGITS = {'零': 0, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
               '六': 6, '七': 7, '八': 8, '九': 9}


def _cjk_number(text: str) -> int | None:
    value = str(text or '').strip()
    if not value or any(ch not in '零一二三四五六七八九十百' for ch in value):
        return None
    total = 0
    current = 0
    for ch in value:
        if ch in _CJK_DIGITS:
            current = _CJK_DIGITS[ch]
        elif ch == '十':
            total += (current or 1) * 10
            current = 0
        elif ch == '百':
            total += (current or 1) * 100
            current = 0
        else:
            return None
    total += current
    return total or None


def _roman_to_int(text: str) -> int | None:
    values = {'I': 1, 'V': 5, 'X': 10}
    roman = str(text or '').strip().upper()
    if not roman or any(ch not in values for ch in roman):
        return None
    total = 0
    previous = 0
    for ch in reversed(roman):
        value = values[ch]
        total += -value if value < previous else value
        previous = max(previous, value)
    return total or None


def _order_for(marker: str) -> int | None:
    m = str(marker).strip()
    m = m.strip('（()）')
    if not m:
        return None
    if m in _CJK_ORDER:
        return _CJK_ORDER[m]
    if m.startswith('第') and len(m) >= 3 and m[-1] in '卷辑':
        return _cjk_number(m[1:-1])
    if m.startswith('之') and len(m) >= 2:
        return _cjk_number(m[1:])
    if len(m) > 1 and m[0] in '上下中':
        return _CJK_ORDER.get(m[0])
    if m.isdigit():
        return int(m)
    return _roman_to_int(m)


def parse_part(text: Any) -> Part | None:
    s = _clean_text(text)
    if not s:
        return None
    for pattern, english in _MARKER_PATTERNS:
        match = pattern.match(s)
        if not match:
            continue
        base = _clean_text(match.group('base'))
        marker = _clean_text(match.group('marker'))
        if len(base) < 2:
            continue
        display = f'Part {marker}' if english else marker
        return Part(
            base=base,
            marker=marker,
            order=_order_for(marker),
            raw_marker=marker,
            display_suffix=(' ' + display) if english else display,
        )
    return None


def strip_part_markers(text: Any) -> str:
    part = parse_part(text)
    return part.base if part else _clean_text(text)


def _norm(value: str) -> str:
    return ' '.join(''.join(ch.lower() if ch.isalnum() else ' ' for ch in str(value)).split())


def is_part_of(candidate_text: Any, parent_title: Any) -> bool:
    candidate_base = strip_part_markers(candidate_text)
    parent_base = strip_part_markers(parent_title)
    if not candidate_base or not parent_base:
        return False
    if candidate_base == parent_base:
        return True
    return SequenceMatcher(None, _norm(candidate_base), _norm(parent_base)).ratio() >= 0.85
