from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Iterator

from app.core.atomic_io import atomic_write_bytes, atomic_write_text, file_lock
from app.core.path_policy import ProjectPathError, ProjectPathPolicy
from app.core.project_paths import ProjectPaths
from app.library.artifacts import ArtifactLayout
from app.library.operations import parsed_latex_path
from app.library.preamble import ensure_project_preamble

from .backends import BackendSpec, get_backend, resolve_backend_name
from .config import AgentConfig
from .mentions import ParsedMentions, is_sensitive_project_path, parse_mentions, resolve_project_file
from .session import SessionStore
from .skills import SkillSpec, get_skill, list_skills


TEXT_EXTENSIONS = {
    '.md', '.markdown', '.txt', '.tex', '.csv', '.json', '.yaml', '.yml',
    '.toml', '.ini', '.cfg', '.py', '.js', '.ts', '.tsx', '.jsx', '.html',
    '.css', '.xml', '.rst', '.srt', '.vtt', '.bib', '.sql', '.sh',
    '.ps1', '.bat', '.cmd', '.java', '.c', '.h', '.cpp', '.hpp', '.go', '.rs',
}
IGNORE_PARTS = {'.workknacks', '.git', '.claude', '.ssh', '.aws', '__pycache__', '.pytest_cache', 'node_modules'}
MAX_SHADOW_TEXT_BYTES = 8 * 1024 * 1024
TITLE_RE = re.compile(r'\[WORKKNACKS_TITLE\](.*?)\[/WORKKNACKS_TITLE\]', re.I | re.S)
_RUN_LOCK_GUARD = threading.Lock()
_RUN_LOCKS: dict[str, threading.RLock] = {}

BACKUP_SCHEMA = 2
BACKUP_FILES_DIR = 'files'
BACKUP_META_DIR = 'meta'
BACKUP_STAGING_DIR = 'staging'
TX_PREPARED = 'prepared'
TX_COMMITTING = 'committing'
TX_COMMITTED = 'committed'
TX_ROLLED_BACK = 'rolled_back'
TX_ROLLBACK_FAILED = 'rollback_failed'
TX_ABANDONED = 'abandoned'
TX_UNDOING = 'undoing'
TX_UNDONE = 'undone'
_RESTORABLE_TX_STATES = {TX_COMMITTED, TX_UNDOING}


def _project_run_lock(root: Path) -> threading.RLock:
    key = str(root.resolve())
    with _RUN_LOCK_GUARD:
        lock = _RUN_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _RUN_LOCKS[key] = lock
        return lock


@contextmanager
def _exclusive_run(lock: threading.RLock, timeout: float = 3.0) -> Iterator[None]:

    if not lock.acquire(timeout=timeout):
        raise RuntimeError('AI 任务正在运行，暂时无法执行文件事务，请稍后重试。')
    try:
        yield
    finally:
        lock.release()


@dataclass(slots=True)
class PendingChange:
    relative_path: str
    kind: str
    before: bytes | None
    after: bytes | None
    reason: str = ''

    def text_diff(self, max_lines: int = 600) -> str:
        if self.kind == 'blocked':
            return f'! 该文件改动未收集：{self.reason or "原因未知"}；不会写回，也不会被删除'
        if self.kind == 'delete':
            before = _decode(self.before)
            return '\n'.join(f'- {line}' for line in before.splitlines()[:max_lines])
        if self.kind == 'create':
            after = _decode(self.after)
            return '\n'.join(f'+ {line}' for line in after.splitlines()[:max_lines])
        before_lines = _decode(self.before).splitlines()
        after_lines = _decode(self.after).splitlines()
        diff = list(difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile='a/' + self.relative_path,
            tofile='b/' + self.relative_path,
            lineterm='',
        ))
        if len(diff) > max_lines:
            return '\n'.join(diff[:max_lines] + [f'... diff 过长，已省略 {len(diff) - max_lines} 行'])
        return '\n'.join(diff)


@dataclass(frozen=True, slots=True)
class BlockedChange:
    relative_path: str
    reason: str


@dataclass(slots=True)
class AgentRunResult:
    session_id: str
    output: str
    parsed: ParsedMentions
    pending_changes: list[PendingChange] = field(default_factory=list)
    context_files: list[str] = field(default_factory=list)
    blocked_changes: list[BlockedChange] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.pending_changes)


