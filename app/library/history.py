from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path

from app.core.atomic_io import atomic_write_text
from app.core.config import config
from app.core.path_policy import ProjectPathError, ProjectPathPolicy
from app.core.project_paths import ProjectPaths
from app.library.pdf_safety import ensure_pdf_openable


SNAPSHOT_SCHEMA = 2
HISTORY_KEEP_ENTRIES = 20
HISTORY_MAX_BYTES = 256 * 1024 * 1024

_GLOBAL_LOCK = threading.RLock()
_group_stacks: dict[str, list[str]] = {}
_group_seqs: dict[str, int] = {}


def _rel_parts(rel: str) -> list[str]:
    return rel.split('/')


def _is_state_record(rec: dict) -> bool:
    rtype = rec.get('record_type')
    if rtype == 'state_index':
        return True
    return rtype is None and rec.get('rel') == 'index.json'


def _is_user_record(rec: dict) -> bool:
    return isinstance(rec, dict) and not _is_state_record(rec)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_sha256(root: Path) -> str:
    entries: list[tuple[str, str, str]] = []
    for path in root.rglob('*'):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            entries.append((rel, 'link', ''))
        elif path.is_dir():
            entries.append((rel, 'dir', ''))
        elif path.is_file():
            entries.append((rel, 'file', _sha256_file(path)))
    digest = hashlib.sha256()
    for rel, kind, value in sorted(entries):
        digest.update(f'{kind}\0{rel}\0{value}\n'.encode('utf-8', errors='replace'))
    return digest.hexdigest()


