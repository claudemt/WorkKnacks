from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.atomic_io import atomic_write_text


BUNDLED_SKILLS_DIR = Path(__file__).resolve().parents[1] / 'skills'
BUILTIN_SKILL_NAMES = ('summarize', 'polish', 'reproduce')
_SKILL_DIR_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
_META_NAME = '.bundled.json'


@dataclass(frozen=True, slots=True)
class SkillSpec:
    name: str
    label: str
    description: str
    path: Path
    scope: str = 'global'
    allowed_tools: tuple[str, ...] = ()
    source: str = 'global'
    customized: bool = False
    content_hash: str = ''

    @property
    def directory(self) -> Path:
        return self.path.parent

    def prompt(self) -> str:
        return self.path.read_text(encoding='utf-8', errors='replace')

    def source_label(self) -> str:
        if self.source == 'bundled':
            return '内置只读'
        if self.source == 'project':
            return '项目'
        return '用户全局（已修改）' if self.customized else '用户全局'


def workknacks_global_skills_dir() -> Path:

    return Path.home() / '.workknacks' / 'skills'


def _hash_text(text: str) -> str:
    return hashlib.sha256(str(text).encode('utf-8', errors='replace')).hexdigest()


def _bundled_text(name: str) -> str | None:
    source = BUNDLED_SKILLS_DIR / name / 'SKILL.md'
    try:
        return source.read_text(encoding='utf-8')
    except OSError:
        return None


def bundled_hashes() -> dict[str, str]:
    result: dict[str, str] = {}
    for name in BUILTIN_SKILL_NAMES:
        text = _bundled_text(name)
        if text is not None:
            result[name] = _hash_text(text)
    return result


def _read_meta(skill_root: Path) -> dict:
    path = skill_root / _META_NAME
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {'version': 1, 'skills': {}}
    if not isinstance(data, dict) or not isinstance(data.get('skills'), dict):
        return {'version': 1, 'skills': {}}
    data.setdefault('version', 1)
    return data


def _write_meta(skill_root: Path, meta: dict) -> None:
    atomic_write_text(
        skill_root / _META_NAME,
        json.dumps(meta, ensure_ascii=False, indent=2),
    )


def ensure_global_skills() -> Path:

    target_root = workknacks_global_skills_dir()
    target_root.mkdir(parents=True, exist_ok=True)
    meta = _read_meta(target_root)
    records = meta.setdefault('skills', {})
    changed = False
    for name in BUILTIN_SKILL_NAMES:
        bundled = _bundled_text(name)
        target = target_root / name / 'SKILL.md'
        if not target.exists():
            if bundled is None:
                raise RuntimeError(f'发布包缺少内置 Skill：{name}')
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, bundled)
            bundled_hash = _hash_text(bundled)
            records[name] = {'hash': bundled_hash, 'version': bundled_hash[:12], 'customized': False}
            changed = True
            continue
        if bundled is None:
            continue
        try:
            current = target.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        current_hash = _hash_text(current)
        record = records.get(name)
        if not isinstance(record, dict):
            records[name] = {'hash': current_hash, 'version': '', 'customized': True}
            changed = True
            continue
        if record.get('customized'):
            continue
        bundled_hash = _hash_text(bundled)
        if current_hash != str(record.get('hash') or ''):
            record['customized'] = True
            record['hash'] = current_hash
            changed = True
            continue
        if current_hash != bundled_hash:
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, bundled)
            record['hash'] = bundled_hash
            record['version'] = bundled_hash[:12]
            record['customized'] = False
            changed = True
    if changed:
        _write_meta(target_root, meta)
    return target_root


def project_skills_dir(root: str | Path | None) -> Path:

    if not root:
        return Path()
    return Path(root).expanduser().resolve() / '.workknacks' / 'skills'