class ProjectAgent:


    def __init__(
        self,
        root: str | Path,
        *,
        cli: Any = None,
        backend: str | None = None,
    ):
        self.root = Path(root).expanduser().resolve()
        self.paths = ProjectPaths.for_root(self.root).ensure()
        try:
            ensure_project_preamble(self.root)
        except OSError:
            pass
        self.config = AgentConfig(self.root)
        cache = self.config.data.get('cache') or {}
        try:
            self.paths.cleanup_cache(
                max_age_days=int(cache.get('maxAgeDays') or 30),
                max_bytes=int(cache.get('maxBytes') or 536870912),
            )
        except (OSError, ValueError, TypeError):

            pass
        try:
            self.paths.cleanup_agent_runs()
        except OSError:
            pass
        try:
            self.cleanup_backups()
        except OSError:
            pass
        self.sessions = SessionStore(self.root)
        requested = backend if backend else resolve_backend_name(
            str(self.config.data.get('backend') or ''),
        )
        self.backend: BackendSpec = get_backend(requested)
        self.backend_id = self.backend.id
        self.backend_label = self.backend.label
        self.cli = cli if cli is not None else self.backend.create_cli()
        self._run_lock = _project_run_lock(self.root)

    def run(
        self,
        message: str,
        *,
        session_id: str | None = None,
        extra_skills: Iterable[str] = (),
        on_event: Callable[[dict], None] | None = None,
        on_text: Callable[[str], None] | None = None,
        automatic: bool = False,
        task_kind: str = '',
    ) -> AgentRunResult:


        with self._run_lock:
            return self._run_unlocked(
                message, session_id=session_id,
                extra_skills=extra_skills, on_event=on_event, on_text=on_text,
                automatic=automatic, task_kind=task_kind,
            )

    def _run_unlocked(
        self,
        message: str,
        *,
        session_id: str | None = None,
        extra_skills: Iterable[str] = (),
        on_event: Callable[[dict], None] | None = None,
        on_text: Callable[[str], None] | None = None,
        automatic: bool = False,
        task_kind: str = '',
    ) -> AgentRunResult:
        ok, status = self.cli.available()
        if not ok:
            raise RuntimeError(status)
        parsed = parse_mentions(message)
        created_new = session_id is None
        if session_id is None:
            session_id = self.sessions.create().id
        info = self.sessions.info(session_id)
        if info is None:
            raise KeyError(f'未知会话：{session_id}')


        requested_skills = [*extra_skills, *parsed.values('skill')]
        skills = self._resolve_skills(requested_skills, automatic=bool(automatic))
        context_notes, context_files = self._prepare_file_context(parsed.values('file'))
        self.sessions.append(session_id, 'user', message, automatic=bool(automatic), task_kind=str(task_kind or ''))

        options = self.config.cli_options_for(task_kind=task_kind, skills=skills)
        read_only = not ({
            str(tool).casefold() for tool in (options.tools or ())
        } & {'edit', 'write'})

        run_dir = self.paths.new_agent_run_dir()
        shadow = run_dir / 'worktree'
        mcp_config = run_dir / 'empty-mcp.json'
        collected: list[PendingChange] = []
        try:
            shadow.mkdir(parents=True, exist_ok=True)
            manifest = _build_shadow(self.root, shadow)
            overlay_specs = self._overlay_specs(automatic=bool(automatic))
            injected = _overlay_effective_skills(self.root, shadow, overlay_specs, protected=set(manifest))
            prompt = self._build_prompt(
                parsed=parsed, skills=skills, context_notes=context_notes,
                request_title=created_new, read_only=read_only,
                available_skills=[] if automatic else overlay_specs,
            )
            mcp_config.write_text('{"mcpServers": {}}', encoding='utf-8')
            run = self.cli.run(
                prompt,
                cwd=shadow,
                session_id=session_id,
                resume=bool(info.native_started),
                options=options,
                mcp_config=mcp_config,
                session_name=info.title,
                additional_dirs=(),
                on_event=on_event,
                on_text=on_text,
            )
            if run.session_id != session_id:

                raise RuntimeError(f'{self.backend_label} 会话 ID 不一致：{run.session_id}')
            self.sessions.mark_native_started(session_id)
            collected = _collect_changes(self.root, shadow, manifest, injected=injected)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

        changes = [change for change in collected if change.kind != 'blocked']
        blocked_changes = [
            BlockedChange(change.relative_path, change.reason)
            for change in collected if change.kind == 'blocked'
        ]
        if read_only and changes:
            for change in changes:
                blocked_changes.append(BlockedChange(
                    change.relative_path,
                    '只读任务（无 Edit/Write 权限），改动未收集也未写回',
                ))
            changes = []
        clean_output, ai_title = _extract_ai_title(run.output)
        if created_new:
            fallback = _fallback_ai_title(clean_output, task_kind or parsed.clean_text or message)
            self.sessions.rename(session_id, ai_title or fallback)
        self.sessions.append(
            session_id, 'assistant', clean_output,
            pending_changes=[change.relative_path for change in changes],
            automatic=bool(automatic), task_kind=str(task_kind or ''),
        )
        return AgentRunResult(
            session_id=session_id, output=clean_output, parsed=parsed,
            pending_changes=changes, context_files=context_files,
            blocked_changes=blocked_changes,
        )

    def run_automatic(
        self,
        message: str,
        *,
        task_kind: str,
        extra_skills: Iterable[str] = (),
    ) -> AgentRunResult:

        return self.run(
            message,
            session_id=None,
            extra_skills=extra_skills,
            automatic=True,
            task_kind=task_kind,
        )

    def cancel(self) -> bool:
        return self.cli.cancel()

    def stream_translator(self):
        return self.backend.create_translator()

    def is_cancelled_error(self, exc: BaseException) -> bool:
        return self.backend.is_cancelled(exc)

    def recompile_changed_latex(self, changes: Iterable[PendingChange]) -> list[str]:

        from app.preamble_assets.preamble import compile_report
        from app.providers.mineru import compile_latex

        compiled: list[str] = []
        seen: set[str] = set()
        read_dirs: set[str] = set()
        for change in changes:
            rel = str(change.relative_path).replace('\\', '/')
            if rel.casefold() in seen:
                continue
            path = PurePosixPath(rel)
            if path.name == 'read.tex' and len(path.parts) >= 2 and path.parent.name == 'read':
                seen.add(rel.casefold())
                read_key = path.parent.as_posix()
                if read_key in read_dirs:
                    continue
                read_dirs.add(read_key)
                read_dir = _safe_target(self.root, read_key + '/read.tex').parent
                if (read_dir / 'read.tex').is_file():
                    try:
                        pdf = compile_report(read_dir, source_name='read.tex')
                    except Exception:
                        pdf = None
                    if pdf is not None:
                        compiled.append(rel)
                continue
            is_parsed_entry = (
                path.name == 'parsed_en.tex' and len(path.parts) >= 2 and path.parent.name == 'parsed'
            )
            if not is_parsed_entry:
                continue
            seen.add(rel.casefold())
            tex = _safe_target(self.root, rel)
            if tex.is_file():
                try:
                    pdf = compile_latex(tex)
                except Exception:
                    pdf = None
                if pdf is not None:
                    compiled.append(rel)
        return compiled

    def apply_changes(self, changes: Iterable[PendingChange]) -> Path | None:

        changes = list(changes)
        if not changes:
            return None
        with _exclusive_run(self._run_lock), file_lock(self.paths.agent_lock, timeout=60.0):
            self._recover_transactions_locked()
            ops = self._preflight_changes(changes)
            backup_root = self._new_backup_root()
            created_dirs: list[Path] = []
            committed: list[str] = []
            try:
                self._write_backup_manifest(backup_root, ops)
                _write_transaction_state(backup_root, TX_PREPARED)
                self._stage_changes(backup_root, ops)
                self._verify_targets_unchanged(ops)
                _write_transaction_state(backup_root, TX_COMMITTING)
                for op in ops:
                    self._verify_targets_unchanged([op])
                    if op['kind'] == 'create':
                        for directory in self._missing_parents(op['rel']):
                            directory.mkdir()
                            created_dirs.append(directory)
                            _write_transaction_state(backup_root, TX_COMMITTING,
                                                     completed=committed, created_dirs=created_dirs)
                    _write_transaction_state(
                        backup_root, TX_COMMITTING, applying=op['rel'],
                        completed=committed, created_dirs=created_dirs,
                    )
                    try:
                        self._apply_op(op)
                    except FileExistsError:
                        if op['kind'] == 'create':
                            _write_transaction_state(backup_root, TX_COMMITTING,
                                                     completed=committed, created_dirs=created_dirs)
                        raise
                    committed.append(op['rel'])
                _write_transaction_state(
                    backup_root, TX_COMMITTED, completed=committed, created_dirs=created_dirs,
                )
            except BaseException as exc:
                try:
                    self._rollback_transaction(backup_root, created_dirs=created_dirs)
                    _write_transaction_state(backup_root, TX_ROLLED_BACK, completed=[])
                except Exception as rollback_exc:
                    try:
                        _write_transaction_state(backup_root, TX_ROLLBACK_FAILED, completed=[])
                    except OSError:
                        pass
                    raise RuntimeError(
                        f'AI 写回失败，且自动回滚未完成，请检查备份 {backup_root}：{exc}；回滚错误：{rollback_exc}'
                    ) from exc
                raise RuntimeError(f'AI 写回失败，已回滚全部改动：{exc}') from exc
            _cleanup_transaction_staging(backup_root)
            return backup_root

    def _preflight_changes(self, changes: list[PendingChange]) -> list[dict]:

        ops: list[dict] = []
        seen: dict[str, str] = {}
        for change in changes:
            if change.kind == 'blocked':
                raise RuntimeError(
                    f'文件改动未能完整收集，拒绝写回：{change.relative_path}'
                    f'（{change.reason or "原因未知"}）'
                )
            if change.kind not in {'create', 'modify', 'delete'}:
                raise RuntimeError(f'未知的改动类型：{change.kind}')
            rel = _lexical_rel(change.relative_path)
            key = rel.casefold()
            if key in seen:
                raise RuntimeError(f'改动列表存在重复或大小写冲突：{rel} 与 {seen[key]}')
            seen[key] = rel
            target = _safe_target(self.root, rel)
            if _is_reparse_point(target):
                raise RuntimeError(f'拒绝写入符号链接/junction 路径：{rel}')
            self._check_parent_chain(rel)
            if change.kind == 'create':
                if os.path.lexists(target):
                    raise RuntimeError(f'文件在 AI 生成 diff 后已出现，拒绝覆盖：{rel}')
                previous = None
                after: bytes | None = change.after or b''
            else:
                if not target.exists() or not target.is_file():
                    raise RuntimeError(f'文件在 AI 生成 diff 后已不存在或不是普通文件：{rel}')
                previous = target.read_bytes()
                if _sha256(previous) != _sha256(change.before or b''):
                    raise RuntimeError(f'文件在 AI 生成 diff 后被外部修改，拒绝覆盖：{rel}')
                after = None if change.kind == 'delete' else (change.after or b'')
            ops.append({
                'rel': rel,
                'kind': change.kind,
                'target': target,
                'before': previous,
                'after': after,
                'before_sha': _sha256(previous),
                'after_sha': _sha256(after),
                'stage': None,
            })
        return ops

    def _check_parent_chain(self, rel: str) -> None:
        current = self.root
        for part in Path(rel).parts[:-1]:
            current = current / part
            if not os.path.lexists(current):
                break
            if _is_reparse_point(current):
                raise RuntimeError(f'拒绝经过符号链接/junction 的路径：{rel}')
            if not current.is_dir():
                raise RuntimeError(f'目标父路径不是目录：{rel}')

    def _new_backup_root(self) -> Path:
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        backups = ProjectPathPolicy.for_root(self.root).resolve_write(self.paths.backups)
        base = backups / stamp
        candidate = base
        counter = 1
        while candidate.exists():
            counter += 1
            candidate = backups / f'{stamp}-{counter}'
        (candidate / BACKUP_FILES_DIR).mkdir(parents=True)
        (candidate / BACKUP_META_DIR).mkdir(parents=True)
        return candidate

    def _write_backup_manifest(self, backup_root: Path, ops: list[dict]) -> None:
        manifest = {
            'schema': BACKUP_SCHEMA,
            'createdAt': datetime.now().isoformat(timespec='seconds'),
            'project': str(self.root),
            'changes': [
                {
                    'path': op['rel'],
                    'kind': op['kind'],
                    'blob': f'{BACKUP_FILES_DIR}/{op["rel"]}' if op['kind'] in {'modify', 'delete'} else None,
                    'beforeSha256': op['before_sha'],
                    'afterSha256': op['after_sha'],
                }
                for op in ops
            ],
        }
        atomic_write_text(
            backup_root / BACKUP_META_DIR / 'manifest.json',
            json.dumps(manifest, ensure_ascii=False, indent=2),
        )

    def _stage_changes(self, backup_root: Path, ops: list[dict]) -> None:
        for index, op in enumerate(ops):
            if op['kind'] in {'modify', 'delete'}:
                blob_path = backup_root / BACKUP_FILES_DIR / Path(op['rel'])
                atomic_write_bytes(blob_path, op['before'] or b'')
                if _sha256(blob_path.read_bytes()) != op['before_sha']:
                    raise RuntimeError(f'备份写入校验失败：{op["rel"]}')
            if op['kind'] not in {'create', 'modify'}:
                continue
            stage = backup_root / BACKUP_STAGING_DIR / str(index)
            atomic_write_bytes(stage, op['after'] or b'')
            op['stage'] = stage

    def _missing_parents(self, rel: str) -> list[Path]:
        missing: list[Path] = []
        current = self.root
        for part in Path(rel).parts[:-1]:
            current = current / part
            if os.path.lexists(current):
                if not current.is_dir():
                    raise RuntimeError(f'目标父路径不是目录：{rel}')
                continue
            missing.append(current)
        return missing

    def _verify_targets_unchanged(self, ops: list[dict]) -> None:
        for op in ops:
            target = _safe_target(self.root, op['rel'])
            self._check_parent_chain(op['rel'])
            if op['kind'] == 'create':
                if os.path.lexists(target):
                    raise RuntimeError(f'文件在写回前被外部创建：{op["rel"]}')
                continue
            if not target.exists() or not target.is_file():
                raise RuntimeError(f'文件在写回前被外部删除：{op["rel"]}')
            if _sha256(target.read_bytes()) != op['before_sha']:
                raise RuntimeError(f'文件在写回前被外部修改：{op["rel"]}')

    def _apply_op(self, op: dict) -> None:
        if op['kind'] in {'create', 'modify'}:
            stage = op.get('stage')
            if stage is None:
                raise RuntimeError(f'缺少暂存文件：{op["rel"]}')
            if op['kind'] == 'modify':
                os.replace(stage, op['target'])
            else:
                _publish_new_file(stage, op['target'])
        else:
            op['target'].unlink()

    def _recover_transactions_locked(self) -> None:
        root = ProjectPathPolicy.for_root(self.root).resolve_read(self.paths.backups)
        if not root.exists():
            return
        try:
            candidates = sorted((p for p in root.iterdir() if p.is_dir() and not _is_reparse_point(p)),
                                key=lambda p: p.name)
        except OSError:
            return
        for txn in candidates:
            state = str(_read_transaction_state(txn).get('state') or '')
            if state == TX_COMMITTING:
                try:
                    self._rollback_transaction(txn)
                    _write_transaction_state(txn, TX_ROLLED_BACK, completed=[])
                except Exception:
                    try:
                        _write_transaction_state(txn, TX_ROLLBACK_FAILED, completed=[])
                    except OSError:
                        pass
            elif state == TX_PREPARED:
                try:
                    _cleanup_transaction_staging(txn)
                    _write_transaction_state(txn, TX_ABANDONED, completed=[])
                except OSError:
                    pass
            elif state in {TX_COMMITTED, TX_ROLLED_BACK, TX_UNDONE}:
                _cleanup_transaction_staging(txn)

    def _rollback_transaction(self, txn: Path, *, created_dirs: Iterable[Path] = ()) -> None:
        state = _read_transaction_state(txn)
        completed = state.get('completed', [])
        applying = state.get('applying')
        if (not isinstance(completed, list) or any(not isinstance(rel, str) for rel in completed)
                or (applying is not None and not isinstance(applying, str))):
            raise RuntimeError('写回事务进度记录无效。')
        order = list(dict.fromkeys([*completed, *([applying] if applying else [])]))
        records = {}
        if order or (txn / BACKUP_META_DIR / 'manifest.json').exists():
            records = {record['path']: record for record in
                       self._validate_backup_records(self._load_backup_manifest(txn))}
        for rel in order:
            if rel not in records:
                raise RuntimeError(f'写回事务缺少记录：{rel}')
            if records[rel]['kind'] != 'create':
                _read_blob(txn, records[rel])
        errors = []
        for rel in reversed(order):
            try:
                _revert_committed_change(self.root, txn, records[rel])
            except (OSError, RuntimeError, ValueError) as exc:
                errors.append(str(exc))
        _cleanup_transaction_staging(txn)
        parents = {parent for rel in records for parent in (self.root / rel).parents
                   if parent != self.root and parent.is_relative_to(self.root)}
        directories = set(created_dirs)
        saved_dirs = state.get('createdDirs', [])
        if isinstance(saved_dirs, list):
            directories.update(Path(item) for item in saved_dirs if isinstance(item, str))
        policy = ProjectPathPolicy.for_root(self.root)
        for directory in sorted(directories & parents, key=lambda path: len(path.parts), reverse=True):
            try:
                policy.resolve_write(directory).rmdir()
            except (OSError, ProjectPathError):
                pass
        if errors:
            raise RuntimeError('；'.join(errors))

    BACKUP_KEEP = 8
    BACKUP_MAX_BYTES = 512 * 1024 * 1024
    BACKUP_KEEP_STATE_FILES = 5

    @staticmethod
    def _dir_size(path: Path) -> int:
        total = 0
        for child in path.rglob('*'):
            try:
                if child.is_file() and not child.is_symlink():
                    total += child.stat().st_size
            except OSError:
                continue
        return total

    def cleanup_backups(self, *, keep: int = BACKUP_KEEP, max_bytes: int = BACKUP_MAX_BYTES) -> dict[str, int]:
        root = self.paths.backups
        removed_dirs = 0
        removed_bytes = 0
        if not root.is_dir():
            return {'removed_dirs': 0, 'removed_bytes': 0}
        files: list[Path] = []
        dirs: list[tuple[str, Path, str, int]] = []
        try:
            children = list(root.iterdir())
        except OSError:
            return {'removed_dirs': 0, 'removed_bytes': 0}
        for child in children:
            try:
                if _is_reparse_point(child):
                    continue
            except OSError:
                continue
            if child.is_dir():
                dirs.append((child.name, child, self.backup_state(child), self._dir_size(child)))
            elif child.is_file():
                files.append(child)
        active_states = {TX_PREPARED, TX_COMMITTING, TX_UNDOING, TX_ROLLBACK_FAILED}
        restorable_states = set(_RESTORABLE_TX_STATES)
        keep_names: set[str] = set()
        kept_restorable = 0
        kept_bytes = 0
        for name, _path, state, size in sorted(dirs, key=lambda item: item[0], reverse=True):
            if state in active_states:
                keep_names.add(name)
                kept_bytes += size
                if state in restorable_states:
                    kept_restorable += 1
        for name, _path, state, size in sorted(dirs, key=lambda item: item[0], reverse=True):
            if name in keep_names or state not in restorable_states:
                continue
            if kept_restorable == 0:
                keep_names.add(name)
                kept_restorable += 1
                kept_bytes += size
                continue
            if kept_restorable < keep and kept_bytes + size <= max_bytes:
                keep_names.add(name)
                kept_restorable += 1
                kept_bytes += size
        for name, path, _state, size in dirs:
            if name in keep_names:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed_dirs += 1
            removed_bytes += size
        state_prefixes = ('workspace.', 'index.corrupt-')
        state_files = sorted(
            (f for f in files if f.name.startswith(state_prefixes)),
            key=lambda p: p.stat().st_mtime if p.exists() else 0,
            reverse=True,
        )
        for stale in state_files[self.BACKUP_KEEP_STATE_FILES:]:
            try:
                removed_bytes += stale.stat().st_size
                stale.unlink()
            except OSError:
                pass
        return {'removed_dirs': removed_dirs, 'removed_bytes': removed_bytes}

    def backup_state(self, backup_root: str | Path) -> str:
        try:
            return str(_read_transaction_state(Path(backup_root)).get('state') or '')
        except OSError:
            return ''

    def latest_backup(self, *, include_undone: bool = False) -> Path | None:
        root = self.paths.backups
        if not root.exists():
            return None
        candidates: list[Path] = []
        for path in root.iterdir():
            if not path.is_dir() or not (path / BACKUP_META_DIR / 'manifest.json').exists():
                continue
            state = self.backup_state(path)
            if state in _RESTORABLE_TX_STATES or (include_undone and state == TX_UNDONE):
                candidates.append(path)
        return max(candidates, key=lambda p: p.name) if candidates else None

    def undo_backup(self, backup_root: str | Path | None = None) -> list[str]:

        with _exclusive_run(self._run_lock), file_lock(self.paths.agent_lock, timeout=60.0):
            self._recover_transactions_locked()
            backup = self._resolve_backup_path(backup_root)
            manifest = self._load_backup_manifest(backup)
            records = self._validate_backup_records(manifest)
            state = self.backup_state(backup)
            if state == TX_UNDONE:
                return []
            if state not in _RESTORABLE_TX_STATES:
                raise RuntimeError(f'备份事务状态为 {state or "未知"}，无法安全撤销。')
            plan = self._build_undo_plan(backup, records)
            if not plan:
                _write_transaction_state(backup, TX_UNDONE, completed=[])
                return []
            completed: list[str] = []
            _write_transaction_state(backup, TX_UNDOING, applying=None, completed=[])
            try:
                for record in plan:
                    rel = record['path']
                    _write_transaction_state(backup, TX_UNDOING, applying=rel, completed=completed)
                    _revert_committed_change(self.root, backup, record, label='撤销')
                    completed.append(rel)
            except BaseException as exc:
                raise RuntimeError(
                    f'撤销中断，尚未完成；事务状态已记录，可重新执行撤销继续：{exc}'
                ) from exc
            finally:
                _cleanup_transaction_staging(backup)
            _write_transaction_state(backup, TX_UNDONE, applying=None, completed=completed)
            return completed

    def _resolve_backup_path(self, backup_root: str | Path | None) -> Path:
        if backup_root is None:
            backup = self.latest_backup()
            if backup is None:
                raise RuntimeError('没有可撤销的 AI 写回备份。')
            return backup
        try:
            backup = Path(backup_root).expanduser().resolve()
        except OSError as exc:
            raise RuntimeError(f'备份路径无法解析：{exc}') from exc
        root = self.paths.backups.resolve()
        try:
            backup.relative_to(root)
        except ValueError as exc:
            raise RuntimeError('备份目录不属于当前项目的备份根，拒绝撤销。') from exc
        if backup.parent != root:
            raise RuntimeError('备份目录不是当前项目的直接事务目录，拒绝撤销。')
        if not backup.is_dir():
            raise RuntimeError('备份目录不存在，无法撤销。')
        return backup

    def _load_backup_manifest(self, backup: Path) -> dict:
        meta_path = backup / BACKUP_META_DIR / 'manifest.json'
        if not meta_path.exists():
            if (backup / 'manifest.json').exists() or (backup / 'UNDONE').exists():
                raise RuntimeError(
                    '该备份是旧版格式，无法校验写回后版本，拒绝自动撤销；'
                    '请手动检查项目文件或使用 Git 历史恢复。'
                )
            raise RuntimeError('备份缺少事务元数据，无法安全撤销。')
        data = _read_backup_manifest(backup)
        if data is None:
            raise RuntimeError('备份缺少事务元数据，无法安全撤销。')
        project = str(data.get('project') or '')
        try:
            same = (
                os.path.normcase(os.path.normpath(project))
                == os.path.normcase(os.path.normpath(str(self.root)))
            )
        except (OSError, ValueError):
            same = False
        if not same:
            raise RuntimeError('备份不属于当前项目，拒绝撤销。')
        return data

    def _validate_backup_records(self, manifest: dict) -> list[dict]:
        raw_changes = manifest.get('changes')
        if not isinstance(raw_changes, list) or not raw_changes:
            raise RuntimeError('备份事务没有可恢复的改动记录。')
        records: list[dict] = []
        seen: set[str] = set()
        for raw in raw_changes:
            if not isinstance(raw, dict):
                raise RuntimeError('备份事务记录格式非法。')
            rel = _lexical_rel(str(raw.get('path') or ''))
            if rel.casefold() in seen:
                raise RuntimeError(f'备份记录存在重复路径：{rel}')
            seen.add(rel.casefold())
            kind = str(raw.get('kind') or '')
            if kind not in {'create', 'modify', 'delete'}:
                raise RuntimeError(f'备份记录类型非法：{kind}')
            record = dict(raw)
            record['path'] = rel
            records.append(record)
        return records

    def _build_undo_plan(self, backup: Path, records: list[dict]) -> list[dict]:
        plan: list[dict] = []
        for record in reversed(records):
            self._check_parent_chain(record['path'])
            _, action = _reversion_action(self.root, record, '撤销')
            if record['kind'] != 'create':
                _read_blob(backup, record)
            if action:
                plan.append(record)
        return plan

    def _resolve_skills(self, names: Iterable[str], *, automatic: bool = False) -> list[SkillSpec]:

        result: list[SkillSpec] = []
        seen = set()
        for name in names:
            key = str(name).strip().casefold()
            if not key or key in seen:
                continue
            spec = get_skill(key, self.root, allow_project=not automatic)
            if spec is None:
                raise ValueError(f'未知 skill：{name}')
            seen.add(key)
            result.append(spec)
        return result

    def _overlay_specs(self, *, automatic: bool) -> list[SkillSpec]:
        if automatic:
            return [spec for spec in list_skills(self.root) if spec.source != 'project']
        return list_skills(self.root)

    def _prepare_file_context(self, values: Iterable[str]) -> tuple[list[str], list[str]]:

        notes: list[str] = []
        files: list[str] = []
        for value in values:
            path = resolve_project_file(self.root, value)
            rel = path.relative_to(self.root).as_posix()
            files.append(rel)
            if path.suffix.lower() == '.pdf':
                tex = parsed_latex_path(path)
                if tex.is_file():
                    parsed_rel = tex.relative_to(self.root).as_posix()
                    notes.append(f'{rel} → 已有解析稿 {parsed_rel}')
                    if parsed_rel not in files:
                        files.append(parsed_rel)
                else:
                    notes.append(
                        f'{rel}（PDF，当前没有解析稿；本轮只能依据元信息/摘要，'
                        '不能声称已读全文。若要全文请先在界面执行“解析”。）'
                    )
                layout = ArtifactLayout.for_source(path)
                if layout.read_tex.is_file():
                    read_rel = layout.read_tex.relative_to(self.root).as_posix()
                    notes.append(f'{rel} → 已有读稿 {read_rel}')
                    if read_rel not in files:
                        files.append(read_rel)
            else:
                notes.append(rel)
        return notes, files

    def _build_prompt(
        self,
        *,
        parsed: ParsedMentions,
        skills: list[SkillSpec],
        context_notes: list[str],
        request_title: bool = False,
        read_only: bool = False,
        available_skills: Iterable[SkillSpec] = (),
    ) -> str:
        instruction = parsed.clean_text or '完成本轮任务。'
        if read_only:
            first = '你在项目安全工作副本中。本任务为只读任务：只用 Read/Glob/Grep 读取相对路径，不要提出或尝试写文件。'
        else:
            first = '你在项目安全工作副本中。优先直接用 Read/Glob/Grep 读取相对路径；必要时可 Edit/Write，写回前由 WorkKnacks 展示 diff。'
        parts = [
            first,
            '不要读取或输出密钥、cookie、.env.local、.workknacks；不要修改 PDF/图片/音视频二进制文件。',
        ]
        overview = _project_overview(self.root)
        if overview:
            parts.append('项目顶层：' + overview)
        parts.append(
            'WorkKnacks 布局：论文及解析/读稿位于项目或论文子目录；解析产物在 parsed/'
            '（parsed_en.tex、parsed_zh.tex、figures/），全量复现产物在 read/'
            '（read.tex、intro.md、figures/*.py 与图件）。先查看已有文件并复用，不重复生成。'
        )
        if skills:
            hints = '、'.join(
                f'{spec.name}（skills/{spec.name}/SKILL.md，来源：{spec.source_label()}）'
                for spec in skills
            )
            parts.append(
                f'本次使用 skill：{hints}。请用 Read 打开这些相对路径下的 SKILL.md 并遵循其中的规范；'
                '若还需其他 skill，可查看 skills/ 目录。'
            )
        elif available_skills:
            catalog = _skill_catalog(available_skills)
            if catalog:
                parts.append(
                    '可用 skill（用户未指定；任务匹配时直接 Read skills/<name>/SKILL.md 并遵循）：'
                    + catalog
                )
        parts.append(
            '共享模板只读：根目录 preamble.tex 与 preamble.py 禁止修改、复制或另建导言区。'
            'LaTeX 在 \\documentclass 后按相对路径 \\input{.../preamble.tex}'
            '（read/read.tex 用 \\input{../../preamble.tex}，parsed/parsed_en.tex 用 \\input{../preamble.tex}）；'
            '绘图脚本 from preamble import figure_style, new_figure, polish_axes, add_legend, '
            'add_colorbar, save_pdf 等，输出矢量 PDF 到 read/figures/；'
            '编译用 preamble.py 接口，不手写 xelatex。'
        )
        if context_notes:
            parts.append('相关文件：' + '；'.join(context_notes))
        parts.append('任务：' + instruction)
        parts.append('回答尽量简洁；若改文件，只列必要结果和相对路径。')
        if request_title:
            parts.append('回答末尾加：[WORKKNACKS_TITLE]不超过24个字的标题[/WORKKNACKS_TITLE]')
        return '\n'.join(parts)


