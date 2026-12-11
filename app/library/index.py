from __future__ import annotations

import json
import os
import re
import threading
from copy import deepcopy
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from threading import RLock

from .entry import LibraryEntry, normalize_arxiv, normalize_doi
from .rename import DEFAULT_RENAME_TEMPLATE
from app.core.atomic_io import atomic_write_bytes, atomic_write_text, file_lock
from app.core.project_paths import ProjectPaths
from app.core.runtime import now_stamp


INDEX_VERSION = 3

_SHARED_LOCKS: dict[str, RLock] = {}
_SHARED_LOCKS_GUARD = threading.Lock()


def _shared_lock(path: str | os.PathLike[str]) -> RLock:
    key = os.path.normcase(os.path.abspath(os.fspath(path)))
    with _SHARED_LOCKS_GUARD:
        lock = _SHARED_LOCKS.get(key)
        if lock is None:
            lock = RLock()
            _SHARED_LOCKS[key] = lock
        return lock


class IndexSchemaError(RuntimeError):

    def __init__(self, message: str, path: str | os.PathLike[str] = '', *, backup: str = ''):
        super().__init__(message)
        self.path = str(path) if path else ''
        self.backup = backup


class LibraryIndex:


    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).expanduser().resolve()
        self.paths = ProjectPaths.for_root(self.root)
        self.internal_dir = self.paths.state
        self.path = self.paths.index
        self._lock = _shared_lock(self.path)
        self.data = self._load()
        self._baseline = deepcopy(self.data)
        self._quarantine_note = ''

    @staticmethod
    def _new() -> dict:
        return {
            'version': INDEX_VERSION,
            'renameTemplate': DEFAULT_RENAME_TEMPLATE,
            'mappings': {},
            'entries': {},
            'updatedAt': now_stamp(),
        }

    def _load(self) -> dict:
        if not self.path.exists():
            return self._new()
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):

            return self._new()
        if not isinstance(data, dict) or int(data.get('version') or 0) != INDEX_VERSION:
            return self._new()
        fresh = self._new()
        fresh.update(data)
        fresh.setdefault('mappings', {})
        fresh.setdefault('entries', {})
        fresh.setdefault('renameTemplate', DEFAULT_RENAME_TEMPLATE)
        return fresh

    def reload(self) -> 'LibraryIndex':
        with self._lock:
            self.data = self._load()
            self._baseline = deepcopy(self.data)
        return self

    def _probe_disk(self) -> tuple[dict | None, bytes | None, str]:
        if not self.path.exists():
            return {}, None, 'missing'
        try:
            raw = self.path.read_bytes()
        except OSError:
            return None, None, 'unreadable'
        try:
            data = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return None, raw, 'corrupt'
        if not isinstance(data, dict):
            return None, raw, 'corrupt'
        try:
            version = int(data.get('version') or 0)
        except (TypeError, ValueError):
            return None, raw, 'corrupt'
        if version > INDEX_VERSION:
            return None, raw, 'future'
        if version != INDEX_VERSION:
            return None, raw, 'legacy'
        return data, raw, 'ok'

    def _quarantine(self, raw: bytes) -> str:
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        target = self.paths.backups / f'index.corrupt-{stamp}.json'
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            return str(target)
        except OSError:
            return ''

    def _diff_section(self, section: str) -> tuple[dict, list[str]]:
        base = self._baseline.get(section)
        base = base if isinstance(base, dict) else {}
        current = self.data.get(section)
        current = current if isinstance(current, dict) else {}
        changed = {key: deepcopy(value) for key, value in current.items() if base.get(key) != value}
        removed = [key for key in base if key not in current]
        return changed, removed

    def _merged_with_disk(self, disk: dict | None) -> dict:
        merged = deepcopy(disk) if isinstance(disk, dict) else self._new()
        for section in ('entries', 'mappings'):
            target = merged.get(section)
            if not isinstance(target, dict):
                target = {}
                merged[section] = target
            changed, removed = self._diff_section(section)
            target.update(changed)
            for key in removed:
                target.pop(key, None)
        if self.data.get('renameTemplate') != self._baseline.get('renameTemplate'):
            merged['renameTemplate'] = self.data.get('renameTemplate')
        for key, value in self.data.items():
            if key in ('entries', 'mappings', 'version', 'updatedAt', 'renameTemplate'):
                continue
            if self._baseline.get(key) != value:
                merged[key] = deepcopy(value)
        merged['version'] = INDEX_VERSION
        merged['updatedAt'] = now_stamp()
        merged.setdefault('renameTemplate', DEFAULT_RENAME_TEMPLATE)
        return merged

    def save(self) -> None:
        with self._lock, file_lock(self.path):
            disk, raw, state = self._probe_disk()
            if state == 'future':
                raise IndexSchemaError(
                    f'文献索引由更高版本创建，当前版本拒绝改写：{self.path}', self.path,
                )
            if state == 'unreadable':
                raise IndexSchemaError(f'无法读取文献索引，拒绝覆盖：{self.path}', self.path)
            if state in ('corrupt', 'legacy') and raw is not None:
                backup = self._quarantine(raw)
                if raw is not None:
                    try:
                        atomic_write_bytes(self.path.with_suffix('.json.bak'), raw)
                    except OSError:
                        pass
                if state == 'legacy':
                    disk = None
                self._quarantine_note = backup
            merged = self._merged_with_disk(disk)
            self.internal_dir.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=False)
            if state == 'ok' and self.path.exists():
                try:
                    atomic_write_bytes(self.path.with_suffix('.json.bak'), self.path.read_bytes())
                except OSError:
                    pass
            atomic_write_text(self.path, payload)
            self.data = merged
            self._baseline = deepcopy(merged)

    @property
    def rename_template(self) -> str:
        return str(self.data.get('renameTemplate') or DEFAULT_RENAME_TEMPLATE)

    @rename_template.setter
    def rename_template(self, template: str) -> None:
        self.data['renameTemplate'] = str(template or DEFAULT_RENAME_TEMPLATE)
        self.save()

    def entries(self) -> list[LibraryEntry]:
        result = []
        for raw in self.data.get('entries', {}).values():
            try:
                result.append(LibraryEntry.from_dict(raw))
            except Exception:
                continue
        return result

    def get(self, entry_id: str) -> LibraryEntry | None:
        raw = self.data.get('entries', {}).get(entry_id)
        return LibraryEntry.from_dict(raw) if isinstance(raw, dict) else None

    def upsert(self, entry: LibraryEntry, save: bool = True) -> LibraryEntry:
        entry.touch()
        self.data.setdefault('entries', {})[entry.id] = entry.to_dict()
        if save:
            self.save()
        return entry

    def remove(self, entry_id: str, save: bool = True) -> None:
        self.data.setdefault('entries', {}).pop(entry_id, None)
        mappings = self.data.setdefault('mappings', {})
        for key in [k for k, value in mappings.items() if value.get('entryId') == entry_id]:
            mappings.pop(key, None)
        if save:
            self.save()

    def record_mapping(
        self,
        relative_pdf: str,
        *,
        entry: LibraryEntry,
        original_name: str,
        folder: str,
        status: str = 'organized',
        save: bool = True,
    ) -> None:
        key = Path(relative_pdf).as_posix()
        self.data.setdefault('mappings', {})[key] = {
            'status': status,
            'entryId': entry.id,
            'originalName': original_name,
            'folder': folder,
            'movedAt': now_stamp(),
        }
        if save:
            self.save()

    def mark_failed(self, relative_pdf: str, message: str = '') -> None:
        key = Path(relative_pdf).as_posix()
        self.data.setdefault('mappings', {})[key] = {
            'status': 'failed',
            'entryId': '',
            'originalName': Path(relative_pdf).name,
            'folder': '',
            'movedAt': now_stamp(),
            'message': message,
        }
        self.save()

    def mapping_for(self, path: str | os.PathLike[str]) -> dict | None:
        p = Path(path)
        if p.is_absolute():
            try:
                key = p.resolve().relative_to(self.root).as_posix()
            except ValueError:
                return None
        else:
            key = p.as_posix()
        direct = self.data.get('mappings', {}).get(key)
        return deepcopy(direct) if direct else None

    def entry_for_path(self, path: str | os.PathLike[str]) -> LibraryEntry | None:
        mapping = self.mapping_for(path)
        if mapping and mapping.get('entryId'):
            return self.get(str(mapping['entryId']))
        p = Path(path)
        if p.is_absolute():
            try:
                rel = p.resolve().relative_to(self.root).as_posix()
            except (OSError, ValueError):
                return None
        else:
            rel = p.as_posix()
        rel = rel.strip('/')
        if not rel or rel == '.':
            return None
        entries = self.entries()
        for entry in entries:
            for value in _entry_relative_paths(entry):
                candidate = (Path(entry.folder) / value).as_posix() if entry.folder else Path(value).as_posix()
                if candidate == rel:
                    return entry
        name = Path(rel).name.casefold()
        matches = []
        for entry in entries:
            for value in _entry_relative_paths(entry):
                if value and Path(value).name.casefold() == name:
                    matches.append(entry)
                    break
        return matches[0] if len(matches) == 1 else None

    def remap_folder_prefix(self, old_relative: str, new_relative: str, save: bool = True) -> int:

        old = Path(old_relative).as_posix().strip('/')
        new = Path(new_relative).as_posix().strip('/')
        if not old or not new:
            return 0
        entries = self.data.setdefault('entries', {})
        mappings = self.data.setdefault('mappings', {})

        entry_plan: dict[str, str] = {}
        for entry_id, raw in entries.items():
            folder = Path(str(raw.get('folder') or '')).as_posix().strip('/')
            if folder == old or folder.startswith(old + '/'):
                suffix = folder[len(old):].lstrip('/')
                entry_plan[entry_id] = new + (('/' + suffix) if suffix else '')
        planned_folders: dict[str, str] = {folder.casefold(): entry_id for entry_id, folder in entry_plan.items()}
        for entry_id, raw in entries.items():
            if entry_id in entry_plan:
                continue
            folder = Path(str(raw.get('folder') or '')).as_posix().strip('/')
            owner = planned_folders.get(folder.casefold())
            if owner is not None and owner != entry_id:
                raise ValueError(
                    f'无法重映射目录「{old}」→「{new}」：目标目录已被条目 {entry_id} 占用。'
                )

        mapping_plan: dict[str, tuple[str, dict]] = {}
        for key, mapping in mappings.items():
            rel = Path(key).as_posix().strip('/')
            if rel == old or rel.startswith(old + '/'):
                suffix = rel[len(old):].lstrip('/')
                new_key = new + (('/' + suffix) if suffix else '')
                mapping_plan[key] = (new_key, mapping)
        moving_keys = set(mapping_plan)
        for key, (new_key, mapping) in mapping_plan.items():
            existing = mappings.get(new_key)
            if existing is not None and new_key not in moving_keys:
                if existing.get('entryId') != mapping.get('entryId'):
                    raise ValueError(
                        f'无法重映射目录「{old}」→「{new}」：索引记录 {new_key} 已被其他条目占用。'
                    )
            if existing is not None and new_key in moving_keys and new_key != key:
                other = mapping_plan[new_key][1]
                if other.get('entryId') != mapping.get('entryId'):
                    raise ValueError(
                        f'无法重映射目录「{old}」→「{new}」：多个条目会落到同一记录 {new_key}。'
                    )

        changed = 0
        for entry_id, new_folder in entry_plan.items():
            entries[entry_id]['folder'] = new_folder
            changed += 1
        moved: dict[str, dict] = {}
        for key, (new_key, mapping) in mapping_plan.items():
            mappings.pop(key, None)
            mapping['folder'] = str(mapping.get('folder') or '')
            folder = Path(mapping['folder']).as_posix().strip('/')
            if folder == old or folder.startswith(old + '/'):
                fsuffix = folder[len(old):].lstrip('/')
                mapping['folder'] = new + (('/' + fsuffix) if fsuffix else '')
            moved[new_key] = mapping
        mappings.update(moved)
        if changed or moved:
            if save:
                self.save()
        return changed

    def remove_folder_prefix(self, relative: str, save: bool = True) -> int:

        prefix = Path(relative).as_posix().strip('/')
        if not prefix:
            return 0
        entries = self.data.setdefault('entries', {})
        removed_ids = []
        for entry_id, raw in list(entries.items()):
            folder = Path(str(raw.get('folder') or '')).as_posix().strip('/')
            if folder == prefix or folder.startswith(prefix + '/'):
                removed_ids.append(entry_id)
                entries.pop(entry_id, None)
        mappings = self.data.setdefault('mappings', {})
        removed_mappings = 0
        for key, mapping in list(mappings.items()):
            rel = Path(key).as_posix().strip('/')
            if rel == prefix or rel.startswith(prefix + '/') or mapping.get('entryId') in removed_ids:
                mappings.pop(key, None)
                removed_mappings += 1
        if (removed_ids or removed_mappings) and save:
            self.save()
        return len(removed_ids)

    def find_duplicate(self, candidate: LibraryEntry, threshold: float = 0.92) -> tuple[LibraryEntry | None, str, float]:
        doi = normalize_doi(candidate.doi)
        arxiv = normalize_arxiv(candidate.arxiv_id)
        normalized_title = _norm_title(candidate.title)
        best: tuple[LibraryEntry | None, str, float] = (None, '', 0.0)
        for existing in self.entries():
            if doi and normalize_doi(existing.doi) == doi:
                return existing, 'doi', 1.0
            if arxiv and normalize_arxiv(existing.arxiv_id) == arxiv:
                return existing, 'arxiv', 1.0
            if normalized_title and existing.title:
                score = SequenceMatcher(None, normalized_title, _norm_title(existing.title)).ratio()
                if score > best[2]:
                    best = (existing, 'title', score)
        if best[0] is None or best[2] < threshold:
            return None, '', best[2]
        if _same_work_evidence(candidate, best[0]):
            return best
        return None, 'ambiguous', best[2]

    def search(self, query: str) -> list[LibraryEntry]:
        q = str(query or '').strip().casefold()
        if not q:
            return self.entries()
        scored: list[tuple[int, LibraryEntry]] = []
        for entry in self.entries():
            haystacks = [
                entry.title,
                entry.publication_title,
                entry.doi,
                entry.arxiv_id,
                ' '.join(c.display() for c in entry.creators),
                ' '.join(entry.tags),
                ' '.join(entry.keywords),
            ]
            score = sum(1 for value in haystacks if q in str(value).casefold())
            if score:
                scored.append((score, entry))
        return [entry for _, entry in sorted(scored, key=lambda item: (-item[0], item[1].title.casefold()))]

    def self_heal(self) -> int:

        changed = 0
        for rel, mapping in self.data.get('mappings', {}).items():
            if mapping.get('status') not in {'organized', 'supplement'}:
                continue
            if not (self.root / rel).exists():
                mapping['status'] = 'missing'
                mapping['message'] = '文件已被外部移动或删除'
                changed += 1
        if changed:
            self.save()
        return changed


def _norm_title(value: str) -> str:
    return ' '.join(''.join(ch.lower() if ch.isalnum() else ' ' for ch in str(value)).split())


def _entry_relative_paths(entry: LibraryEntry) -> list[str]:
    values: list[str] = []
    for value in entry.files.values():
        if isinstance(value, str) and value:
            values.append(value)
        elif isinstance(value, list):
            values.extend(str(item) for item in value if item)
    values.extend(item.path for item in entry.attachments if item.path)
    return values


def _creator_families(entry: LibraryEntry) -> set[str]:
    return {
        (creator.family or creator.given).strip().casefold()
        for creator in entry.creators
        if (creator.family or creator.given).strip()
    }


def _year_value(value) -> int | None:
    match = re.search(r'(?:19|20)\d{2}', str(value or ''))
    return int(match.group()) if match else None


def _same_work_evidence(left: LibraryEntry, right: LibraryEntry) -> bool:
    families_left = _creator_families(left)
    families_right = _creator_families(right)
    if families_left and families_right:
        if families_left & families_right:
            return True
        return False
    year_left, year_right = _year_value(left.year), _year_value(right.year)
    if year_left and year_right and abs(year_left - year_right) <= 1:
        return True
    return False