def _project_skill_dirs(root: str | Path | None) -> list[Path]:
    if not root:
        return []
    skill_root = project_skills_dir(root)
    if not skill_root.is_dir():
        return []
    try:
        return sorted(
            (
                path for path in skill_root.iterdir()
                if path.is_dir()
                and not path.is_symlink()
                and _valid_skill_name(path.name)
            ),
            key=lambda path: path.name.casefold(),
        )
    except OSError:
        return []


def list_skills(root=None, *, include_project: bool = True) -> list[SkillSpec]:

    result: list[SkillSpec] = []
    seen: set[str] = set()
    bundled = bundled_hashes()

    if include_project:
        for directory in _project_skill_dirs(root):
            spec = _load_skill(directory / 'SKILL.md', source='project', customized=False)
            if spec and spec.name.casefold() not in seen:
                seen.add(spec.name.casefold())
                result.append(spec)

    skill_root = ensure_global_skills()
    ordered_dirs: list[Path] = []
    for name in BUILTIN_SKILL_NAMES:
        ordered_dirs.append(skill_root / name)
    try:
        extras = sorted(
            (
                path for path in skill_root.iterdir()
                if path.is_dir()
                and not path.is_symlink()
                and path.name not in BUILTIN_SKILL_NAMES
                and _valid_skill_name(path.name)
            ),
            key=lambda path: path.name.casefold(),
        )
        ordered_dirs.extend(extras)
    except OSError:
        pass

    for directory in ordered_dirs:
        spec = _load_skill(directory / 'SKILL.md', source='global', customized=False)
        if not spec or spec.name.casefold() in seen:
            continue
        key = spec.name.casefold()
        if key in bundled:
            if spec.content_hash == bundled[key]:
                spec = SkillSpec(
                    name=spec.name, label=spec.label, description=spec.description,
                    path=spec.path, scope='global', allowed_tools=spec.allowed_tools,
                    source='bundled', customized=False, content_hash=spec.content_hash,
                )
            else:
                spec = SkillSpec(
                    name=spec.name, label=spec.label, description=spec.description,
                    path=spec.path, scope='global', allowed_tools=spec.allowed_tools,
                    source='global', customized=True, content_hash=spec.content_hash,
                )
        seen.add(key)
        result.append(spec)
    return result


def get_skill(name: str, root=None, *, allow_project: bool = True) -> SkillSpec | None:
    key = str(name or '').strip().casefold().lstrip('/')
    if not key:
        return None
    return next(
        (spec for spec in list_skills(root, include_project=allow_project) if spec.name.casefold() == key),
        None,
    )


def skill_names(root=None) -> list[str]:
    return [spec.name for spec in list_skills(root)]


def _valid_skill_name(name: str) -> bool:
    return bool(_SKILL_DIR_RE.fullmatch(str(name or ''))) and not str(name).startswith('.')


def _load_skill(path: Path, *, source: str = 'global', customized: bool = False) -> SkillSpec | None:
    if path.is_symlink() or not path.is_file() or not _valid_skill_name(path.parent.name):
        return None
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    name = path.parent.name
    meta, body = _frontmatter(text)
    label = str(meta.get('name') or name).strip() or name
    description = str(meta.get('description') or _first_paragraph(body) or name).strip()
    allowed_raw = str(meta.get('allowed-tools') or '').strip()
    allowed = tuple(piece for piece in re.split(r'[\s,]+', allowed_raw) if piece)
    return SkillSpec(
        name=name, label=label, description=description, path=path,
        scope='project' if source == 'project' else 'global',
        allowed_tools=allowed, source=source, customized=customized,
        content_hash=_hash_text(text),
    )


def _frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith('---'):
        return {}, text
    lines = text.splitlines()
    try:
        end = lines.index('---', 1)
    except ValueError:
        return {}, text
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        meta[key.strip()] = value.strip().strip('"\'')
    return meta, '\n'.join(lines[end + 1:])


def _first_paragraph(text: str) -> str:
    for chunk in re.split(r'\n\s*\n', str(text or '').strip()):
        cleaned = ' '.join(line.strip('# ').strip() for line in chunk.splitlines() if line.strip())
        if cleaned:
            return cleaned[:300]
    return ''