def _project_overview(root: Path, *, limit: int = 18) -> str:
    names: list[str] = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                name = entry.name
                if not name or name.startswith('.') or name in IGNORE_PARTS:
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_sensitive_project_path(Path(name)):
                    continue
                names.append(name + ('/' if is_dir else ''))
    except OSError:
        return ''
    names.sort(key=str.casefold)
    if len(names) > limit:
        return '、'.join(names[:limit]) + f' 等 {len(names)} 项'
    return '、'.join(names)


def _skill_catalog(specs: Iterable[SkillSpec], *, limit: int = 10) -> str:
    items: list[str] = []
    total = 0
    for spec in specs:
        total += 1
        if len(items) >= limit:
            continue
        desc = ' '.join(spec.description.split())
        if len(desc) > 72:
            desc = desc[:71] + '…'
        items.append(f'{spec.name}（{desc}）' if desc else spec.name)
    if total > limit:
        items.append('…')
    return '；'.join(items)


def _extract_ai_title(output: str) -> tuple[str, str]:
    text = str(output or '')
    match = TITLE_RE.search(text)
    title = ' '.join(match.group(1).split())[:80] if match else ''
    clean = TITLE_RE.sub('', text).strip()
    return clean, title


def _fallback_ai_title(output: str, hint: str) -> str:
    for line in str(output or '').splitlines():
        value = re.sub(r'^[#>*\-\s]+', '', line).strip()
        if 4 <= len(value) <= 60:
            return value[:60]
    value = ' '.join(str(hint or '').split()).strip()
    return value[:60] or 'AI 操作'


