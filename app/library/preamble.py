from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.core.atomic_io import atomic_write_bytes


BUNDLED_PREAMBLE_DIR = Path(__file__).resolve().parents[1] / 'preamble_assets'
PREAMBLE_FILENAMES = ('preamble.tex', 'preamble.py')
_META_NAME = 'preamble.json'


def _meta_path(root: str | Path) -> Path:
    return Path(root).expanduser().resolve() / '.workknacks' / 'state' / _META_NAME


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_meta(root: str | Path) -> dict:
    try:
        data = json.loads(_meta_path(root).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'version': 1, 'files': {}}
    if not isinstance(data, dict) or not isinstance(data.get('files'), dict):
        return {'version': 1, 'files': {}}
    data.setdefault('version', 1)
    return data


def _write_meta(root: str | Path, meta: dict) -> None:
    path = _meta_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(path, json.dumps(meta, ensure_ascii=False, indent=2).encode('utf-8'))


def bundled_preamble_files() -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    if not BUNDLED_PREAMBLE_DIR.is_dir():
        return files
    for name in PREAMBLE_FILENAMES:
        path = BUNDLED_PREAMBLE_DIR / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            files[name] = path.read_bytes()
        except OSError:
            continue
    return files


def ensure_project_preamble(root: str | Path, *, overwrite: bool = False) -> Path:
    """Provision ``preamble.tex`` and ``preamble.py`` at the project root.

    Existing files the user edited are preserved. Bundled upgrades overwrite
    only untouched copies, using the manifest under ``.workknacks/state``.
    """
    root_path = Path(root).expanduser().resolve()
    bundled = bundled_preamble_files()
    meta = _read_meta(root_path)
    records = meta.setdefault('files', {})
    changed = False
    for rel, bundled_bytes in bundled.items():
        bundled_hash = _sha256(bundled_bytes)
        target = root_path / rel
        record = records.get(rel)
        if not isinstance(record, dict):
            record = None
        if not target.exists():
            atomic_write_bytes(target, bundled_bytes)
            records[rel] = {'hash': bundled_hash, 'version': bundled_hash[:12], 'customized': False}
            changed = True
            continue
        try:
            current = target.read_bytes()
        except OSError:
            continue
        current_hash = _sha256(current)
        if overwrite:
            if current_hash != bundled_hash:
                atomic_write_bytes(target, bundled_bytes)
                changed = True
            records[rel] = {'hash': bundled_hash, 'version': bundled_hash[:12], 'customized': False}
            changed = True
            continue
        if record is None:
            records[rel] = {'hash': current_hash, 'version': '', 'customized': current_hash != bundled_hash}
            changed = True
            continue
        if record.get('customized'):
            continue
        if current_hash != str(record.get('hash') or ''):
            record['customized'] = True
            record['hash'] = current_hash
            changed = True
            continue
        if current_hash != bundled_hash:
            atomic_write_bytes(target, bundled_bytes)
            record['hash'] = bundled_hash
            record['version'] = bundled_hash[:12]
            record['customized'] = False
            changed = True
    if changed:
        _write_meta(root_path, meta)
    return root_path
