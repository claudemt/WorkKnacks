from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .atomic_io import atomic_write_text, file_lock
from .path_policy import ProjectPathPolicy
from .project_paths import ProjectPaths
from .runtime import now_stamp


WORK_DIR_NAME = '.workknacks'
PROCESSING_CATEGORIES = ('translate', 'parse')
WORKSPACE_SCHEMA_VERSION = 3
DOCUMENT_EXTENSIONS = {
    '.md', '.markdown', '.txt', '.tex', '.srt', '.vtt', '.pdf', '.doc', '.docx',
    '.ppt', '.pptx', '.xls', '.xlsx', '.csv', '.json', '.png', '.jpg',
    '.jpeg', '.webp', '.mp3', '.wav', '.m4a', '.mp4', '.mkv', '.mov',
}


class WorkspaceSchemaError(RuntimeError):

    def __init__(self, message: str, path: str | os.PathLike[str] = '', *, reason: str = '', backup: str = ''):
        super().__init__(message)
        self.path = str(path) if path else ''
        self.reason = reason
        self.backup = backup


class ProjectWorkspace:


    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).expanduser().resolve()
        self.paths = ProjectPaths.for_root(self.root)
        self.policy = ProjectPathPolicy.for_root(self.root)
        self.internal_dir = self.paths.internal
        self.state_path = self.paths.state / 'workspace.json'
        self.progress_path = self.paths.state / 'progress.json'
        self.usage_path = self.paths.state / 'usage.json'
        self.index_path = self.paths.index
        self.agent_config_path = self.paths.agent_config
        self.session_dir = self.paths.sessions
        self.backup_dir = self.paths.backups
        self.migrated_from: int | None = None
        self.load_error = ''
        self.state = self._load_state()
        self._disk_signature = self._signature()

    def _signature(self):
        try:
            stat = self.state_path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _refresh(self) -> None:
        signature = self._signature()
        if signature == self._disk_signature:
            return
        try:
            self.state = self._load_state()
            self.load_error = ''
        except WorkspaceSchemaError as exc:
            self.load_error = str(exc)
        self._disk_signature = signature

    def ensure(self) -> 'ProjectWorkspace':
        if not self.root.exists():
            self.root.mkdir(parents=True)
        if not self.root.is_dir():
            raise NotADirectoryError(str(self.root))
        self.paths.ensure()
        if not self.state_path.exists():
            self.save()
        elif self.migrated_from is not None:
            self.save()
        return self

    def _new_state(self) -> dict:
        return {
            'version': WORKSPACE_SCHEMA_VERSION,
            'project_path': str(self.root),
            'updated_at': now_stamp(),
            'files': {},
        }

    def _backup_state_bytes(self, raw: bytes, reason: str) -> str:
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        target = self.backup_dir / f'workspace.{reason}-{stamp}.json'
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            return str(target)
        except OSError:
            return ''

    def _schema_error(self, kind: str, message: str, *, backup: str = '') -> WorkspaceSchemaError:
        return WorkspaceSchemaError(
            f'{message}（文件：{self.state_path}）',
            self.state_path, reason=kind, backup=backup,
        )

    def _validate_files(self, files: dict) -> None:
        if not isinstance(files, dict):
            raise self._schema_error('corrupt', '工作区状态 files 不是映射，拒绝读写以保留原记录')
        for rel, entry in files.items():
            if not isinstance(rel, str) or not isinstance(entry, dict):
                raise self._schema_error('corrupt', f'工作区状态记录格式非法：{rel!r}')
            for category, action in entry.items():
                if not isinstance(category, str) or not isinstance(action, dict):
                    raise self._schema_error('corrupt', f'工作区动作记录格式非法：{rel!r}/{category!r}')
                if not isinstance(action.get('status', ''), str):
                    raise self._schema_error('corrupt', f'工作区状态字段非法：{rel!r}/{category!r}')
                outputs = action.get('outputs', [])
                if not isinstance(outputs, list) or any(not isinstance(item, str) for item in outputs):
                    raise self._schema_error('corrupt', f'工作区输出列表非法：{rel!r}/{category!r}')
                if not isinstance(action.get('message', ''), str):
                    raise self._schema_error('corrupt', f'工作区消息字段非法：{rel!r}/{category!r}')
                if 'source_hash' in action and not isinstance(action['source_hash'], str):
                    raise self._schema_error('corrupt', f'工作区源指纹字段非法：{rel!r}/{category!r}')

    def _load_state(self) -> dict:
        if not self.state_path.exists():
            return self._new_state()
        try:
            raw = self.state_path.read_bytes()
        except OSError as exc:
            raise self._schema_error('unreadable', f'无法读取工作区状态：{exc}') from exc
        try:
            data = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError) as exc:
            backup = self._backup_state_bytes(raw, 'corrupt')
            raise self._schema_error(
                'corrupt', '工作区状态不是合法 JSON，已保留原文件副本', backup=backup,
            ) from exc
        if not isinstance(data, dict):
            backup = self._backup_state_bytes(raw, 'corrupt')
            raise self._schema_error(
                'corrupt', '工作区状态顶层不是对象，已保留原文件副本', backup=backup,
            )
        try:
            version = int(data.get('version') or 0)
        except (TypeError, ValueError) as exc:
            backup = self._backup_state_bytes(raw, 'corrupt')
            raise self._schema_error(
                'corrupt', f'工作区 schema 版本非法：{data.get("version")!r}', backup=backup,
            ) from exc
        if version > WORKSPACE_SCHEMA_VERSION:
            raise self._schema_error(
                'future',
                f'工作区由更高版本创建（version={version}），当前版本只读拒绝改写',
            )
        try:
            self._validate_files(data.get('files', {}))
        except WorkspaceSchemaError:
            backup = self._backup_state_bytes(raw, 'corrupt')
            raise self._schema_error(
                'corrupt', '工作区记录结构非法，已保留原文件副本', backup=backup,
            )
        if version < WORKSPACE_SCHEMA_VERSION:
            if self.migrated_from is None:
                self._backup_state_bytes(raw, f'v{version}-migrate')
            self.migrated_from = version
        data['version'] = WORKSPACE_SCHEMA_VERSION
        data.setdefault('project_path', str(self.root))
        data.setdefault('updated_at', now_stamp())
        data.setdefault('files', {})
        return data

    def _guard_disk_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            raw = self.state_path.read_bytes()
            data = json.loads(raw.decode('utf-8'))
        except OSError as exc:
            raise self._schema_error('unreadable', f'无法读取工作区状态：{exc}') from exc
        except (ValueError, UnicodeDecodeError) as exc:
            backup = self._backup_state_bytes(raw, 'corrupt')
            raise self._schema_error(
                'corrupt', '工作区状态在写入前损坏，已保留原文件副本', backup=backup,
            ) from exc
        if not isinstance(data, dict):
            backup = self._backup_state_bytes(raw, 'corrupt')
            raise self._schema_error('corrupt', '工作区状态顶层不是对象', backup=backup)
        try:
            version = int(data.get('version') or 0)
        except (TypeError, ValueError) as exc:
            backup = self._backup_state_bytes(raw, 'corrupt')
            raise self._schema_error(
                'corrupt', f'工作区 schema 版本非法：{data.get("version")!r}', backup=backup,
            ) from exc
        if version > WORKSPACE_SCHEMA_VERSION:
            raise self._schema_error(
                'future', f'工作区由更高版本创建（version={version}），拒绝覆盖',
            )

    def save(self) -> None:
        self.ensure_dir()
        with file_lock(self.state_path):
            self._guard_disk_state()
            disk = self._load_state()
            files = disk.setdefault('files', {})
            for key, entry in self.state.get('files', {}).items():
                files[key] = entry
            disk['version'] = WORKSPACE_SCHEMA_VERSION
            disk['project_path'] = str(self.root)
            disk['updated_at'] = now_stamp()
            atomic_write_text(
                self.state_path,
                json.dumps(disk, ensure_ascii=False, indent=2),
            )
            self.state = disk
            self.migrated_from = None
            self._disk_signature = self._signature()

    def ensure_dir(self) -> None:
        self.paths.ensure()

    def relative_path(self, path: str | os.PathLike[str]) -> str:
        return self.policy.relative(path)

    def absolute_path(self, relative_path: str) -> Path:
        return self.policy.resolve_write(relative_path)

    def resolve_output(self, output: str | os.PathLike[str]) -> Path | None:
        text = str(output or '').strip()
        if not text:
            return None
        candidate = Path(text).expanduser()
        try:
            if candidate.is_absolute():
                return candidate.resolve()
            rel = self.policy.validate_relative(text)
            return (self.root / rel).resolve()
        except (OSError, ValueError):
            return None

    def _generated_outputs(self) -> set[Path]:
        generated = set()
        for entry in self.state.get('files', {}).values():
            if not isinstance(entry, dict):
                continue
            for action in entry.values():
                if not isinstance(action, dict):
                    continue
                for output in action.get('outputs', []):
                    resolved = self.resolve_output(output)
                    if resolved is not None:
                        generated.add(resolved)
        return generated

    def iter_documents(self) -> list[Path]:
        self._refresh()
        if not self.root.exists():
            return []
        generated_files = self._generated_outputs()
        documents = []
        for path in self.root.rglob('*'):
            if not path.is_file():
                continue
            relative_parts = path.relative_to(self.root).parts
            if WORK_DIR_NAME in relative_parts:
                continue
            if path.resolve() in generated_files:
                continue
            if path.suffix.lower() in DOCUMENT_EXTENSIONS:
                documents.append(path)
        return sorted(documents, key=lambda item: (item.name.lower(), str(item).lower()))

    def list_dir(self, relative: str = '') -> tuple[list[Path], list[Path]]:


        base = self.root if not relative else self.policy.resolve_read(relative)
        if not base.is_dir():
            return [], []
        folders, docs = [], []
        for child in sorted(base.iterdir(),
                            key=lambda p: (p.is_file(), p.name.lower())):
            name = child.name
            if name == WORK_DIR_NAME or name.startswith('.'):
                continue
            if child.is_dir():
                folders.append(child)
            elif child.is_file():
                docs.append(child)
        return folders, docs

    def output_dir_for(self, source_path: str | os.PathLike[str]) -> Path:
        return Path(source_path).expanduser().resolve().parent

    def translated_path(self, source_path: str | os.PathLike[str], target_lang: str = 'zh-Hans') -> Path:
        from app.library.artifacts import ArtifactLayout
        source = Path(source_path).expanduser().resolve()
        suffix = '.tex' if source.suffix.lower() == '.pdf' else source.suffix or '.txt'
        return ArtifactLayout.for_source(source).translation_path(target_lang, suffix)

    def parse_dir_for(self, source_path: str | os.PathLike[str]) -> Path:
        from app.library.artifacts import ArtifactLayout
        source = Path(source_path).expanduser().resolve()
        return ArtifactLayout.for_source(source).parse_dir

    def file_state(self, path: str | os.PathLike[str]) -> dict:
        self._refresh()
        return self.state.get('files', {}).get(self.relative_path(path), {})

    @staticmethod
    def source_fingerprint(path: str | os.PathLike[str]) -> str:
        digest = hashlib.sha256()
        try:
            with open(path, 'rb') as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(block)
        except OSError:
            return ''
        return digest.hexdigest()

    def _source_file(self, path: str | os.PathLike[str]) -> Path | None:
        candidate = Path(path).expanduser()
        try:
            if candidate.is_absolute():
                return candidate.resolve()
            return (self.root / self.policy.validate_relative(str(path))).resolve()
        except (OSError, ValueError):
            return None

    def record_action(
        self,
        source_path: str | os.PathLike[str] | None,
        category: str,
        status: str,
        outputs: Iterable[str] = (),
        message: str = '',
        *,
        source_hash: str | None = None,
    ) -> None:
        if source_path is None:
            key = '_workspace'
            source = None
        else:
            source = self._source_file(source_path)
            key = self.relative_path(source_path)
        payload = {
            'status': status,
            'outputs': [str(item) for item in outputs if item],
            'message': message,
            'updated_at': now_stamp(),
        }
        if status == 'done' and source is not None:
            fingerprint = self.source_fingerprint(source) if source_hash is None else source_hash
            if fingerprint:
                payload['source_hash'] = fingerprint
            if fingerprint and source_hash is None:
                try:
                    stat = source.stat()
                except OSError:
                    stat = None
                if stat is not None:
                    payload['source_size'] = stat.st_size
                    payload['source_mtime_ns'] = stat.st_mtime_ns
        with file_lock(self.state_path):
            disk = self._load_state()
            files = disk.setdefault('files', {})
            entry = files.get(key)
            if not isinstance(entry, dict):
                entry = {}
                files[key] = entry
            entry[category] = payload
            disk['version'] = WORKSPACE_SCHEMA_VERSION
            disk['project_path'] = str(self.root)
            disk['updated_at'] = payload['updated_at']
            atomic_write_text(
                self.state_path,
                json.dumps(disk, ensure_ascii=False, indent=2),
            )
            self.state = disk
            self.migrated_from = None
            self._disk_signature = self._signature()

    def _output_exists(self, output: str) -> bool:
        candidate = self.resolve_output(output)
        if candidate is None:
            return False
        try:
            return candidate.exists()
        except OSError:
            return False

    def category_status(self, path: str | os.PathLike[str], category: str) -> str:
        entry = self.file_state(path).get(category, {})
        status = entry.get('status', '')
        if status == 'done':
            outputs = entry.get('outputs', [])
            if not outputs or not all(self._output_exists(output) for output in outputs):
                return '待更新'
            if self.relative_path(path) == '_workspace':
                return '已完成'
            recorded = entry.get('source_hash')
            if not recorded:
                return '待更新'
            source = self._source_file(path)
            current = self.source_fingerprint(source) if source is not None else ''
            if not current or current != recorded:
                return '待更新'
            return '已完成'
        if status == 'running':
            return '处理中'
        if status == 'error':
            return '失败'
        return '未处理'

    def summarize(self) -> dict[str, int]:
        documents = self.iter_documents()
        summary = {'documents': len(documents), 'processed': 0, 'errors': 0}
        for path in documents:
            states = self.file_state(path)
            if any(
                self.category_status(path, category) == '已完成'
                for category in PROCESSING_CATEGORIES
            ):
                summary['processed'] += 1
            if any(value.get('status') == 'error' for value in states.values() if isinstance(value, dict)):
                summary['errors'] += 1
        return summary