def _path_state(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.exists():
            return {'kind': 'missing'}
        if path.is_dir():
            return {'kind': 'dir', 'sha256': _tree_sha256(path)}
        if path.is_file():
            return {'kind': 'file', 'sha256': _sha256_file(path)}
    except OSError:
        return {'kind': 'unreadable'}
    return {'kind': 'missing'}


def _state_matches(current: dict, expected: dict | None) -> bool:
    if not isinstance(expected, dict):
        return False
    if current.get('kind') != expected.get('kind'):
        return False
    expected_sha = expected.get('sha256')
    if expected_sha and current.get('sha256') != expected_sha:
        return False
    return True


def _copy_into(snap_dir: Path, src: Path, rel: str, records: list) -> dict:
    existed = src.exists() or src.is_symlink()
    is_dir = src.is_dir() and not src.is_symlink()
    rec = {
        'rel': rel,
        'record_type': 'user_file',
        'op': 'modify' if existed else 'create',
        'existed': existed,
        'is_dir': is_dir,
        'before_sha256': None,
        'backup': None,
    }
    if existed:
        dst = snap_dir / 'files' / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if is_dir:
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        rec['backup'] = f'files/{rel}'
        rec['before_sha256'] = _tree_sha256(dst) if is_dir else _sha256_file(dst)
    records.append(rec)
    return rec


def _remove_path(p: Path) -> None:
    if p.is_symlink():
        p.unlink(missing_ok=True)
    elif p.is_dir():
        shutil.rmtree(p)
    else:
        p.unlink(missing_ok=True)


class HistoryStore:

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).expanduser().resolve()
        self.policy = ProjectPathPolicy.for_root(self.root)
        self.paths = ProjectPaths.for_root(self.root)
        self.dir = self.paths.history
        self.manifest_path = self.dir / 'history.json'
        self._lock = _GLOBAL_LOCK
        self._group_key = os.path.normcase(str(self.root))
        self._entries = self._load_manifest()
        try:
            self._prune_locked()
        except OSError:
            pass

    @staticmethod
    def enabled() -> bool:
        return config.get_int('REALTIME_BACKUP', 1) == 1

    def _load_manifest(self) -> list:
        if not self.manifest_path.exists():
            return []
        try:
            data = json.loads(self.manifest_path.read_text(encoding='utf-8'))
            entries = data.get('entries', [])
            return entries if isinstance(entries, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_manifest(self, entries: list) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self.manifest_path,
            json.dumps({'entries': entries}, ensure_ascii=False, indent=2),
        )

    def _refresh_entries(self) -> None:
        self._entries = self._load_manifest()

    @staticmethod
    def _valid_snap_name(name: str) -> bool:
        return bool(name) and name not in ('.', '..') and '/' not in name and '\\' not in name

    def _snapshot_size(self, entry: dict) -> int:
        name = str(entry.get('dir') or '')
        if not self._valid_snap_name(name):
            return 0
        snap_dir = self.dir / name
        if not snap_dir.is_dir():
            return 0
        total = 0
        for path in snap_dir.rglob('*'):
            try:
                if path.is_file() and not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                continue
        return total

    def _drop_orphan_snapshots(self, referenced: set[str]) -> None:
        if not self.dir.is_dir():
            return
        try:
            children = list(self.dir.iterdir())
        except OSError:
            return
        for child in children:
            if not child.name.startswith('snap-') or child.name in referenced:
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)

    def _prune_locked(self) -> None:
        entries = list(self._entries or [])
        if not self.dir.is_dir():
            return
        if not entries:
            self._drop_orphan_snapshots(set())
            return
        groups: dict[str, list[int]] = {}
        order: list[str] = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            key = repr(self._entry_gid(entry))
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(index)
        protected = set()
        if isinstance(entries[-1], dict):
            protected.add(repr(self._entry_gid(entries[-1])))
        active_gid = self._current_group()
        if active_gid is not None:
            protected.add(repr(active_gid))
        sizes = {index: self._snapshot_size(entry) for index, entry in enumerate(entries) if isinstance(entry, dict)}
        keep_indices: set[int] = {
            index for index, entry in enumerate(entries) if not isinstance(entry, dict)
        }
        kept_bytes = 0
        kept_any = False
        for key in reversed(order):
            indices = groups[key]
            group_size = sum(sizes.get(index, 0) for index in indices)
            fits = (len(keep_indices) + len(indices) <= HISTORY_KEEP_ENTRIES
                    and kept_bytes + group_size <= HISTORY_MAX_BYTES)
            keep = key in protected or fits or not kept_any
            if keep:
                keep_indices.update(indices)
                kept_bytes += group_size
                kept_any = True
        dropped = [entry for index, entry in enumerate(entries)
                   if isinstance(entry, dict) and index not in keep_indices]
        kept = [entry for index, entry in enumerate(entries)
                if not isinstance(entry, dict) or index in keep_indices]
        referenced = {str(e.get('dir') or '') for e in kept if isinstance(e, dict)}
        if dropped:
            for entry in dropped:
                name = str(entry.get('dir') or '')
                if not self._valid_snap_name(name) or name in referenced:
                    continue
                target = self.dir / name
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target, ignore_errors=True)
            self._entries = kept
            self._save_manifest(kept)
        self._drop_orphan_snapshots(referenced)

    def can_undo(self) -> bool:
        with self._lock:
            self._refresh_entries()
            return bool(self._entries)

    def describe_top(self) -> str:
        with self._lock:
            self._refresh_entries()
            if not self._entries:
                return ''
            e = self._entries[-1]
            paths = e.get('paths') or []
            if not paths:
                return f'撤回一步（{e.get("time", "")}）'
            label = '，'.join(str(p.get('rel', p)) for p in paths[:4] if _is_user_record(p)) if paths else ''
            if not label:
                return f'撤回一步（{e.get("time", "")}）'
            return label + ('…' if len(paths) > 4 else '')

    def clear(self) -> None:
        with self._lock:
            if self.dir.exists():
                for item in self.dir.iterdir():
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
            self._entries = []

    def begin_group(self, group_id: str | None = None) -> None:
        with self._lock:
            if group_id is None:
                seq = _group_seqs.get(self._group_key, 0) + 1
                _group_seqs[self._group_key] = seq
                gid = f'g{seq}'
            else:
                gid = str(group_id)
            _group_stacks.setdefault(self._group_key, []).append(gid)

    def end_group(self, group_id: str | None = None) -> None:
        with self._lock:
            stack = _group_stacks.get(self._group_key)
            if not stack:
                return
            if group_id is not None and stack[-1] != str(group_id):
                return
            stack.pop()
            if not stack:
                _group_stacks.pop(self._group_key, None)
                try:
                    self._refresh_entries()
                    self._prune_locked()
                except OSError:
                    pass

    def _current_group(self) -> str | None:
        stack = _group_stacks.get(self._group_key)
        return stack[-1] if stack else None

    @staticmethod
    def _entry_gid(entry: dict) -> object:
        return entry.get('group_id', entry.get('seq'))

    def _resolve_affected(self, affected) -> list[str]:
        rels: list[str] = []
        for a in affected or []:
            if not a:
                continue
            try:
                target = self.policy.resolve_read(a)
            except (ProjectPathError, OSError):
                continue
            try:
                rel = target.relative_to(self.root).as_posix()
            except ValueError:
                continue
            if rel.startswith('.workknacks') or any(x.startswith('.') for x in _rel_parts(rel)):
                continue
            rels.append(rel)
        rels = sorted(set(rels), key=lambda r: (r.count('/'), r))
        out: list[str] = []
        for rel in rels:
            if any(rel.startswith(other + '/') for other in out):
                continue
            out.append(rel)
        return out

    def before_mutation(self, affected=None, index=None, *, group_id: str | None = None) -> dict | None:
        if not self.enabled():
            return None
        with self._lock:
            self._refresh_entries()
            is_baseline = not self._entries
            seq = max((int(e.get('seq') or 0) for e in self._entries if isinstance(e, dict)), default=0) + 1
            snap_id = f'snap-{seq:04d}'
            snap_dir = self.dir / snap_id
            snap_dir.mkdir(parents=True, exist_ok=True)

            records: list[dict] = []
            for rel in self._resolve_affected(affected):
                _copy_into(snap_dir, self.root / rel, rel, records)

            index_path = self.paths.index
            idx_rec = {
                'rel': 'index.json',
                'record_type': 'state_index',
                'op': 'modify' if index_path.exists() else 'create',
                'existed': index_path.exists(),
                'is_dir': False,
                'before_sha256': None,
                'backup': None,
            }
            if index_path.exists():
                shutil.copy2(index_path, snap_dir / 'index.json')
                idx_rec['backup'] = 'index.json'
                idx_rec['before_sha256'] = _sha256_file(snap_dir / 'index.json')
            records.append(idx_rec)

            atomic_write_text(
                snap_dir / 'manifest.json',
                json.dumps(records, ensure_ascii=False, indent=2),
            )

            gid = group_id if group_id is not None else self._current_group()
            entry = {
                'seq': seq,
                'schema': SNAPSHOT_SCHEMA,
                'baseline': is_baseline,
                'time': datetime.now().isoformat(timespec='seconds'),
                'paths': records,
                'dir': snap_id,
                'group_id': gid if gid is not None else seq,
            }
            self._entries.append(entry)
            self._save_manifest(self._entries)
            return entry

    def after_mutation(self, entry: dict | None) -> None:
        if not entry or not self.enabled():
            return
        with self._lock:
            self._refresh_entries()
            current = next(
                (e for e in self._entries if isinstance(e, dict) and e.get('seq') == entry.get('seq')),
                None,
            )
            if current is None:
                return
            for rec in current.get('paths') or []:
                if not isinstance(rec, dict) or not _is_user_record(rec):
                    continue
                rel_raw = rec.get('rel')
                if not isinstance(rel_raw, str) or not rel_raw:
                    continue
                try:
                    rel = self.policy.validate_manifest_path(rel_raw)
                except ProjectPathError:
                    continue
                rec['post'] = _path_state(self.root / rel)
            current['finalized'] = True
            snap_dir = self.dir / str(current.get('dir') or '')
            if snap_dir.is_dir():
                atomic_write_text(
                    snap_dir / 'manifest.json',
                    json.dumps(current.get('paths') or [], ensure_ascii=False, indent=2),
                )
            self._save_manifest(self._entries)

    def _entry_snap_dir(self, entry: dict) -> Path:
        name = str(entry.get('dir') or '')
        if not name or name in ('.', '..') or '/' in name or '\\' in name:
            raise RuntimeError(f'历史记录快照目录名非法：{name!r}，已停止撤回（未做任何修改）')
        snap_dir = self.dir / name
        if not snap_dir.is_dir():
            raise RuntimeError(f'历史快照 {name} 缺失，已停止撤回（未做任何修改）')
        return snap_dir

    @staticmethod
    def _load_records(snap_dir: Path) -> list:
        man = snap_dir / 'manifest.json'
        if not man.is_file():
            raise RuntimeError(f'历史快照 {snap_dir.name} 缺少 manifest，已停止撤回（未做任何修改）')
        try:
            records = json.loads(man.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f'历史快照 {snap_dir.name} 的 manifest 已损坏，已停止撤回（未做任何修改）') from exc
        if not isinstance(records, list):
            raise RuntimeError(f'历史快照 {snap_dir.name} 的 manifest 格式非法，已停止撤回（未做任何修改）')
        return records

    def _build_undo_plan(self, entry: dict) -> list[dict]:
        snap_dir = self._entry_snap_dir(entry)
        records = self._load_records(snap_dir)
        legacy = entry.get('schema') != SNAPSHOT_SCHEMA
        finalized = bool(entry.get('finalized')) and not legacy
        plan: list[dict] = []
        conflicts: list[str] = []

        for rec in records:
            if not isinstance(rec, dict):
                raise RuntimeError('历史清单记录格式非法，已停止撤回（未做任何修改）')
            rel_raw = rec.get('rel')
            if not isinstance(rel_raw, str) or not rel_raw:
                raise RuntimeError('历史清单记录缺少路径，已停止撤回（未做任何修改）')
            if _is_state_record(rec):
                existed = bool(rec.get('existed'))
                if existed and not (snap_dir / 'index.json').is_file():
                    if legacy:
                        continue
                    raise RuntimeError('历史快照缺少 index.json 备份，已停止撤回（未做任何修改）')
                plan.append({'action': 'index', 'existed': existed, 'snap_dir': snap_dir})
                continue
            try:
                rel = self.policy.validate_manifest_path(rel_raw)
            except ProjectPathError as exc:
                raise RuntimeError(f'历史清单包含越界路径 {rel_raw!r}，已停止撤回（未做任何修改）') from exc

            target = self.root / rel
            existed = bool(rec.get('existed'))
            is_dir = bool(rec.get('is_dir'))
            backup = snap_dir / 'files' / Path(rel)

            if legacy and not existed:
                continue

            if existed:
                if not (backup.exists() or backup.is_symlink()):
                    if legacy:
                        continue
                    raise RuntimeError(f'历史快照缺少备份「{rel}」，已停止撤回（未做任何修改）')
                if is_dir and not backup.is_dir():
                    raise RuntimeError(f'历史备份与记录类型不一致「{rel}」，已停止撤回（未做任何修改）')
                if not is_dir and not backup.is_file():
                    raise RuntimeError(f'历史备份与记录类型不一致「{rel}」，已停止撤回（未做任何修改）')
                expected = rec.get('before_sha256')
                actual = _tree_sha256(backup) if is_dir else _sha256_file(backup)
                if expected and actual != expected:
                    raise RuntimeError(f'历史备份内容校验失败「{rel}」，已停止撤回（未做任何修改）')
                if not is_dir and rel.lower().endswith('.pdf'):
                    try:
                        ensure_pdf_openable(backup, label=f'历史备份「{Path(rel).name}」')
                    except RuntimeError as exc:
                        raise RuntimeError(f'{exc}，已停止撤回（未做任何修改）') from exc
                action: str | None = 'restore_dir' if is_dir else 'restore_file'
            else:
                action = 'remove_created'

            if finalized:
                state = _path_state(target)
                post = rec.get('post')
                if state.get('kind') == 'missing':
                    action = ('restore_dir' if is_dir else 'restore_file') if existed else None
                elif existed:
                    before = {'kind': 'dir' if is_dir else 'file', 'sha256': rec.get('before_sha256')}
                    if _state_matches(state, before):
                        action = None
                    elif _state_matches(state, post):
                        action = 'restore_dir' if is_dir else 'restore_file'
                    else:
                        conflicts.append(rel)
                        continue
                else:
                    if _state_matches(state, post):
                        action = 'remove_created'
                    else:
                        conflicts.append(rel)
                        continue

            if action:
                plan.append({'action': action, 'rel': rel, 'target': target, 'backup': backup})

        if conflicts:
            raise RuntimeError(
                '撤回冲突：以下路径在快照后被再次修改，已停止撤回（未做任何修改）：\n'
                + '\n'.join(conflicts)
            )
        return plan

    def _apply_plan(self, entry: dict, plan: list[dict]) -> None:
        for action in plan:
            act = action['action']
            if act in ('restore_file', 'restore_dir'):
                target = action['target']
                backup = action['backup']
                if target.exists() or target.is_symlink():
                    _remove_path(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                if act == 'restore_dir':
                    shutil.copytree(backup, target)
                else:
                    shutil.copy2(backup, target)
            elif act == 'remove_created':
                target = action['target']
                if target.exists() or target.is_symlink():
                    _remove_path(target)
            elif act == 'index':
                idx_target = self.paths.index
                if action['existed']:
                    idx_target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = idx_target.with_suffix('.json.tmp')
                    shutil.copy2(action['snap_dir'] / 'index.json', tmp)
                    os.replace(tmp, idx_target)
                else:
                    _remove_path(idx_target)
                    _remove_path(idx_target.with_suffix('.json.bak'))

    def undo(self, index=None) -> str | None:
        with self._lock:
            self._refresh_entries()
            if not self._entries:
                return None
            gid = self._entry_gid(self._entries[-1])
            undone: list[dict] = []
            while self._entries and self._entry_gid(self._entries[-1]) == gid:
                undone.append(self._entries.pop())
            try:
                plans = [(entry, self._build_undo_plan(entry)) for entry in undone]
            except Exception:
                self._entries = self._load_manifest()
                raise
            for entry, plan in plans:
                self._apply_plan(entry, plan)
                shutil.rmtree(self.dir / str(entry.get('dir') or ''), ignore_errors=True)
            self._save_manifest(self._entries)

        if index is not None:
            try:
                index.reload()
            except Exception:
                pass

        labels: list[str] = []
        for entry in undone:
            paths = entry.get('paths') or []
            label = '，'.join([str(p.get('rel')) for p in paths if _is_user_record(p)][:4])
            if label:
                labels.append(label)
        if len(undone) > 1:
            return f'已撤回批量 {len(undone)} 步（{labels[0]}{"…" if len(labels) > 1 else ""}）'
        return f'已撤回 {labels[0]}'.strip() if labels else '已撤回一步'
