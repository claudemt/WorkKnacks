from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent.agent import _safe_target
from app.agent.skills import SkillSpec, list_skills
from app.library import preamble as preamble_mod
from app.library.preamble import ensure_project_preamble
from app.library.reproduce import run_reproduce_changes


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    return home


def test_ensure_project_preamble_provisions_and_preserves_customizations(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    ensure_project_preamble(root)
    assert (root / 'preamble.tex').read_bytes() == (
        preamble_mod.BUNDLED_PREAMBLE_DIR / 'preamble.tex'
    ).read_bytes()
    assert (root / 'preamble.py').read_bytes() == (
        preamble_mod.BUNDLED_PREAMBLE_DIR / 'preamble.py'
    ).read_bytes()
    assert not (root / 'preamble').exists()
    assert set(preamble_mod.bundled_preamble_files()) == {'preamble.tex', 'preamble.py'}
    meta = json.loads((root / '.workknacks' / 'state' / 'preamble.json').read_text(encoding='utf-8'))
    assert set(meta['files']) == {'preamble.tex', 'preamble.py'}
    assert meta['files']['preamble.tex']['customized'] is False

    custom = tmp_path / 'custom'
    custom.mkdir()
    monkeypatch.setattr(
        preamble_mod, 'bundled_preamble_files',
        lambda: {'preamble.tex': b'bundled tex v1\n', 'preamble.py': b'bundled py v1\n'},
    )
    ensure_project_preamble(custom)
    (custom / 'preamble.tex').write_text('user-owned template\n', encoding='utf-8')
    monkeypatch.setattr(
        preamble_mod, 'bundled_preamble_files',
        lambda: {'preamble.tex': b'bundled tex v2\n', 'preamble.py': b'bundled py v2\n'},
    )
    ensure_project_preamble(custom)
    assert (custom / 'preamble.tex').read_text(encoding='utf-8') == 'user-owned template\n'
    assert (custom / 'preamble.py').read_bytes() == b'bundled py v2\n'
    records = json.loads(
        (custom / '.workknacks' / 'state' / 'preamble.json').read_text(encoding='utf-8')
    )['files']
    assert records['preamble.tex']['customized'] is True
    assert records['preamble.py']['customized'] is False


def test_reproduce_skill_is_bundled_with_write_tools(tmp_path, fake_home):
    project = tmp_path / 'project'
    project.mkdir()
    skills = {spec.name: spec for spec in list_skills(project)}
    assert 'reproduce' in skills
    reproduce = skills['reproduce']
    assert reproduce.source == 'bundled'
    assert isinstance(reproduce, SkillSpec)
    assert set(reproduce.allowed_tools) >= {'Read', 'Write', 'Edit'}
    assert 'read/read.tex' in reproduce.prompt()
    assert reproduce.path.is_relative_to(fake_home / '.workknacks' / 'skills' / 'reproduce')


def test_agent_cannot_modify_shared_preamble(tmp_path):
    with pytest.raises(ValueError, match='preamble'):
        _safe_target(tmp_path, 'preamble.tex')
    with pytest.raises(ValueError, match='preamble'):
        _safe_target(tmp_path, 'Preamble.py')
    with pytest.raises(ValueError, match='preamble'):
        _safe_target(tmp_path, 'preamble/reader.tex')


def test_run_reproduce_changes_runs_scripts_and_compiles(tmp_path, monkeypatch):
    root = tmp_path
    read_dir = root / 'papers' / 'p1' / 'read'
    figures = read_dir / 'figures'
    figures.mkdir(parents=True)
    (read_dir / 'read.tex').write_text('\\documentclass{article}\n', encoding='utf-8')
    (figures / '01_model.py').write_text(
        "from pathlib import Path\n"
        "Path('01_model.pdf').write_bytes(b'%PDF-1.4')\n"
        "print('generated model')\n",
        encoding='utf-8',
    )
    (figures / '_helper.py').write_text(
        "from pathlib import Path\n"
        "Path('helper-ran.txt').write_text('bad')\n",
        encoding='utf-8',
    )
    calls: list[tuple[Path, dict]] = []

    def fake_compile(read_path, passes=2, **kwargs):
        calls.append((Path(read_path), {'passes': passes, **kwargs}))
        return Path(read_path) / 'read.pdf'

    from app.preamble_assets import preamble as preamble_module
    monkeypatch.setattr(preamble_module, 'compile_report', fake_compile)

    changes = [SimpleNamespace(relative_path='papers/p1/read/figures/01_model.py')]
    result = run_reproduce_changes(root, changes)

    assert (figures / '01_model.pdf').is_file()
    assert not (figures / 'helper-ran.txt').exists()
    assert len(result['scripts']) == 1
    script = result['scripts'][0]
    assert script['script'] == 'papers/p1/read/figures/01_model.py'
    assert script['ok'] is True
    assert script['returncode'] == 0
    assert 'generated model' in script['output']
    assert result['compiled'] == ['papers/p1/read/read.tex']
    assert result['build_errors'] == []
    assert calls == [(read_dir.resolve(), {'passes': 2, 'source_name': 'read.tex'})]
    assert list((root / '.workknacks' / 'tmp' / 'reproduce').iterdir()) == []


def test_run_reproduce_changes_reports_script_and_build_failures(tmp_path, monkeypatch):
    root = tmp_path
    read_dir = root / 'papers' / 'p1' / 'read'
    figures = read_dir / 'figures'
    figures.mkdir(parents=True)
    (read_dir / 'read.tex').write_text('\\documentclass{article}\n', encoding='utf-8')
    (figures / '02_fail.py').write_text(
        "import sys\nprint('script broke')\nsys.exit(3)\n", encoding='utf-8',
    )

    from app.preamble_assets import preamble as preamble_module

    def broken_compile(*args, **kwargs):
        raise RuntimeError('compile exploded')

    monkeypatch.setattr(preamble_module, 'compile_report', broken_compile)
    result = run_reproduce_changes(root, [SimpleNamespace(relative_path='papers/p1/read/figures/02_fail.py')])
    assert len(result['scripts']) == 1
    assert result['scripts'][0]['ok'] is False
    assert result['scripts'][0]['returncode'] == 3
    assert 'script broke' in result['scripts'][0]['output']
    assert result['compiled'] == []
    assert len(result['build_errors']) == 1
    assert result['build_errors'][0]['source'] == 'papers/p1/read/read.tex'
    assert 'compile exploded' in result['build_errors'][0]['error']


def test_run_reproduce_changes_ignores_unrelated_changes(tmp_path, monkeypatch):
    from app.preamble_assets import preamble as preamble_module
    monkeypatch.setattr(
        preamble_module, 'compile_report',
        lambda *a, **k: pytest.fail('compile_report must not run for unrelated changes'),
    )
    result = run_reproduce_changes(tmp_path, [SimpleNamespace(relative_path='notes.md')])
    assert result == {'scripts': [], 'compiled': [], 'build_errors': []}


def test_server_ai_apply_runs_reproduce_against_run_root(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import server as srv
    from app.agent.agent import PendingChange
    from app.preamble_assets import preamble as preamble_module

    root = tmp_path
    read_dir = root / 'read'
    (read_dir / 'figures').mkdir(parents=True)
    (read_dir / 'read.tex').write_text('\\documentclass{article}\n', encoding='utf-8')
    script = b"from pathlib import Path\nPath('01_model.pdf').write_bytes(b'%PDF-1.4')\n"

    class FakeAgent:
        def apply_changes(self, changes):
            for change in changes:
                target = root / change.relative_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(change.after or b'')

        def recompile_changed_latex(self, changes):
            return []

    def fake_compile(read_path, passes=2, **kwargs):
        assert Path(read_path).resolve() == read_dir.resolve()
        return read_dir / 'read.pdf'

    monkeypatch.setattr(preamble_module, 'compile_report', fake_compile)
    run = srv.AiRun(root=root, generation=0, agent=FakeAgent(), session_id=None)
    run.changes = [
        PendingChange('read/figures/01_model.py', 'create', None, script),
    ]
    with srv.state.lock:
        previous_runs = dict(srv.state.ai_runs)
        srv.state.ai_runs[run.id] = run
    client = TestClient(srv.app, base_url='http://127.0.0.1')
    try:
        response = client.post(
            f'/api/ai/run/{run.id}/apply',
            headers={srv.LOCAL_TOKEN_HEADER: srv.LOCAL_SESSION_TOKEN},
        )
    finally:
        with srv.state.lock:
            srv.state.ai_runs.clear()
            srv.state.ai_runs.update(previous_runs)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data['applied'] == 1
    assert data['compiled'] == ['read/read.tex']
    assert data['reproduce']['scripts'][0]['ok'] is True
    assert data['reproduce']['build_errors'] == []
    assert (read_dir / 'figures' / '01_model.pdf').is_file()
    assert run.applied is True
    assert run.changes == []
