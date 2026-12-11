from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import app.agent.agent as agent_module
from app.agent.agent import PendingChange, ProjectAgent
from app.agent.claude_cli import minimal_child_env
from app.agent.task import TaskContext


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _make_file_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip('当前环境无法创建文件符号链接')
    if not link.exists():
        pytest.skip('符号链接未生效')


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == 'nt':
        result = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
            capture_output=True, text=True,
        )
        if result.returncode != 0 or not link.exists():
            pytest.skip('当前环境无法创建 junction')
        return
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('当前环境无法创建目录符号链接')


def test_oversize_shadow_file_is_blocked_not_delete(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    _write(root / 'paper.txt', b'old')
    shadow = root / '.workknacks' / 'tmp' / 'agent-worktree'
    shadow.mkdir(parents=True)

    manifest = agent_module._build_shadow(root, shadow)
    assert 'paper.txt' in manifest

    (shadow / 'paper.txt').write_bytes(b'x' * (agent_module.MAX_SHADOW_TEXT_BYTES + 1))
    changes = agent_module._collect_changes(root, shadow, manifest)

    paper = [change for change in changes if change.relative_path == 'paper.txt']
    assert len(paper) == 1
    assert paper[0].kind == 'blocked'
    assert 'MiB' in paper[0].reason
    assert not any(change.kind == 'delete' for change in changes)


def test_unreadable_shadow_file_is_blocked_not_delete(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    _write(root / 'note.txt', b'old')
    shadow = root / '.workknacks' / 'tmp' / 'agent-worktree'
    shadow.mkdir(parents=True)

    manifest = agent_module._build_shadow(root, shadow)
    assert 'note.txt' in manifest
    (shadow / 'note.txt').write_bytes(b'new')

    def boom(path: Path) -> bytes:
        raise OSError('injected read failure')

    monkeypatch.setattr(agent_module, '_read_shadow_bytes', boom)
    changes = agent_module._collect_changes(root, shadow, manifest)

    note = [change for change in changes if change.relative_path == 'note.txt']
    assert len(note) == 1
    assert note[0].kind == 'blocked'
    assert '读取失败' in note[0].reason
    assert not any(change.kind == 'delete' for change in changes)


def test_missing_shadow_file_is_delete(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    _write(root / 'note.txt', b'old')
    shadow = root / '.workknacks' / 'tmp' / 'agent-worktree'
    shadow.mkdir(parents=True)

    manifest = agent_module._build_shadow(root, shadow)
    (shadow / 'note.txt').unlink()
    changes = agent_module._collect_changes(root, shadow, manifest)
    kinds = {change.relative_path: change.kind for change in changes}
    assert kinds.get('note.txt') == 'delete'


def test_file_symlink_inside_project_is_not_copied(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    outside = tmp_path / 'outside-secret.txt'
    _write(outside, b'TOP-SECRET-BYTES')
    _make_file_link(root / 'link.txt', outside)
    shadow = root / '.workknacks' / 'tmp' / 'agent-worktree'
    shadow.mkdir(parents=True)

    manifest = agent_module._build_shadow(root, shadow)
    assert 'link.txt' not in manifest
    assert not (shadow / 'link.txt').exists()
    for path in shadow.rglob('*'):
        if path.is_file():
            assert b'TOP-SECRET-BYTES' not in path.read_bytes()


def test_linked_directory_is_not_traversed(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    outside_dir = tmp_path / 'outside-dir'
    _write(outside_dir / 'secret.md', b'OUTSIDE-DIR-SECRET')
    _make_dir_link(root / 'extlink', outside_dir)
    shadow = root / '.workknacks' / 'tmp' / 'agent-worktree'
    shadow.mkdir(parents=True)

    manifest = agent_module._build_shadow(root, shadow)
    assert not any(rel.startswith('extlink/') for rel in manifest)
    assert not (shadow / 'extlink' / 'secret.md').exists()


def test_symlink_created_in_shadow_is_blocked(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    _write(root / 'x.txt', b'old')
    shadow = root / '.workknacks' / 'tmp' / 'agent-worktree'
    shadow.mkdir(parents=True)
    manifest = agent_module._build_shadow(root, shadow)
    assert 'x.txt' in manifest

    outside = tmp_path / 'secret.txt'
    _write(outside, b'OUTSIDE-SECRET')
    (shadow / 'x.txt').unlink()
    _make_file_link(shadow / 'x.txt', outside)

    changes = agent_module._collect_changes(root, shadow, manifest)
    entry = [change for change in changes if change.relative_path == 'x.txt']
    assert len(entry) == 1
    assert entry[0].kind == 'blocked'
    assert '链接' in entry[0].reason


def test_minimal_child_env_excludes_unrelated_secrets():
    base = {
        'PATH': 'C:/tools/bin',
        'SystemRoot': 'C:/Windows',
        'USERPROFILE': 'C:/Users/u',
        'OPENAI_API_KEY': 'should-not-leak',
        'AWS_SECRET_ACCESS_KEY': 'should-not-leak',
        'GITHUB_TOKEN': 'should-not-leak',
        'ANTHROPIC_API_KEY': 'claude-credential',
        'ANTHROPIC_BASE_URL': 'https://example.invalid',
        'CLAUDE_CONFIG_DIR': 'C:/Users/u/.claude',
    }
    env = minimal_child_env(base)
    assert env['PATH'] == 'C:/tools/bin'
    assert env['SystemRoot'] == 'C:/Windows'
    assert env['USERPROFILE'] == 'C:/Users/u'
    assert env['ANTHROPIC_API_KEY'] == 'claude-credential'
    assert env['CLAUDE_CONFIG_DIR'] == 'C:/Users/u/.claude'
    assert 'OPENAI_API_KEY' not in env
    assert 'AWS_SECRET_ACCESS_KEY' not in env
    assert 'GITHUB_TOKEN' not in env


def test_task_context_binds_original_project(tmp_path):
    root_a = tmp_path / 'a'
    root_b = tmp_path / 'b'
    _write(root_a / 'same.md', b'old')
    _write(root_b / 'same.md', b'old')
    agent_a = ProjectAgent(root_a)
    agent_b = ProjectAgent(root_b)

    context = TaskContext.create(agent_a, generation=1, session_id=None)
    assert context.matches(project_root=root_a, generation=1)
    assert not context.matches(project_root=root_b, generation=1)
    assert not context.matches(project_root=root_a, generation=2)
    assert not context.matches(project_root=None, generation=1)

    context.agent.apply_changes([PendingChange('same.md', 'modify', b'old', b'new')])
    assert (root_a / 'same.md').read_bytes() == b'new'
    assert (root_b / 'same.md').read_bytes() == b'old'
    assert agent_b.latest_backup() is None
