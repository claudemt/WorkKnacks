from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


PARSED_DIRNAME = 'parsed'
READ_DIRNAME = 'read'
TRANSLATIONS_DIRNAME = 'translations'
NOTES_DIRNAME = 'notes'
PARSE_MANIFEST_NAME = 'parse_manifest.json'
TRANSLATION_MANIFEST_NAME = 'translation_manifest.json'
PARSED_EN_TEX = 'parsed_en.tex'
PARSED_EN_PDF = 'parsed_en.pdf'
READ_TEX = 'read.tex'
READ_PDF = 'read.pdf'
READ_INTRO = 'intro.md'


def sha256_file(path: str | Path, block_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(block_size), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_lang(value: str) -> str:
    text = re.sub(r'[^A-Za-z0-9._-]+', '-', str(value or '').strip())
    return text.strip('-') or 'translated'


def lang_tag(value: str) -> str:
    key = str(value or '').strip()
    lowered = key.casefold()
    if lowered.startswith('zh'):
        return 'zh'
    if lowered.startswith('en'):
        return 'en'
    return _safe_lang(key)


@dataclass(frozen=True, slots=True)
class ArtifactLayout:


    source: Path

    @classmethod
    def for_source(cls, source: str | Path) -> 'ArtifactLayout':
        return cls(Path(source).expanduser().resolve())

    @property
    def folder(self) -> Path:
        return self.source.parent

    @property
    def root(self) -> Path:
        return self.folder

    @property
    def parsed_root(self) -> Path:
        return self.folder / PARSED_DIRNAME

    @property
    def translations_root(self) -> Path:
        return self.folder / TRANSLATIONS_DIRNAME

    @property
    def notes_root(self) -> Path:
        return self.folder / NOTES_DIRNAME

    @property
    def read_dir(self) -> Path:
        return self.folder / READ_DIRNAME

    @property
    def read_tex(self) -> Path:
        return self.read_dir / READ_TEX

    @property
    def read_pdf(self) -> Path:
        return self.read_dir / READ_PDF

    @property
    def read_intro(self) -> Path:
        return self.read_dir / READ_INTRO

    @property
    def read_figures(self) -> Path:
        return self.read_dir / 'figures'

    @property
    def parse_dir(self) -> Path:
        return self.parsed_root

    @property
    def parsed_tex(self) -> Path:
        return self.parse_dir / PARSED_EN_TEX

    @property
    def parsed_pdf(self) -> Path:
        return self.parse_dir / PARSED_EN_PDF

    @property
    def figures_dir(self) -> Path:
        return self.parse_dir / 'figures'

    def parsed_translation_tex(self, target_lang: str = 'zh-Hans') -> Path:
        return self.parse_dir / f'parsed_{lang_tag(target_lang)}.tex'

    def parsed_translation_pdf(self, target_lang: str = 'zh-Hans') -> Path:
        return self.parse_dir / f'parsed_{lang_tag(target_lang)}.pdf'

    def translation_path(self, target_lang: str = 'zh-Hans', suffix: str = '.md') -> Path:
        suffix = suffix if str(suffix).startswith('.') else f'.{suffix}'
        if self.source.suffix.lower() == '.pdf' and suffix.lower() in {'.tex', '.pdf'}:
            tag = lang_tag(target_lang)
            return self.parse_dir / f'parsed_{tag}{suffix}'
        return self.translations_root / f'{self._artifact_stem()}.{_safe_lang(target_lang)}{suffix}'

    def _artifact_stem(self) -> str:
        stem = self.source.stem
        kind = self.source.suffix.lower().lstrip('.')
        if not kind or kind == 'pdf' or not stem:
            return stem
        return f'{stem}_{kind}'

    def note_path(self, kind: str = 'summary') -> Path:
        kind = re.sub(r'[^A-Za-z0-9._-]+', '-', str(kind or 'summary')).strip('-') or 'summary'
        return self.notes_root / f'{self._artifact_stem()}.{kind}.md'

    def next_manual_note(self) -> Path:
        self.ensure_notes()
        for index in range(1, 10000):
            candidate = self.notes_root / f'note{index:02d}.md'
            if not candidate.exists():
                return candidate
        raise RuntimeError('notes/ 中可用的 noteXX.md 名称已耗尽')

    def ensure_parse_dir(self) -> Path:
        self.parse_dir.mkdir(parents=True, exist_ok=True)
        return self.parse_dir

    def ensure_read_dir(self) -> Path:
        self.read_dir.mkdir(parents=True, exist_ok=True)
        return self.read_dir

    def ensure_translations(self) -> Path:
        self.translations_root.mkdir(parents=True, exist_ok=True)
        return self.translations_root

    def ensure_notes(self) -> Path:
        self.notes_root.mkdir(parents=True, exist_ok=True)
        return self.notes_root


def create_manual_note(folder: str | Path, content: str = '# 笔记\n\n') -> Path:
    notes_root = Path(folder) / NOTES_DIRNAME
    notes_root.mkdir(parents=True, exist_ok=True)
    for index in range(1, 10000):
        candidate = notes_root / f'note{index:02d}.md'
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            continue
        try:
            with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            try:
                candidate.unlink()
            except OSError:
                pass
            raise
        return candidate
    raise RuntimeError('notes/ 中可用的 noteXX.md 名称已耗尽')


def artifact_relpath(folder: str | Path, path: str | Path) -> str:
    base = Path(folder).expanduser().resolve()
    target = Path(path).expanduser().resolve()
    return target.relative_to(base).as_posix()


def parse_manifest_path(parse_dir: str | Path) -> Path:
    return Path(parse_dir) / PARSE_MANIFEST_NAME


def read_parse_manifest(parse_dir: str | Path) -> dict:
    try:
        raw = parse_manifest_path(parse_dir).read_text(encoding='utf-8')
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_parse_manifest(
    parse_dir: str | Path,
    *,
    provider: str,
    entrypoint: str,
    compile_cwd: str = '.',
    source: str | Path | None = None,
    arxiv_id: str = '',
    figures_missing=(),
    extra: dict | None = None,
) -> Path:
    parse_dir = Path(parse_dir)
    source_info = None
    if source is not None:
        source_path = Path(source).expanduser().resolve()
        try:
            stat = source_path.stat()
            source_info = {
                'name': source_path.name,
                'size': stat.st_size,
                'sha256': sha256_file(source_path),
            }
        except OSError:
            source_info = None
    entry_rel = str(entrypoint or PARSED_EN_TEX).replace('\\', '/').strip('/') or PARSED_EN_TEX
    cwd_rel = str(compile_cwd or '.').replace('\\', '/').strip('/') or '.'
    payload = {
        'schema': 1,
        'provider': str(provider or ''),
        'entrypoint': entry_rel,
        'compile_cwd': cwd_rel,
        'source': source_info,
        'arxiv_id': str(arxiv_id or ''),
        'figures_missing': sorted({str(item) for item in figures_missing}),
        'created_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    if extra:
        payload.update(extra)
    path = parse_manifest_path(parse_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path


def parse_entrypoint(parse_dir: str | Path) -> Path:
    parse_dir = Path(parse_dir)
    manifest = read_parse_manifest(parse_dir)
    rel = str(manifest.get('entrypoint') or '').replace('\\', '/').strip('/')
    if rel:
        root = parse_dir.resolve()
        candidate = (root / rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            candidate = None
        if candidate is not None and candidate.is_file():
            return candidate
    candidate = parse_dir / PARSED_EN_TEX
    return candidate if candidate.is_file() else parse_dir / PARSED_EN_TEX


def _state_for_parse_dir(source_path: Path, parse_dir: Path) -> str:
    if not parse_dir.is_dir():
        return 'absent'
    manifest = read_parse_manifest(parse_dir)
    if not manifest or not parse_entrypoint(parse_dir).is_file():
        return 'absent'
    info = manifest.get('source') or {}
    expected = str(info.get('sha256') or '') if isinstance(info, dict) else ''
    if not expected or not source_path.is_file():
        return 'stale'
    try:
        actual = sha256_file(source_path)
    except OSError:
        return 'stale'
    return 'ready' if actual == expected else 'stale'


def parse_state(source: str | Path) -> str:
    layout = ArtifactLayout.for_source(source)
    source_path = Path(source).expanduser().resolve()
    return _state_for_parse_dir(source_path, layout.parsed_root)
