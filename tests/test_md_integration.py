from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

from src.library.md_server import MarkdownServer
from src.library.mdview_engine import assets_dir


def test_workknacks_server_uses_full_editor(tmp_path: Path):
    note = tmp_path / 'notes' / 'note01.md'
    note.parent.mkdir()
    note.write_text('# 笔记\n\n$E=mc^2$\n', encoding='utf-8')
    server = MarkdownServer(tmp_path)
    try:
        edit = urlparse(server.edit_url(note))
        view = urlparse(server.view_url(note))
        assert edit.path == '/edit'
        assert view.path == '/view'
        assert parse_qs(edit.query)['path'] == ['notes/note01.md']
        assert parse_qs(edit.query)['token'] == [server.token]
        assert 'token' not in parse_qs(view.query)
    finally:
        server.stop()


def test_markdown_assets_use_ignored_local_cache():
    root = Path(__file__).resolve().parents[1]
    assert assets_dir() == root / 'src' / 'library' / 'assets' / 'mdview'
    assert 'src/library/assets/mdview/' in (root / '.gitignore').read_text(encoding='utf-8')
