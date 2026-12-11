from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path


MENTION_RE = re.compile(r'@(file|skill)\b', re.I)
SENSITIVE_PARTS = {'.git', '.workknacks', '.claude', '.ssh', '.aws', '__pycache__', '.pytest_cache', 'node_modules'}
_SENSITIVE_DIRS = frozenset(part.casefold() for part in SENSITIVE_PARTS)
SENSITIVE_NAME_TOKENS = {'cookie', 'cookies', 'credential', 'credentials', 'secret', 'secrets', 'token', 'tokens', 'password', 'passwd', 'apikey', 'api_key', 'private_key', 'records_list'}
_SENSITIVE_NAME_TOKENS = frozenset(SENSITIVE_NAME_TOKENS)
_SENSITIVE_STEM_WORDS = frozenset({'cookie', 'cookies', 'credential', 'credentials', 'secret', 'secrets', 'token', 'tokens', 'password', 'passwd', 'apikey'})
_WORD_RE = re.compile(r'[a-z0-9]+')
_TRAILING_PUNCT = '，,;；。'


@dataclass(frozen=True, slots=True)
class Mention:
    kind: str
    value: str
    start: int
    end: int


@dataclass(slots=True)
class ParsedMentions:
    text: str
    clean_text: str
    mentions: list[Mention]

    def values(self, kind: str) -> list[str]:
        return [m.value for m in self.mentions if m.kind == kind]


def parse_mentions(text: str) -> ParsedMentions:

    source = str(text or '')
    protected = _protected_ranges(source)
    mentions = _mention_list(source, protected)
    clean = _remove_mentions(source, mentions, protected)
    return ParsedMentions(source, clean, mentions)


def _mention_list(source: str, protected: list[tuple[int, int]]) -> list[Mention]:
    candidates = [
        match for match in MENTION_RE.finditer(source)
        if not _inside(match.start(), protected)
    ]
    matches: list[re.Match] = []
    for match in candidates:
        if _valid_boundary(source, match.start()):
            matches.append(match)
        elif matches and _touching_after(source, matches[-1], match):
            matches.append(match)
    mentions: list[Mention] = []
    consumed = -1
    for index, match in enumerate(matches):
        if match.start() < consumed:
            continue
        value, value_start, value_end, quoted = _parse_value(source, match.end())
        if not value:
            continue
        if not quoted:
            next_start = matches[index + 1].start() if index + 1 < len(matches) else len(source)
            if next_start < value_end:
                value_end = next_start
            raw = source[value_start:value_end].rstrip(_TRAILING_PUNCT)
            value = raw
            value_end = value_start + len(raw)
            if not value:
                continue
        mentions.append(Mention(match.group(1).casefold(), value, match.start(), value_end))
        consumed = value_end
    return mentions


def _touching_after(source: str, previous: re.Match, match: re.Match) -> bool:

    if source[match.start() - 1] in '\\/':
        return False
    value, value_start, value_end, quoted = _parse_value(source, previous.end())
    if quoted or not value:
        return False
    return value_start < match.start() < value_end


def _parse_value(source: str, start: int) -> tuple[str, int, int, bool]:

    index = start
    length = len(source)
    while index < length and source[index] in ' \t':
        index += 1
    if index >= length or source[index] in '\r\n':
        return '', index, index, False
    quote = source[index] if source[index] in {'"', "'"} else ''
    if quote:
        cursor = index + 1
        buffer: list[str] = []
        while cursor < length:
            char = source[cursor]
            if char in '\r\n':
                break
            if char == '\\' and cursor + 1 < length and source[cursor + 1] in {quote, '\\'}:
                buffer.append(source[cursor + 1])
                cursor += 2
                continue
            if char == quote:
                cursor += 1
                break
            buffer.append(char)
            cursor += 1
        return ''.join(buffer).strip(), index + 1, cursor, True
    cursor = index
    while cursor < length and not source[cursor].isspace():
        cursor += 1
    return source[index:cursor], index, cursor, False


def _remove_mentions(source: str, mentions: list[Mention], protected: list[tuple[int, int]]) -> str:
    pieces: list[str] = []
    cursor = 0
    for mention in mentions:
        pieces.append(_collapse(source[cursor:mention.start], protected, cursor))
        cursor = mention.end
    pieces.append(_collapse(source[cursor:], protected, cursor))
    merged = ''
    for piece in pieces:
        if not piece:
            continue
        if merged and merged[-1] in ' \t' and piece[0] in ' \t':
            piece = piece.lstrip(' \t')
            if not piece:
                continue
        merged += piece
    return merged.strip()


def _collapse(chunk: str, protected: list[tuple[int, int]], offset: int) -> str:

    if not chunk:
        return ''
    local = [(max(a - offset, 0), min(b - offset, len(chunk))) for a, b in protected]
    local = [(a, b) for a, b in local if 0 <= a < b <= len(chunk)]
    if not local:
        return _collapse_plain(chunk)
    out: list[str] = []
    cursor = 0
    for start, end in local:
        if start > cursor:
            out.append(_collapse_plain(chunk[cursor:start]))
        out.append(chunk[start:end])
        cursor = end
    if cursor < len(chunk):
        out.append(_collapse_plain(chunk[cursor:]))
    return ''.join(out)


