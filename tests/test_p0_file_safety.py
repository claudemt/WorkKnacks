from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from app.core.osutils import move_no_clobber, rename_no_clobber
from app.core.path_policy import ProjectPathError, ProjectPathPolicy
from app.core.project_paths import ProjectPaths
from app.core.workspace import ProjectWorkspace
from app.library.entry import LibraryEntry


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _enable_backup(monkeypatch):
    monkeypatch.setenv('REALTIME_BACKUP', '1')


def _entry(title='测试', year=2020):
    from app.library.entry import Creator
    return LibraryEntry(title=title, year=year, creators=[Creator.from_any('张三')])


def test_undo_preserves_unrelated_new_file(tmp_path, monkeypatch):
    _enable_backup(monkeypatch)
    from app.library.history import HistoryStore

    root = tmp_path
    (root / 'doc.md').write_text('original', encoding='utf-8')
    hs = HistoryStore(root)
    hs.before_mutation([root / 'doc.md'])
    (root / 'doc.md').write_text('changed', encoding='utf-8')
    (root / 'unrelated.md').write_text('user data', encoding='utf-8')
    (root / 'folder').mkdir()
    (root / 'folder' / 'late.txt').write_text('late', encoding='utf-8')
    before = {p: _sha256(p) for p in (root / 'unrelated.md', root / 'folder' / 'late.txt')}

    hs.undo(None)

    assert (root / 'doc.md').read_text(encoding='utf-8') == 'original'
    for path, digest in before.items():
        assert path.exists() and _sha256(path) == digest


def test_undo_corrupt_or_missing_manifest_aborts_before_mutation(tmp_path, monkeypatch):
    _enable_backup(monkeypatch)
    from app.library.history import HistoryStore

    for damage in ('corrupt', 'missing'):
        root = tmp_path / damage
        root.mkdir()
        (root / 'doc.md').write_text('original', encoding='utf-8')
        hs = HistoryStore(root)
        entry = hs.before_mutation([root / 'doc.md'])
        (root / 'doc.md').write_text('mutated', encoding='utf-8')
        snap_dir = root / '.workknacks' / 'history' / entry['dir']
        manifest = snap_dir / 'manifest.json'
        if damage == 'corrupt':
            manifest.write_text('{not json', encoding='utf-8')
        else:
            manifest.unlink()

        with pytest.raises(RuntimeError):
            hs.undo(None)
        assert (root / 'doc.md').read_text(encoding='utf-8') == 'mutated'
        assert hs.can_undo() is True


def test_undo_missing_backup_does_not_pop_history(tmp_path, monkeypatch):
    _enable_backup(monkeypatch)
    from app.library.history import HistoryStore

    root = tmp_path
    (root / 'doc.md').write_text('original', encoding='utf-8')
    hs = HistoryStore(root)
    entry = hs.before_mutation([root / 'doc.md'])
    (root / 'doc.md').write_text('mutated', encoding='utf-8')
    snap_dir = root / '.workknacks' / 'history' / entry['dir']
    (snap_dir / 'files' / 'doc.md').unlink()

    with pytest.raises(RuntimeError):
        hs.undo(None)
    assert hs.can_undo() is True
    assert (root / 'doc.md').read_text(encoding='utf-8') == 'mutated'


def test_undo_conflict_preserves_user_edit(tmp_path, monkeypatch):
    _enable_backup(monkeypatch)
    from app.library.archive import archive_pdf
    from app.library.history import HistoryStore

    root = tmp_path
    (root / 'draft.pdf').write_bytes(b'%PDF-1.4 ORIGINAL')
    ProjectPaths.for_root(root).ensure()
    res = archive_pdf(root, root / 'draft.pdf', _entry())
    edited = res.pdf.read_bytes() + b'\n% user annotation after archive'
    res.pdf.write_bytes(edited)

    hs = HistoryStore(root)
    with pytest.raises(RuntimeError) as excinfo:
        hs.undo(None)
    assert '冲突' in str(excinfo.value)
    assert res.pdf.read_bytes() == edited
    assert not (root / 'draft.pdf').exists()
    assert hs.can_undo() is True


