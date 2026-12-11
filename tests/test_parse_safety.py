from __future__ import annotations

import gzip
import io
import subprocess
import tarfile
from pathlib import Path

import pytest

from app.library import arxiv_source
from app.library.arxiv_source import UnsafeArchiveError, fetch_arxiv_source
from app.providers.mineru import MinerUParseProvider, _normalize_latex


DOC = b'\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n'
NESTED_DOC = b'\\documentclass{article}\n\\begin{document}\nNested\n\\end{document}\n'


def _tar(entries) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as archive:
        for entry in entries:
            kind = entry[0]
            if kind == 'file':
                _, name, data = entry
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            elif kind == 'dir':
                info = tarfile.TarInfo(entry[1])
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif kind == 'symlink':
                info = tarfile.TarInfo(entry[1])
                info.type = tarfile.SYMTYPE
                info.linkname = entry[2]
                archive.addfile(info)
            elif kind == 'hardlink':
                info = tarfile.TarInfo(entry[1])
                info.type = tarfile.LNKTYPE
                info.linkname = entry[2]
                archive.addfile(info)
            else:
                raise AssertionError(f'unknown entry: {kind}')
    return buffer.getvalue()


def _extract(tmp_path, payload):
    destination = tmp_path / 'src'
    arxiv_source._extract_archive(payload, destination)
    return destination


def _assert_rejected(tmp_path, payload):
    destination = tmp_path / 'src'
    with pytest.raises(UnsafeArchiveError):
        arxiv_source._extract_archive(payload, destination)
    assert not destination.exists()


def test_extracts_regular_tree(tmp_path):
    payload = _tar([
        ('dir', 'sub'),
        ('file', 'sub/main.tex', NESTED_DOC),
        ('file', 'sub/figs/a.bin', b'image'),
    ])
    root = _extract(tmp_path, payload)
    assert (root / 'sub' / 'main.tex').read_bytes() == NESTED_DOC
    assert (root / 'sub' / 'figs' / 'a.bin').read_bytes() == b'image'
    assert arxiv_source._find_main_tex(root) == root / 'sub' / 'main.tex'


@pytest.mark.parametrize('name', ['../evil.tex', 'sub/../../evil.tex', '/abs/evil.tex', 'C:/evil.tex'])
def test_rejects_path_traversal_and_absolute(tmp_path, name):
    _assert_rejected(tmp_path, _tar([('file', name, DOC)]))
    assert not (tmp_path / 'evil.tex').exists()


def test_rejects_backslash_path(tmp_path):
    _assert_rejected(tmp_path, _tar([('file', 'sub\\evil.tex', DOC)]))


def test_rejects_symlink_member(tmp_path):
    _assert_rejected(tmp_path, _tar([
        ('file', 'main.tex', DOC),
        ('symlink', 'link.tex', 'main.tex'),
    ]))


def test_rejects_hardlink_member(tmp_path):
    _assert_rejected(tmp_path, _tar([
        ('file', 'main.tex', DOC),
        ('hardlink', 'other.tex', 'main.tex'),
    ]))


def test_rejects_duplicate_members(tmp_path):
    _assert_rejected(tmp_path, _tar([
        ('file', 'main.tex', DOC),
        ('file', 'main.tex', NESTED_DOC),
    ]))


def test_rejects_case_insensitive_duplicate_members(tmp_path):
    _assert_rejected(tmp_path, _tar([
        ('file', 'Main.tex', DOC),
        ('file', 'main.tex', NESTED_DOC),
    ]))


def test_rejects_member_count_over_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, 'MAX_ARCHIVE_MEMBERS', 2)
    payload = _tar([('file', f'{i}.tex', DOC) for i in range(3)])
    _assert_rejected(tmp_path, payload)


def test_rejects_single_member_over_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, 'MAX_MEMBER_BYTES', 10)
    _assert_rejected(tmp_path, _tar([('file', 'big.tex', b'x' * 20)]))