def _overlay_effective_skills(
    root: Path,
    shadow: Path,
    specs: Iterable[SkillSpec],
    *,
    protected: set[str] | None = None,
) -> dict[str, bytes]:

    protected = protected or set()
    injected: dict[str, bytes] = {}
    for spec in specs:
        source = spec.directory
        for entry in _walk_project_files(source):
            if entry.is_link or not entry.path.is_file():
                continue
            rel = f'skills/{spec.name}/{entry.rel.as_posix()}'
            if rel in protected:
                continue
            try:
                data = entry.path.read_bytes()
            except OSError:
                continue
            dst = shadow / Path(rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                dst.write_bytes(data)
            except OSError:
                continue
            injected[rel] = data
    return injected


@dataclass(slots=True)
class _WalkEntry:
    path: Path
    rel: Path
    is_link: bool


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    checker = getattr(path, 'is_junction', None)
    if checker is None:
        return False
    try:
        return bool(checker())
    except OSError:
        return True


def _walk_project_files(root: Path) -> Iterator[_WalkEntry]:

    stack: list[tuple[Path, Path]] = [(Path(root), Path())]
    while stack:
        current, rel_base = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            entry_path = Path(entry.path)
            rel = rel_base / entry.name
            try:
                stat_result = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(stat_result.st_mode):
                yield _WalkEntry(entry_path, rel, True)
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if _is_reparse_point(entry_path):
                    yield _WalkEntry(entry_path, rel, True)
                    continue
                stack.append((entry_path, rel))
                continue
            if stat.S_ISREG(stat_result.st_mode):
                yield _WalkEntry(entry_path, rel, False)


def _build_shadow(root: Path, shadow: Path) -> dict[str, bytes]:
    manifest: dict[str, bytes] = {}
    root = Path(root)
    shadow_resolved = Path(shadow).resolve()
    for entry in _walk_project_files(root):
        if entry.is_link:
            continue
        rel_path = entry.rel
        path = entry.path
        try:
            if any(part in IGNORE_PARTS for part in rel_path.parts) or is_sensitive_project_path(rel_path):
                continue
            if not _is_text_file(path):
                continue
            resolved = path.resolve()
            if resolved == shadow_resolved or shadow_resolved in resolved.parents:
                continue
            if path.stat().st_size > MAX_SHADOW_TEXT_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        manifest[rel_path.as_posix()] = data
        target = shadow / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return manifest


def _collect_changes(
    root: Path,
    shadow: Path,
    manifest: dict[str, bytes],
    *,
    injected: dict[str, bytes] | None = None,
) -> list[PendingChange]:

    injected = injected or {}
    shadow = Path(shadow)
    after_map: dict[str, bytes] = {}
    blocked: dict[str, str] = {}
    for entry in _walk_project_files(shadow):
        rel_path = entry.rel
        if any(part in IGNORE_PARTS for part in rel_path.parts) or is_sensitive_project_path(rel_path):
            continue
        rel = rel_path.as_posix()
        if entry.is_link:
            blocked[rel] = '工作副本中的链接/联接，拒绝读取或写回'
            continue
        path = entry.path
        if not _is_text_file(path):
            if rel in manifest:
                blocked[rel] = '文件类型不受支持，改动未收集'
            continue
        try:
            stat_result = path.lstat()
        except OSError as exc:
            blocked[rel] = f'无法读取文件状态：{exc}'
            continue
        if stat_result.st_size > MAX_SHADOW_TEXT_BYTES:
            blocked[rel] = f'文件超过 {MAX_SHADOW_TEXT_BYTES // (1024 * 1024)} MiB，改动未收集'
            continue
        try:
            after_map[rel] = _read_shadow_bytes(path)
        except OSError as exc:
            blocked[rel] = f'文件读取失败：{exc}'
            continue

    changes: list[PendingChange] = []
    for rel in sorted(set(manifest) | set(after_map) | set(blocked), key=str.casefold):
        if rel not in manifest and rel not in blocked and rel in injected:
            expected = injected[rel]
            actual = after_map.get(rel)
            if actual == expected:
                continue
            blocked[rel] = '内置/全局 Skill 为只读注入，Agent 改动未收集'
            changes.append(PendingChange(rel, 'blocked', expected, actual, blocked[rel]))
            continue
        before = manifest.get(rel)
        after = after_map.get(rel)
        if rel in blocked:
            changes.append(PendingChange(rel, 'blocked', before, after, blocked[rel]))
            continue
        if before == after:
            continue
        if before is None:
            kind = 'create'
        elif after is None:
            absence_issue = _shadow_absence(shadow, rel)
            if absence_issue is not None:
                changes.append(PendingChange(rel, 'blocked', before, None, absence_issue))
                continue
            kind = 'delete'
        else:
            kind = 'modify'
        changes.append(PendingChange(rel, kind, before, after))
    return changes


def _shadow_absence(shadow: Path, rel: str) -> str | None:
    candidate = shadow / Path(rel)
    try:
        candidate.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f'无法确认文件是否删除：{exc}'
    return '工作副本中的路径已变为目录或无法读取，删除未收集'


def _read_shadow_bytes(path: Path) -> bytes:
    return path.read_bytes()


def _is_text_file(path: Path) -> bool:
    return path.suffix.lower() in TEXT_EXTENSIONS or path.name in {'README', 'LICENSE', 'Makefile'}


def _lexical_rel(relative: str) -> str:
    raw = str(relative or '').strip()
    text = raw.replace('\\', '/')
    if not text or text.startswith('/') or (len(text) > 1 and text[1] == ':'):
        raise ValueError(f'Agent 改动路径越界：{relative!r}')
    parts = [part for part in text.split('/') if part]
    if not parts or any(part in {'.', '..'} for part in parts):
        raise ValueError(f'Agent 改动路径非法：{relative!r}')
    return '/'.join(parts)


def _safe_target(root: Path, relative: str) -> Path:

    root = Path(root)
    rel = _lexical_rel(relative)
    policy = ProjectPathPolicy.for_root(root)
    try:
        checked = policy.validate_manifest_path(rel)
    except ProjectPathError as exc:
        raise ValueError(f'Agent 改动路径越界：{relative}') from exc
    target = policy.root / checked
    if is_sensitive_project_path(target, policy.root):
        raise ValueError(f'Agent 不允许写入敏感/内部路径：{relative}')
    first = Path(rel).parts[0].casefold() if Path(rel).parts else ''
    if first in {'preamble', 'preamble.tex', 'preamble.py'}:
        raise ValueError(f'共享模板 preamble.tex / preamble.py 为只读文件，不允许修改：{relative}')
    if target.suffix.lower() == '.pdf':
        raise ValueError(f'Agent 不允许修改 PDF 文件：{relative}')
    return target


def _sha256(data: bytes | None) -> str | None:
    if data is None:
        return None
    return hashlib.sha256(data).hexdigest()


def _write_transaction_state(
    txn: Path,
    state: str,
    *,
    applying: str | None = None,
    completed: Iterable[str] = (),
    created_dirs: Iterable[Path] = (),
) -> None:

    payload = {
        'schema': 1,
        'state': state,
        'applying': applying,
        'completed': [str(item) for item in completed],
        'createdDirs': [str(item) for item in created_dirs],
        'updatedAt': datetime.now().isoformat(timespec='seconds'),
    }
    atomic_write_text(
        txn / BACKUP_META_DIR / 'state.json',
        json.dumps(payload, ensure_ascii=False, indent=2),
    )


def _read_transaction_state(txn: Path) -> dict:
    try:
        path = ProjectPathPolicy.for_root(txn).resolve_read(f'{BACKUP_META_DIR}/state.json')
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_backup_manifest(txn: Path) -> dict | None:
    try:
        path = ProjectPathPolicy.for_root(txn).resolve_read(f'{BACKUP_META_DIR}/manifest.json')
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f'备份事务元数据损坏：{exc}') from exc
    if not isinstance(data, dict) or int(data.get('schema') or 0) != BACKUP_SCHEMA:
        raise RuntimeError('备份事务元数据版本不受支持。')
    return data


