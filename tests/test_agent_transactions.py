from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import app.agent.agent as agent_module
from app.agent.agent import PendingChange, ProjectAgent


def _root(tmp_path: Path) -> Path:
    root = tmp_path / 'project'
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _agent(root: Path) -> ProjectAgent:
    return ProjectAgent(root)


def _state(backup: Path) -> dict:
    return json.loads((backup / 'meta' / 'state.json').read_text(encoding='utf-8'))


def test_modify_conflict_rolls_back_entire_transaction(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old-a')
    _write(root / 'b.md', b'old-b')
    agent = _agent(root)

    changes = [
        PendingChange('a.md', 'modify', b'old-a', b'new-a'),
        PendingChange('b.md', 'modify', b'stale-b', b'new-b'),
    ]
    with pytest.raises(RuntimeError, match='外部修改'):
        agent.apply_changes(changes)

    assert (root / 'a.md').read_bytes() == b'old-a'
    assert (root / 'b.md').read_bytes() == b'old-b'
    assert list((root / '.workknacks' / 'backups').iterdir()) == []


def test_second_replace_failure_rolls_back_first(tmp_path, monkeypatch):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old-a')
    _write(root / 'b.md', b'old-b')
    agent = _agent(root)
    real_replace = os.replace
    failing_target = (root / 'b.md').resolve()

    def flaky_replace(src, dst):
        try:
            target = Path(dst).resolve()
        except OSError:
            target = Path(dst)
        if target == failing_target:
            raise PermissionError('injected replace failure')
        return real_replace(src, dst)

    monkeypatch.setattr(agent_module.os, 'replace', flaky_replace)
    with pytest.raises(RuntimeError, match='回滚'):
        agent.apply_changes([
            PendingChange('a.md', 'modify', b'old-a', b'new-a'),
            PendingChange('b.md', 'modify', b'old-b', b'new-b'),
        ])

    assert (root / 'a.md').read_bytes() == b'old-a'
    assert (root / 'b.md').read_bytes() == b'old-b'
    leftovers = [p.name for p in root.iterdir() if '.wkstage-' in p.name]
    assert leftovers == []
    backups = list((root / '.workknacks' / 'backups').iterdir())
    assert len(backups) == 1
    assert _state(backups[0])['state'] == 'rolled_back'


def test_late_edit_preserves_user_file_and_rolls_back_earlier_change(tmp_path, monkeypatch):
    root = _root(tmp_path)
    _write(root / 'a.md', b'before-a')
    _write(root / 'b.md', b'before-b')
    agent = _agent(root)
    original_apply = agent._apply_op

    def apply(op):
        original_apply(op)
        if op['rel'] == 'a.md':
            (root / 'b.md').write_bytes(b'user edit')

    monkeypatch.setattr(agent, '_apply_op', apply)
    with pytest.raises(RuntimeError, match='外部修改'):
        agent.apply_changes([
            PendingChange('a.md', 'modify', b'before-a', b'after-a'),
            PendingChange('b.md', 'modify', b'before-b', b'after-b'),
        ])

    assert (root / 'a.md').read_bytes() == b'before-a'
    assert (root / 'b.md').read_bytes() == b'user edit'
    backup, = agent.paths.backups.iterdir()
    assert _state(backup)['state'] == 'rolled_back'
    assert not (backup / 'staging').exists()


def test_create_never_overwrites_concurrently_created_file(tmp_path, monkeypatch):
    root = _root(tmp_path)
    agent = _agent(root)
    target = root / 'new.md'
    method = 'rename' if os.name == 'nt' else 'link'
    original = getattr(os, method)

    def publish(source, destination):
        if Path(destination) == target:
            target.write_bytes(b'same result')
        return original(source, destination)

    monkeypatch.setattr(agent_module.os, method, publish)
    with pytest.raises(RuntimeError, match='已回滚'):
        agent.apply_changes([PendingChange('new.md', 'create', None, b'same result')])

    assert target.read_bytes() == b'same result'
    backup, = agent.paths.backups.iterdir()
    assert _state(backup)['state'] == 'rolled_back'
    assert not (backup / 'staging').exists()


def test_duplicate_and_casefold_changes_rejected(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old')
    agent = _agent(root)

    with pytest.raises(RuntimeError, match='重复'):
        agent.apply_changes([
            PendingChange('a.md', 'modify', b'old', b'one'),
            PendingChange('a.md', 'modify', b'old', b'two'),
        ])
    with pytest.raises(RuntimeError, match='重复'):
        agent.apply_changes([
            PendingChange('a.md', 'modify', b'old', b'one'),
            PendingChange('A.md', 'modify', b'old', b'two'),
        ])
    assert (root / 'a.md').read_bytes() == b'old'
    assert list((root / '.workknacks' / 'backups').iterdir()) == []


def test_create_conflict_and_blocked_change_are_refused_before_writes(tmp_path):
    root = _root(tmp_path)
    _write(root / 'exists.md', b'user')
    agent = _agent(root)

    with pytest.raises(RuntimeError, match='已出现'):
        agent.apply_changes([PendingChange('exists.md', 'create', None, b'ai')])
    assert (root / 'exists.md').read_bytes() == b'user'

    with pytest.raises(RuntimeError, match='未能完整收集'):
        agent.apply_changes([PendingChange('exists.md', 'blocked', b'user', None, '超过限制')])
    assert (root / 'exists.md').read_bytes() == b'user'
    assert list((root / '.workknacks' / 'backups').iterdir()) == []


def test_undo_refuses_to_overwrite_user_edit(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old')
    agent = _agent(root)
    backup = agent.apply_changes([PendingChange('a.md', 'modify', b'old', b'ai-write')])
    assert (root / 'a.md').read_bytes() == b'ai-write'

    (root / 'a.md').write_bytes(b'user-edit')
    with pytest.raises(RuntimeError, match='撤销冲突'):
        agent.undo_backup(backup)
    assert (root / 'a.md').read_bytes() == b'user-edit'
    assert _state(backup)['state'] == 'committed'

    assert agent.latest_backup() == backup


def test_undo_rechecks_next_file_and_can_resume(tmp_path, monkeypatch):
    root = _root(tmp_path)
    first, second = root / 'a.md', root / 'b.md'
    _write(first, b'old-a')
    _write(second, b'old-b')
    agent = _agent(root)
    backup = agent.apply_changes([
        PendingChange('a.md', 'modify', b'old-a', b'new-a'),
        PendingChange('b.md', 'modify', b'old-b', b'new-b'),
    ])
    write_state = agent_module._write_transaction_state

    def change_after_preflight(txn, state, **kwargs):
        write_state(txn, state, **kwargs)
        if state == 'undoing' and kwargs.get('applying') == 'a.md':
            first.write_bytes(b'user edit')

    with monkeypatch.context() as context:
        context.setattr(agent_module, '_write_transaction_state', change_after_preflight)
        with pytest.raises(RuntimeError, match='撤销冲突'):
            agent.undo_backup(backup)

    assert first.read_bytes() == b'user edit'
    assert second.read_bytes() == b'old-b'
    assert _state(backup)['state'] == 'undoing'
    assert not (backup / 'staging').exists()
    first.write_bytes(b'new-a')
    assert agent.undo_backup(backup) == ['a.md']
    assert _state(backup)['state'] == 'undone'


def test_undo_delete_never_overwrites_concurrently_restored_file(tmp_path, monkeypatch):
    root = _root(tmp_path)
    target = root / 'gone.md'
    _write(target, b'old')
    agent = _agent(root)
    backup = agent.apply_changes([PendingChange('gone.md', 'delete', b'old', None)])
    publish = agent_module._publish_new_file

    def restore_during_publish(stage, destination):
        target.write_bytes(b'user restored')
        publish(stage, destination)

    monkeypatch.setattr(agent_module, '_publish_new_file', restore_during_publish)
    with pytest.raises(RuntimeError, match='撤销冲突'):
        agent.undo_backup(backup)
    assert target.read_bytes() == b'user restored'
    assert not (backup / 'staging').exists()


def test_undo_is_idempotent(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old')
    _write(root / 'gone.md', b'bye')
    agent = _agent(root)
    backup = agent.apply_changes([
        PendingChange('a.md', 'modify', b'old', b'new'),
        PendingChange('gone.md', 'delete', b'bye', None),
        PendingChange('fresh.md', 'create', None, b'fresh'),
    ])
    assert (root / 'a.md').read_bytes() == b'new'
    assert not (root / 'gone.md').exists()

    restored = agent.undo_backup(backup)
    assert sorted(restored) == ['a.md', 'fresh.md', 'gone.md']
    assert (root / 'a.md').read_bytes() == b'old'
    assert (root / 'gone.md').read_bytes() == b'bye'
    assert not (root / 'fresh.md').exists()
    assert _state(backup)['state'] == 'undone'

    assert agent.undo_backup(backup) == []
    assert (root / 'a.md').read_bytes() == b'old'
    assert (root / 'gone.md').read_bytes() == b'bye'


def test_undo_create_conflict_preserves_user_edit(tmp_path):
    root = _root(tmp_path)
    agent = _agent(root)
    backup = agent.apply_changes([PendingChange('new.md', 'create', None, b'ai')])
    (root / 'new.md').write_bytes(b'user-edit')

    with pytest.raises(RuntimeError, match='撤销冲突'):
        agent.undo_backup(backup)
    assert (root / 'new.md').read_bytes() == b'user-edit'


def test_undo_recreated_file_conflict(tmp_path):
    root = _root(tmp_path)
    _write(root / 'gone.md', b'old')
    agent = _agent(root)
    backup = agent.apply_changes([PendingChange('gone.md', 'delete', b'old', None)])
    (root / 'gone.md').write_bytes(b'user-recreated')

    with pytest.raises(RuntimeError, match='撤销冲突'):
        agent.undo_backup(backup)
    assert (root / 'gone.md').read_bytes() == b'user-recreated'


def test_latest_backup_skips_undone_transactions(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'a0')
    _write(root / 'b.md', b'b0')
    agent = _agent(root)
    first = agent.apply_changes([PendingChange('a.md', 'modify', b'a0', b'a1')])
    second = agent.apply_changes([PendingChange('b.md', 'modify', b'b0', b'b1')])
    assert first != second

    agent.undo_backup(second)
    assert agent.latest_backup() == first
    assert agent.latest_backup(include_undone=True) == second

    agent.undo_backup()
    assert (root / 'a.md').read_bytes() == b'a0'
    assert agent.latest_backup() is None


def test_undo_rejects_foreign_backup_root(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old')
    agent = _agent(root)
    backup = agent.apply_changes([PendingChange('a.md', 'modify', b'old', b'new')])

    foreign = tmp_path / 'elsewhere' / backup.name
    (foreign / 'meta').mkdir(parents=True)
    (foreign / 'meta' / 'manifest.json').write_bytes(
        (backup / 'meta' / 'manifest.json').read_bytes()
    )
    (foreign / 'meta' / 'state.json').write_bytes((backup / 'meta' / 'state.json').read_bytes())
    (foreign / 'files').mkdir()
    (foreign / 'files' / 'a.md').write_bytes(b'old')

    with pytest.raises(RuntimeError, match='当前项目'):
        agent.undo_backup(foreign)
    assert (root / 'a.md').read_bytes() == b'new'


def test_legacy_backup_is_not_pretended_recoverable(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'current')
    agent = _agent(root)
    legacy = root / '.workknacks' / 'backups' / '20200101-000000-000000'
    legacy.mkdir(parents=True)
    (legacy / 'manifest.json').write_text(
        json.dumps({'changes': [{'path': 'a.md', 'kind': 'modify'}]}),
        encoding='utf-8',
    )
    (legacy / 'a.md').write_bytes(b'backup-copy')

    assert agent.latest_backup() is None
    with pytest.raises(RuntimeError, match='旧版'):
        agent.undo_backup(legacy)
    assert (root / 'a.md').read_bytes() == b'current'


def test_user_manifest_json_roundtrips_exactly(tmp_path):
    root = _root(tmp_path)
    old = b'{"user": true, "name": "manifest"}'
    new = b'{"user": false, "name": "manifest"}'
    _write(root / 'manifest.json', old)
    agent = _agent(root)

    backup = agent.apply_changes([PendingChange('manifest.json', 'modify', old, new)])
    assert (root / 'manifest.json').read_bytes() == new
    assert (backup / 'files' / 'manifest.json').read_bytes() == old
    meta = json.loads((backup / 'meta' / 'manifest.json').read_text(encoding='utf-8'))
    assert meta['schema'] == 2
    assert meta['changes'][0]['path'] == 'manifest.json'
    assert meta['changes'][0]['blob'] == 'files/manifest.json'

    restored = agent.undo_backup(backup)
    assert restored == ['manifest.json']
    assert (root / 'manifest.json').read_bytes() == old


def test_user_files_named_like_internal_layout_do_not_collide(tmp_path):
    root = _root(tmp_path)
    _write(root / 'UNDONE', b'user-undone')
    _write(root / 'files' / 'note.md', b'user-files-note')
    _write(root / 'meta' / 'data.json', b'user-meta')
    agent = _agent(root)

    backup = agent.apply_changes([
        PendingChange('UNDONE', 'modify', b'user-undone', b'ai-undone'),
        PendingChange('files/note.md', 'modify', b'user-files-note', b'ai-files-note'),
        PendingChange('meta/data.json', 'modify', b'user-meta', b'ai-meta'),
    ])
    assert (backup / 'files' / 'UNDONE').read_bytes() == b'user-undone'
    assert (backup / 'files' / 'files' / 'note.md').read_bytes() == b'user-files-note'
    assert (backup / 'files' / 'meta' / 'data.json').read_bytes() == b'user-meta'
    assert (backup / 'meta' / 'manifest.json').exists()

    agent.undo_backup(backup)
    assert (root / 'UNDONE').read_bytes() == b'user-undone'
    assert (root / 'files' / 'note.md').read_bytes() == b'user-files-note'
    assert (root / 'meta' / 'data.json').read_bytes() == b'user-meta'


def test_apply_does_not_clobber_user_file_with_temp_name(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old')
    _write(root / 'a.md.workknacks.tmp', b'user-owned')
    agent = _agent(root)

    agent.apply_changes([PendingChange('a.md', 'modify', b'old', b'new')])
    assert (root / 'a.md').read_bytes() == b'new'
    assert (root / 'a.md.workknacks.tmp').read_bytes() == b'user-owned'
    assert [p.name for p in root.iterdir() if '.wkstage-' in p.name] == []


def test_state_saves_do_not_clobber_legacy_tmp_names(tmp_path):
    from app.agent.config import AgentConfig
    from app.agent.session import SessionStore
    from app.core.workspace import ProjectWorkspace
    from app.library.index import LibraryIndex

    root = _root(tmp_path)
    workspace = ProjectWorkspace(root).ensure()
    state_dir = root / '.workknacks' / 'state'
    (state_dir / 'workspace.tmp').write_bytes(b'keep-workspace-tmp')
    workspace.save()
    assert (state_dir / 'workspace.tmp').read_bytes() == b'keep-workspace-tmp'

    (state_dir / 'index.json.tmp').write_bytes(b'keep-index-tmp')
    LibraryIndex(root).save()
    assert (state_dir / 'index.json.tmp').read_bytes() == b'keep-index-tmp'

    (state_dir / 'agent.json.tmp').write_bytes(b'keep-agent-tmp')
    AgentConfig(root).save()
    assert (state_dir / 'agent.json.tmp').read_bytes() == b'keep-agent-tmp'

    sessions_dir = root / '.workknacks' / 'sessions'
    sessions_dir.mkdir(parents=True, exist_ok=True)
    (sessions_dir / 'index.json.tmp').write_bytes(b'keep-session-tmp')
    SessionStore(root).create('t')
    assert (sessions_dir / 'index.json.tmp').read_bytes() == b'keep-session-tmp'


def test_crash_journal_recovery_rolls_forward_to_before_state(tmp_path):
    root = _root(tmp_path)
    _write(root / 'a.md', b'old')
    agent = _agent(root)
    backup = agent.apply_changes([PendingChange('a.md', 'modify', b'old', b'new')])
    assert (root / 'a.md').read_bytes() == b'new'

    journal = _state(backup)
    journal.update({'state': 'committing', 'completed': ['a.md'], 'applying': None})
    (backup / 'meta' / 'state.json').write_text(json.dumps(journal), encoding='utf-8')

    agent._recover_transactions_locked()
    assert (root / 'a.md').read_bytes() == b'old'
    assert _state(backup)['state'] == 'rolled_back'
    assert agent.latest_backup() is None