def test_corrupt_listing_is_ignored_and_never_deletes(tmp_path, monkeypatch):
    _enable_backup(monkeypatch)
    from app.library.history import HistoryStore

    root = tmp_path
    (root / 'doc.md').write_text('original', encoding='utf-8')
    hs = HistoryStore(root)
    entry = hs.before_mutation([root / 'doc.md'])
    (root / 'doc.md').write_text('changed', encoding='utf-8')
    (root / 'unrelated.md').write_text('user data', encoding='utf-8')
    snap_dir = root / '.workknacks' / 'history' / entry['dir']
    (snap_dir / 'listing.json').write_text('{broken', encoding='utf-8')

    hs.undo(None)
    assert (root / 'doc.md').read_text(encoding='utf-8') == 'original'
    assert (root / 'unrelated.md').read_text(encoding='utf-8') == 'user data'


def test_legacy_snapshot_never_bulk_deletes(tmp_path, monkeypatch):
    _enable_backup(monkeypatch)
    from app.library.history import HistoryStore

    root = tmp_path
    ProjectPaths.for_root(root).ensure()
    snap_dir = root / '.workknacks' / 'history' / 'snap-0001'
    (snap_dir / 'files').mkdir(parents=True)
    (snap_dir / 'files' / 'doc.md').write_text('old', encoding='utf-8')
    (snap_dir / 'manifest.json').write_text(
        json.dumps([{'rel': 'doc.md', 'existed': True, 'is_dir': False}]),
        encoding='utf-8',
    )
    (snap_dir / 'listing.json').write_text('[]', encoding='utf-8')
    entry = {
        'seq': 1,
        'baseline': True,
        'time': '2020-01-01T00:00:00',
        'paths': [{'rel': 'doc.md', 'existed': True, 'is_dir': False}],
        'dir': 'snap-0001',
        'group_id': 1,
    }
    (root / '.workknacks' / 'history' / 'history.json').write_text(
        json.dumps({'entries': [entry]}), encoding='utf-8',
    )
    (root / 'doc.md').write_text('mutated', encoding='utf-8')
    (root / 'unrelated.md').write_text('user data', encoding='utf-8')

    HistoryStore(root).undo(None)

    assert (root / 'doc.md').read_text(encoding='utf-8') == 'old'
    assert (root / 'unrelated.md').read_text(encoding='utf-8') == 'user data'


@pytest.mark.parametrize('bad', [
    '', '.', '..', '../evil.md', 'a/../b', 'a/./b', '/abs/path', 'C:/win', 'C:\\win',
    '\\\\server\\share\\x', 'a\x00b', 'con', 'nul.txt', 'a/aux.md', 'trailing.', 'space ',
    'ads:stream', 'a<b>',
])
def test_path_policy_rejects_dangerous_relative_paths(tmp_path, bad):
    policy = ProjectPathPolicy.for_root(tmp_path)
    with pytest.raises(ProjectPathError):
        policy.validate_relative(bad)
    with pytest.raises(ProjectPathError):
        policy.validate_manifest_path(bad)


def test_path_policy_rejects_absolute_outside_and_symlink_escape(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'x.txt').write_text('x', encoding='utf-8')
    policy = ProjectPathPolicy.for_root(project)

    with pytest.raises(ProjectPathError):
        policy.resolve_read(outside / 'x.txt')
    with pytest.raises(ProjectPathError):
        policy.resolve_write(outside / 'new.txt')
    with pytest.raises(ProjectPathError):
        policy.resolve_write(project / 'sub' / '..' / '..' / 'evil.txt')

    link = project / 'link'
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('当前环境不允许创建符号链接')
    with pytest.raises(ProjectPathError):
        policy.resolve_write('link/x.txt')
    assert policy.validate_relative('sub/ok.md') == 'sub/ok.md'


