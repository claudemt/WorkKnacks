from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.providers import mineru


DOC = '\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n'
OLD_PDF = b'OLD PDF BYTES'


class _FakeCompiler:
    def __init__(self, *, available=('xelatex',), returncode=0, pdf=b'%PDF-1.4 fake content'):
        self.available = tuple(available)
        self.returncode = returncode
        self.pdf = pdf
        self.calls: list[dict] = []

    def which(self, tool):
        return f'fake-{tool}.exe' if tool in self.available else None

    def run(self, cmd, *, timeout, cwd=None, env=None):
        self.calls.append({'cmd': list(cmd), 'cwd': Path(cwd), 'env': dict(env or {})})
        if self.returncode == 0:
            stem = Path(cmd[-1]).stem
            (Path(cwd) / f'{stem}.pdf').write_bytes(self.pdf)
            (Path(cwd) / f'{stem}.log').write_text('log line one\nlog line two', encoding='utf-8')
        return subprocess.CompletedProcess(cmd, self.returncode, stdout='', stderr='fatal error tail')


def _install(monkeypatch, fake):
    monkeypatch.setattr(mineru, '_which_tex', fake.which)
    monkeypatch.setattr(mineru, '_run', fake.run)


def _project(tmp_path, name='paper'):
    project = tmp_path / 'proj'
    (project / '.workknacks').mkdir(parents=True, exist_ok=True)
    parsed = project / 'parsed' / name
    parsed.mkdir(parents=True, exist_ok=True)
    tex = parsed / 'main.tex'
    tex.write_text(DOC, encoding='utf-8')
    return project, parsed, tex


def _untrusted(monkeypatch):
    monkeypatch.delenv(mineru.TEX_TRUST_ENV, raising=False)


def _trusted(monkeypatch):
    monkeypatch.setenv(mineru.TEX_TRUST_ENV, '1')


def test_untrusted_source_not_compiled_by_default(tmp_path, monkeypatch):
    _untrusted(monkeypatch)
    _, parsed, tex = _project(tmp_path)
    old_pdf = parsed / 'main.pdf'
    old_pdf.write_bytes(OLD_PDF)
    fake = _FakeCompiler()
    _install(monkeypatch, fake)

    with pytest.raises(mineru.TexUntrustedError):
        mineru.compile_latex(tex)

    assert fake.calls == []
    assert old_pdf.read_bytes() == OLD_PDF
    assert not [p for p in parsed.iterdir() if p.name.startswith('.')]


def test_explicit_untrusted_overrides_env(tmp_path, monkeypatch):
    _trusted(monkeypatch)
    _, parsed, tex = _project(tmp_path)
    fake = _FakeCompiler()
    _install(monkeypatch, fake)
    with pytest.raises(mineru.TexUntrustedError):
        mineru.compile_latex(tex, trusted=False)
    assert fake.calls == []


def test_trusted_compile_uses_restricted_env(tmp_path, monkeypatch):
    _trusted(monkeypatch)
    monkeypatch.setenv('MY_API_TOKEN', 'secret-value')
    _, parsed, tex = _project(tmp_path)
    fake = _FakeCompiler()
    _install(monkeypatch, fake)

    output = mineru.compile_latex(tex)

    assert output == parsed / 'main.pdf'
    assert output.read_bytes().startswith(b'%PDF-')
    call = fake.calls[0]
    assert call['cmd'][-1] == 'main.tex'
    assert '-no-shell-escape' in call['cmd']
    env = call['env']
    assert 'MY_API_TOKEN' not in env
    assert Path(env['TEXMFOUTPUT']) == call['cwd']
    assert str(tmp_path) in env['TEXMFOUTPUT']
    assert Path(env['TEXMFVAR']).is_relative_to(call['cwd'])
    assert sorted(p.name for p in parsed.iterdir()) == ['main.pdf', 'main.tex']


def test_project_marker_allows_compile(tmp_path, monkeypatch):
    _untrusted(monkeypatch)
    project, parsed, tex = _project(tmp_path)
    (project / '.workknacks' / mineru.TEX_TRUST_MARKER).write_text('1', encoding='utf-8')
    fake = _FakeCompiler()
    _install(monkeypatch, fake)
    output = mineru.compile_latex(tex)
    assert output.is_file()
    assert fake.calls