def test_rejects_total_size_over_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, 'MAX_TOTAL_BYTES', 150)
    monkeypatch.setattr(arxiv_source, 'MAX_MEMBER_BYTES', 100)
    payload = _tar([
        ('file', 'a.tex', b'a' * 100),
        ('file', 'b.tex', b'b' * 100),
    ])
    _assert_rejected(tmp_path, payload)


def test_rejects_gzip_bomb(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, 'MAX_GZIP_BYTES', 1000)
    bomb = gzip.compress(b'A' * 50000)
    _assert_rejected(tmp_path, bomb)
    with pytest.raises(UnsafeArchiveError):
        arxiv_source._gunzip_limited(bomb, limit=1000)


def test_truncated_gzip_fails_controlled(tmp_path):
    truncated = gzip.compress(b'A' * 10000)[:15]
    root = _extract(tmp_path, truncated)
    assert root.is_dir()
    assert not (root / 'main.tex').exists()


def test_plain_tex_source_written(tmp_path):
    root = _extract(tmp_path, DOC)
    assert (root / 'main.tex').read_bytes() == DOC


def test_gzip_single_tex_source_written(tmp_path):
    root = _extract(tmp_path, gzip.compress(DOC))
    assert (root / 'main.tex').read_bytes() == DOC


def test_extracts_gzipped_tar(tmp_path):
    payload = gzip.compress(_tar([
        ('file', 'main.tex', DOC),
        ('file', 'figs/a.png', b'png'),
    ]))
    root = _extract(tmp_path, payload)
    assert (root / 'main.tex').read_bytes() == DOC
    assert (root / 'figs' / 'a.png').read_bytes() == b'png'


def test_download_size_cap(tmp_path, monkeypatch):
    class _Response:
        def __init__(self, chunks):
            self._chunks = list(chunks)

        def read(self, size=-1):
            return self._chunks.pop(0) if self._chunks else b''

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        arxiv_source.urllib.request,
        'urlopen',
        lambda *a, **k: _Response([b'a' * 800, b'b' * 800]),
    )
    destination = tmp_path / 'source'
    with pytest.raises(RuntimeError, match='安全上限'):
        arxiv_source._download('2401.00001', destination, timeout=5, max_bytes=1000)
    assert not destination.exists()


def _stub_download(document: bytes):
    def fake(arxiv_id, destination, *, timeout, max_bytes=arxiv_source.MAX_DOWNLOAD_BYTES):
        destination.write_bytes(document)
        return destination

    return fake


def _seed_previous(target):
    target.mkdir(parents=True)
    (target / 'main.tex').write_text('OLD TEX', encoding='utf-8')
    (target / 'main.pdf').write_bytes(b'OLD PDF')
    (target / 'stale.txt').write_text('stale', encoding='utf-8')


def test_fetch_creates_target_without_pre_created_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, '_download', _stub_download(DOC))
    target = tmp_path / 'parsed' / 'paper'
    result = fetch_arxiv_source('2401.00001', target)
    assert result == target / 'parsed_en.tex'
    assert result.read_bytes() == DOC


def test_fetch_success_replaces_revision_and_keeps_old_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, '_download', _stub_download(DOC))
    target = tmp_path / 'parsed' / 'paper'
    _seed_previous(target)
    result = fetch_arxiv_source('2401.00001', target)
    assert result == target / 'parsed_en.tex'
    assert result.read_bytes() == DOC
    assert not (target / 'stale.txt').exists()
    assert (target / 'parsed_en.pdf').read_bytes() == b'OLD PDF'
    leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith('.')]
    assert leftovers == []


def test_fetch_commit_failure_preserves_previous_revision(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, '_download', _stub_download(DOC))

    def broken_publish(staging, target):
        raise OSError('disk full')

    monkeypatch.setattr(arxiv_source, '_publish_directory', broken_publish)
    target = tmp_path / 'parsed' / 'paper'
    _seed_previous(target)
    messages = []
    result = fetch_arxiv_source('2401.00001', target, status=messages.append)
    assert result is None
    assert (target / 'main.tex').read_text(encoding='utf-8') == 'OLD TEX'
    assert (target / 'main.pdf').read_bytes() == b'OLD PDF'
    assert (target / 'stale.txt').exists()
    leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith('.')]
    assert leftovers == []
    assert any('上一版' in message for message in messages)