def test_workspace_rejects_paths_escaping_root(tmp_path):
    project = tmp_path / 'project'
    workspace = ProjectWorkspace(project).ensure()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'x.txt').write_text('x', encoding='utf-8')

    with pytest.raises(ValueError):
        workspace.relative_path(outside / 'x.txt')
    with pytest.raises(ValueError):
        workspace.absolute_path('../x.txt')
    with pytest.raises(ValueError):
        workspace.list_dir('..')
    assert workspace.absolute_path('sub/a.txt') == project / 'sub' / 'a.txt'


def test_history_rejects_manifest_path_escape_before_mutation(tmp_path, monkeypatch):
    _enable_backup(monkeypatch)
    from app.library.history import HistoryStore

    root = tmp_path / 'project'
    root.mkdir()
    (root / 'doc.md').write_text('original', encoding='utf-8')
    outside = tmp_path / 'outside.md'
    outside.write_text('untouchable', encoding='utf-8')
    hs = HistoryStore(root)
    entry = hs.before_mutation([root / 'doc.md'])
    snap_dir = root / '.workknacks' / 'history' / entry['dir']
    manifest = json.loads((snap_dir / 'manifest.json').read_text(encoding='utf-8'))
    for rec in manifest:
        if rec.get('rel') == 'doc.md':
            rec['rel'] = '../outside.md'
    (snap_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    (root / 'doc.md').write_text('mutated', encoding='utf-8')

    with pytest.raises(RuntimeError):
        hs.undo(None)
    assert outside.read_text(encoding='utf-8') == 'untouchable'
    assert (root / 'doc.md').read_text(encoding='utf-8') == 'mutated'
    assert hs.can_undo() is True


def test_archive_rejects_source_and_index_folder_outside_root(tmp_path):
    from app.library.archive import archive_pdf, rename_archived_entry

    project = tmp_path / 'project'
    project.mkdir()
    outside_pdf = tmp_path / 'outside.pdf'
    outside_pdf.write_bytes(b'%PDF-1.4 OUTSIDE')
    with pytest.raises(ValueError):
        archive_pdf(project, outside_pdf, _entry())

    entry = LibraryEntry(title='X')
    entry.folder = '..'
    entry.files['pdf'] = 'x.pdf'
    with pytest.raises(ValueError):
        rename_archived_entry(project, entry)


def _persistent_state_files(root: Path) -> list[Path]:
    internal = root / '.workknacks'
    files = []
    for folder in ('state', 'sessions', 'backups', 'history'):
        for path in (internal / folder).rglob('*'):
            if path.is_file():
                files.append(path)
    return files


def test_cache_cleanup_preserves_persistent_state_sha256(tmp_path):
    from app.library.index import LibraryIndex

    root = tmp_path
    workspace = ProjectWorkspace(root).ensure()
    index = LibraryIndex(root)
    index.upsert(LibraryEntry(title='保留条目'))
    workspace.record_action(root / 'paper.pdf', 'parse', 'done', outputs=['out/main.tex'])
    workspace.paths.agent_config.write_text('{"model": "keep"}', encoding='utf-8')
    workspace.progress_path.write_text('{}', encoding='utf-8')
    workspace.usage_path.write_text('{"tokens": 1}', encoding='utf-8')
    (workspace.session_dir / 's1.json').write_text('{"session": 1}', encoding='utf-8')
    (workspace.backup_dir / 'b1').mkdir()
    (workspace.backup_dir / 'b1' / 'paper.md').write_text('backup', encoding='utf-8')
    history_file = workspace.paths.history / 'history.json'
    history_file.write_text('{"entries": []}', encoding='utf-8')
    cache_file = workspace.paths.cache_file('metadata', 'query-key')
    cache_file.write_bytes(b'cached')
    (workspace.paths.cache / 'other').mkdir()
    (workspace.paths.cache / 'other' / 'x.bin').write_bytes(b'x' * 16)

    state_files = _persistent_state_files(root)
    assert state_files
    before = {path: _sha256(path) for path in state_files}

    report = workspace.paths.wipe_cache()

    after = {path: _sha256(path) for path in state_files}
    assert before == after
    assert not cache_file.exists()
    assert not (workspace.paths.cache / 'other').exists()
    assert report['deleted_files'] == 2
    assert report['deleted_dirs'] >= 1
    assert report['failed_paths'] == []


def test_cache_cleanup_reports_failures_instead_of_faking_success(tmp_path, monkeypatch):
    import app.core.project_paths as project_paths

    workspace = ProjectWorkspace(tmp_path).ensure()
    locked = workspace.paths.cache_file('metadata', 'locked')
    locked.write_bytes(b'data')
    real_delete = project_paths._delete_file

    def deny(path):
        if Path(path).name == locked.name:
            raise PermissionError('locked by another task')
        return real_delete(path)

    monkeypatch.setattr(project_paths, '_delete_file', deny)
    report = workspace.paths.wipe_cache()

    assert locked.exists()
    assert report['deleted_files'] == 0
    assert any(Path(item).name == locked.name for item in report['failed_paths'])


def test_archive_does_not_overwrite_existing_same_folder_pdf(tmp_path):
    from app.library.archive import archive_pdf

    root = tmp_path / 'project'
    folder = root / 'Paper'
    folder.mkdir(parents=True)
    old_pdf = folder / 'Paper.pdf'
    old_pdf.write_bytes(b'%PDF-1.4 OLD USER FILE')
    draft = folder / 'draft.pdf'
    draft.write_bytes(b'%PDF-1.4 NEW DRAFT')
    ProjectPaths.for_root(root).ensure()

    res = archive_pdf(root, draft, LibraryEntry(title='Paper'), template='{{ title }}')

    assert old_pdf.read_bytes() == b'%PDF-1.4 OLD USER FILE'
    assert res.folder != folder
    assert res.folder.exists()
    assert res.pdf.read_bytes() == b'%PDF-1.4 NEW DRAFT'
    assert not draft.exists()


def test_resolve_target_never_returns_existing_foreign_pdf(tmp_path):
    from app.library.archive import _resolve_target

    root = tmp_path
    folder = root / 'Paper'
    folder.mkdir()
    (folder / 'Paper.pdf').write_bytes(b'%PDF-1.4 OLD')
    source = folder / 'draft.pdf'
    source.write_bytes(b'%PDF-1.4 NEW')

    target_folder, target_pdf, _idx = _resolve_target(root, 'Paper', source)

    assert target_folder != folder
    assert not target_pdf.exists()


def test_move_no_clobber_never_overwrites(tmp_path):
    src = tmp_path / 'src.pdf'
    dst = tmp_path / 'dst.pdf'
    src.write_bytes(b'new')
    dst.write_bytes(b'old')

    with pytest.raises(FileExistsError):
        move_no_clobber(src, dst)
    assert src.read_bytes() == b'new'
    assert dst.read_bytes() == b'old'

    other = tmp_path / 'other.pdf'
    move_no_clobber(src, other)
    assert not src.exists()
    assert other.read_bytes() == b'new'


def test_rename_no_clobber_refuses_existing_target(tmp_path):
    a = tmp_path / 'a.md'
    b = tmp_path / 'b.md'
    a.write_text('a', encoding='utf-8')
    b.write_text('b', encoding='utf-8')

    with pytest.raises(FileExistsError):
        rename_no_clobber(a, b)
    assert a.read_text(encoding='utf-8') == 'a'
    assert b.read_text(encoding='utf-8') == 'b'

    c = tmp_path / 'c.md'
    rename_no_clobber(a, c)
    assert not a.exists()
    assert c.read_text(encoding='utf-8') == 'a'