def _collapse_plain(chunk: str) -> str:
    chunk = re.sub(r'[ \t]{2,}', ' ', chunk)
    return re.sub(r' *\n *', '\n', chunk)


def _inside(position: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= position < end for start, end in ranges)


def _valid_boundary(source: str, position: int) -> bool:

    if position <= 0:
        return True
    previous = source[position - 1]
    if previous.isspace():
        return True
    return previous in '"\'([{<:：,，;；。、（【'


def _protected_ranges(source: str) -> list[tuple[int, int]]:
    fenced = _fenced_ranges(source)
    inline = _inline_code_ranges(source, fenced)
    combined = sorted(fenced + inline)
    merged: list[tuple[int, int]] = []
    for start, end in combined:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _fenced_ranges(source: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    fence: tuple[str, int, int] | None = None
    offset = 0
    for line in source.splitlines(keepends=True):
        stripped = line.lstrip()
        match = re.match(r'(`{3,}|~{3,})', stripped)
        if fence is None:
            if match:
                fence = (match.group(1)[0], len(match.group(1)), offset)
        elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= fence[1]:
            ranges.append((fence[2], offset + len(line)))
            fence = None
        offset += len(line)
    if fence is not None:
        ranges.append((fence[2], len(source)))
    return ranges


def _inline_code_ranges(source: str, fenced: list[tuple[int, int]]) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for start, end in _complement(fenced, len(source)):
        cursor = start
        while cursor < end:
            if source[cursor] != '`':
                cursor += 1
                continue
            run = 1
            while cursor + run < end and source[cursor + run] == '`':
                run += 1
            closing = source.find('`' * run, cursor + run, end)
            if closing == -1:
                cursor += run
                continue
            ranges.append((cursor, closing + run))
            cursor = closing + run
    return ranges


def _complement(ranges: list[tuple[int, int]], length: int) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    cursor = 0
    for start, end in sorted(ranges):
        if start > cursor:
            result.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < length:
        result.append((cursor, length))
    return result


def _is_sensitive_completion_name(name: str) -> bool:
    low = name.casefold()
    if low.startswith('.env') or low in {'id_rsa', 'id_ed25519'}:
        return True
    dot = low.rfind('.')
    stem = low if dot <= 0 else low[:dot]
    if stem in _SENSITIVE_NAME_TOKENS:
        return True
    words = set(_WORD_RE.findall(stem))
    return bool(words & _SENSITIVE_STEM_WORDS) or {'private', 'key'} <= words or stem == 'records_list'


def is_sensitive_project_path(path: str | Path, root: str | Path | None = None) -> bool:
    candidate = Path(path)
    if root is not None:
        try:
            candidate = candidate.resolve().relative_to(Path(root).expanduser().resolve())
        except Exception:
            return True
    parts = {part.casefold() for part in candidate.parts}
    if parts & _SENSITIVE_DIRS:
        return True
    name = candidate.name.casefold()
    if name.startswith('.env') or name in {'id_rsa', 'id_ed25519'}:
        return True
    stem = candidate.stem.casefold()
    if stem in _SENSITIVE_NAME_TOKENS:
        return True
    words = set(_WORD_RE.findall(stem))
    return bool(words & _SENSITIVE_STEM_WORDS) or {'private', 'key'} <= words or stem == 'records_list'


def resolve_project_file(root: str | Path, value: str) -> Path:
    root_path = Path(root).expanduser().resolve()
    raw = str(value).strip().strip('"\'')
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root_path / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_path)
    except ValueError as exc:
        raise ValueError(f'@file 路径越界：{value}') from exc
    if not resolved.exists():
        raise FileNotFoundError(str(resolved))
    if is_sensitive_project_path(resolved, root_path):
        raise ValueError(f'@file 不允许读取敏感/内部路径：{value}')
    return resolved


def completion_data(root: str | Path) -> dict[str, list[str]]:
    root_path = Path(root).expanduser().resolve()
    files: list[str] = []
    if root_path.exists():
        stack: list[tuple[str, str]] = [(str(root_path), '')]
        while stack:
            directory, prefix = stack.pop()
            try:
                entries = list(os.scandir(directory))
            except OSError:
                continue
            for entry in entries:
                name = entry.name
                rel = f'{prefix}/{name}' if prefix else name
                try:
                    is_link = entry.is_symlink()
                except OSError:
                    continue
                if is_link:
                    try:
                        target = Path(entry.path).resolve()
                        target_rel = target.relative_to(root_path)
                        target_is_dir = target.is_dir()
                    except (OSError, ValueError):
                        continue
                    if target_is_dir:
                        continue
                    if any(part.casefold() in _SENSITIVE_DIRS for part in target_rel.parts):
                        continue
                    if _is_sensitive_completion_name(name):
                        continue
                    files.append(rel)
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if name.casefold() in _SENSITIVE_DIRS:
                        continue
                    stack.append((entry.path, rel))
                elif not _is_sensitive_completion_name(name):
                    files.append(rel)
    return {'file': sorted(files, key=str.casefold)}