def test_fetch_unsafe_archive_preserves_previous_revision(tmp_path, monkeypatch):
    monkeypatch.setattr(arxiv_source, '_download', _stub_download(DOC))

    def unsafe(raw, extract_dir):
        raise UnsafeArchiveError('bad member')

    monkeypatch.setattr(arxiv_source, '_extract_archive', unsafe)
    target = tmp_path / 'parsed' / 'paper'
    _seed_previous(target)
    messages = []
    result = fetch_arxiv_source('2401.00001', target, status=messages.append)
    assert result is None
    assert (target / 'main.tex').read_text(encoding='utf-8') == 'OLD TEX'
    assert any('安全检查' in message for message in messages)


def test_normalize_latex_does_not_delete_existing_figures(tmp_path):
    raw = tmp_path / 'raw'
    raw.mkdir()
    (raw / 'main.tex').write_text(
        '\\documentclass{article}\n\\begin{document}\n'
        '\\includegraphics{missing.png}\n\\end{document}\n',
        encoding='utf-8',
    )
    output = tmp_path / 'out'
    (output / 'figures').mkdir(parents=True)
    (output / 'figures' / 'keep.png').write_bytes(b'keep')
    _normalize_latex(raw, output)
    assert (output / 'parsed_en.tex').is_file()
    assert (output / 'figures' / 'keep.png').read_bytes() == b'keep'
    assert (output / 'figures_missing.txt').is_file()


def test_mineru_process_failure_keeps_previous_parse(tmp_path, monkeypatch):
    provider = MinerUParseProvider()
    monkeypatch.setattr(provider, '_precision_authenticated', lambda: (True, 'ok'))

    def failing_run(cmd, *, timeout, cwd=None, env=None):
        return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='cli boom')

    monkeypatch.setattr('app.providers.mineru._run', failing_run)
    source = tmp_path / 'input.png'
    source.write_bytes(b'png')
    target = tmp_path / 'parsed' / 'paper'
    _seed_previous(target)

    with pytest.raises(RuntimeError):
        provider.process_file(str(source), str(target))

    assert (target / 'main.tex').read_text(encoding='utf-8') == 'OLD TEX'
    assert (target / 'main.pdf').read_bytes() == b'OLD PDF'
    assert (target / 'stale.txt').exists()
    leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith('.')]
    assert leftovers == []


def test_mineru_process_success_commits_staged_output(tmp_path, monkeypatch):
    provider = MinerUParseProvider()
    monkeypatch.setattr(provider, '_precision_authenticated', lambda: (True, 'ok'))

    def fake_run(cmd, *, timeout, cwd=None, env=None):
        output = cmd[cmd.index('-o') + 1]
        out_dir = Path(output)
        (out_dir / 'main.tex').write_text(
            '\\documentclass{article}\n\\begin{document}\nNEW\n\\end{document}\n',
            encoding='utf-8',
        )
        (out_dir / 'fig1.png').write_bytes(b'png')
        return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

    monkeypatch.setattr('app.providers.mineru._run', fake_run)
    monkeypatch.setattr('app.providers.mineru.compile_latex', lambda path: None)
    source = tmp_path / 'input.png'
    source.write_bytes(b'png')
    target = tmp_path / 'parsed' / 'paper'
    _seed_previous(target)
    (target / 'figures').mkdir()
    (target / 'figures' / 'old.png').write_bytes(b'old')

    result = provider.process_file(str(source), str(target))

    assert result == str(target / 'parsed_en.tex')
    assert 'NEW' in (target / 'parsed_en.tex').read_text(encoding='utf-8')
    assert not (target / 'stale.txt').exists()
    assert (target / 'parsed_en.pdf').read_bytes() == b'OLD PDF'
    assert (target / 'figures' / 'fig1.png').read_bytes() == b'png'
    assert not (target / 'figures' / 'old.png').exists()
    assert not (target / '.mineru-raw').exists()
    leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith('.')]
    assert leftovers == []