def test_compiles_actual_entry_and_preserves_unrelated_main_pdf(tmp_path, monkeypatch):
    _trusted(monkeypatch)
    project, _, _ = _project(tmp_path)
    translations = project / 'translations'
    translations.mkdir()
    (translations / 'main.tex').write_text('ORIGINAL MAIN TEX', encoding='utf-8')
    unrelated_pdf = translations / 'main.pdf'
    unrelated_pdf.write_bytes(OLD_PDF)
    entry = translations / 'paper.zh-Hans.tex'
    entry.write_text(DOC, encoding='utf-8')
    fake = _FakeCompiler()
    _install(monkeypatch, fake)

    output = mineru.compile_latex(entry)

    assert output == translations / 'paper.zh-Hans.pdf'
    assert output.read_bytes().startswith(b'%PDF-')
    assert unrelated_pdf.read_bytes() == OLD_PDF
    assert (translations / 'main.tex').read_text(encoding='utf-8') == 'ORIGINAL MAIN TEX'
    assert fake.calls[0]['cmd'][-1] == 'paper.zh-Hans.tex'
    assert sorted(p.name for p in translations.iterdir()) == [
        'main.pdf', 'main.tex', 'paper.zh-Hans.pdf', 'paper.zh-Hans.tex',
    ]


def test_compile_failure_keeps_previous_output(tmp_path, monkeypatch):
    _trusted(monkeypatch)
    _, parsed, tex = _project(tmp_path)
    old_pdf = parsed / 'main.pdf'
    old_pdf.write_bytes(OLD_PDF)
    fake = _FakeCompiler(returncode=1)
    _install(monkeypatch, fake)

    with pytest.raises(RuntimeError) as excinfo:
        mineru.compile_latex(tex)

    assert 'fatal error tail' in str(excinfo.value)
    assert old_pdf.read_bytes() == OLD_PDF
    assert sorted(p.name for p in parsed.iterdir()) == ['main.pdf', 'main.tex']


def test_no_compiler_leaves_output_untouched(tmp_path, monkeypatch):
    _trusted(monkeypatch)
    _, parsed, tex = _project(tmp_path)
    old_pdf = parsed / 'main.pdf'
    old_pdf.write_bytes(OLD_PDF)
    fake = _FakeCompiler(available=())
    _install(monkeypatch, fake)

    with pytest.raises(RuntimeError, match='未找到'):
        mineru.compile_latex(tex)
    assert old_pdf.read_bytes() == OLD_PDF


@pytest.mark.parametrize('entry_name', ['notes.md', 'main.txt'])
def test_rejects_non_tex_entry(tmp_path, monkeypatch, entry_name):
    _trusted(monkeypatch)
    target = tmp_path / 'doc' / entry_name
    target.parent.mkdir(parents=True)
    target.write_text('content', encoding='utf-8')
    with pytest.raises(ValueError):
        mineru.compile_latex(target)


def test_output_conflict_preflight(tmp_path, monkeypatch):
    _trusted(monkeypatch)
    _, parsed, tex = _project(tmp_path)
    with pytest.raises(ValueError):
        mineru.compile_latex(tex, output_path=parsed / 'main.txt')
    with pytest.raises(ValueError):
        mineru.compile_latex(tex, output_path=tex)
    directory = parsed / 'outdir'
    directory.mkdir()
    with pytest.raises(ValueError):
        mineru.compile_latex(tex, output_path=directory)


def test_all_engines_disable_shell_escape_and_ignore_user_config(tmp_path, monkeypatch):
    _trusted(monkeypatch)
    _, parsed, tex = _project(tmp_path)
    fake = _FakeCompiler(available=('latexmk', 'tectonic', 'xelatex', 'lualatex', 'pdflatex'), returncode=1)
    _install(monkeypatch, fake)

    with pytest.raises(RuntimeError):
        mineru.compile_latex(tex)

    engines = {Path(call['cmd'][0]).name for call in fake.calls}
    assert engines == {'fake-latexmk.exe', 'fake-tectonic.exe', 'fake-xelatex.exe',
                       'fake-lualatex.exe', 'fake-pdflatex.exe'}
    for call in fake.calls:
        cmd = call['cmd']
        assert cmd[-1] == 'main.tex'
        if 'latexmk' in cmd[0]:
            assert '-norc' in cmd
            assert '-no-shell-escape' in cmd
        elif 'tectonic' in cmd[0]:
            assert '--untrusted' in cmd
        else:
            assert '-no-shell-escape' in cmd
    assert sorted(p.name for p in parsed.iterdir()) == ['main.tex']