def _read_blob(txn: Path, record: dict) -> bytes:
    blob = str(record.get('blob') or '')
    if not blob:
        raise RuntimeError('备份记录缺少内容块，无法恢复。')
    blob_rel = _lexical_rel(blob)
    if not blob_rel.startswith(BACKUP_FILES_DIR + '/'):
        raise RuntimeError('备份内容块路径非法。')
    path = ProjectPathPolicy.for_root(txn).resolve_read(blob_rel, must_exist=True)
    data = path.read_bytes()
    if _sha256(data) != record.get('beforeSha256'):
        raise RuntimeError(f'备份内容哈希校验失败：{blob_rel}')
    return data


def _cleanup_transaction_staging(txn: Path) -> None:
    directory = txn / BACKUP_STAGING_DIR
    if not _is_reparse_point(txn) and not _is_reparse_point(directory) and directory.is_dir():
        shutil.rmtree(directory, ignore_errors=True)


def _publish_new_file(stage: Path, target: Path) -> None:
    if os.name == 'nt':
        os.rename(stage, target)
    else:
        os.link(stage, target)


def _reversion_action(project_root: Path, record: dict, label: str) -> tuple[Path, str]:
    rel = _lexical_rel(str(record.get('path') or ''))
    kind = record['kind']
    target = _safe_target(project_root, rel)
    if _is_reparse_point(target):
        raise RuntimeError(f'{label}冲突：{rel} 指向链接，拒绝操作。')
    if not os.path.lexists(target):
        if kind == 'modify':
            raise RuntimeError(f'{label}冲突：{rel} 已不存在。')
        return target, 'create' if kind == 'delete' else ''
    if not target.is_file():
        raise RuntimeError(f'{label}冲突：{rel} 已不是普通文件。')
    current_sha = _sha256(target.read_bytes())
    if kind != 'create' and current_sha == record.get('beforeSha256'):
        return target, ''
    if kind != 'delete' and current_sha == record.get('afterSha256'):
        return target, 'remove' if kind == 'create' else 'replace'
    raise RuntimeError(f'{label}冲突：{rel} 内容与事务记录不符。')


def _revert_committed_change(project_root: Path, txn: Path, record: dict, *, label: str = '回滚') -> None:
    target, action = _reversion_action(project_root, record, label)
    if not action:
        return
    if action == 'remove':
        target.unlink()
        return
    stage = ProjectPathPolicy.for_root(txn).resolve_write(f'{BACKUP_STAGING_DIR}/restore')
    try:
        atomic_write_bytes(stage, _read_blob(txn, record))
        target, action = _reversion_action(project_root, record, label)
        if action == 'create':
            try:
                _publish_new_file(stage, target)
            except FileExistsError as exc:
                raise RuntimeError(f'{label}冲突：{record["path"]} 已被重新创建。') from exc
        elif action == 'replace':
            os.replace(stage, target)
    finally:
        stage.unlink(missing_ok=True)


def _decode(data: bytes | None) -> str:
    return (data or b'').decode('utf-8', errors='replace')
