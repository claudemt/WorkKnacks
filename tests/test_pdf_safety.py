from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from app.library import md as mdview
from app.library.archive import archive_pdf, rename_archived_entry
from app.core.project_paths import ProjectPaths
from app.library.entry import LibraryEntry, Creator
from app.library.index import LibraryIndex
from app.library.pdf_safety import ensure_pdf_openable, WINDOWS_SHELL_PATH_LIMIT


def _entry(title='测试', year=2020):
    return LibraryEntry(title=title, year=year, creators=[Creator.from_any('张三')])


def _pdf_bytes() -> bytes:
    return b'%PDF-1.4\n%%EOF\n'


def test_ensure_accepts_valid_pdf():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'a.pdf'
        p.write_bytes(_pdf_bytes())
        assert ensure_pdf_openable(p) == p


def test_ensure_rejects_corrupt_content():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'fake.pdf'
        p.write_bytes(b'<html>not a pdf</html>')
        with pytest.raises(RuntimeError, match='%PDF'):
            ensure_pdf_openable(p)


def test_ensure_rejects_empty_file():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / 'empty.pdf'
        p.write_bytes(b'')
        with pytest.raises(RuntimeError, match='%PDF'):
            ensure_pdf_openable(p)


def test_ensure_rejects_overlong_path():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        parts = ['x' * 30] * 12
        cur = base
        for part in parts:
            cur = cur / part
        cur.mkdir(parents=True)
        p = cur / 'a.pdf'
        p.write_bytes(_pdf_bytes())
        assert len(str(p.resolve())) >= WINDOWS_SHELL_PATH_LIMIT
        with pytest.raises(RuntimeError, match='260'):
            ensure_pdf_openable(p)


def test_archive_rejects_corrupt_source_before_move():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = root / 'broken.pdf'
        src.write_bytes(b'just some text, not a pdf')
        ProjectPaths.for_root(root).ensure()
        with pytest.raises(RuntimeError, match='%PDF'):
            archive_pdf(root, src, _entry())
        assert src.read_bytes() == b'just some text, not a pdf'


def test_archive_preserves_pdf_bytes_and_openable():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = root / 'draft.pdf'
        src.write_bytes(_pdf_bytes())
        ProjectPaths.for_root(root).ensure()
        res = archive_pdf(root, src, _entry())
        assert res.pdf.read_bytes() == _pdf_bytes()
        ensure_pdf_openable(res.pdf)
        assert len(str(res.pdf)) < WINDOWS_SHELL_PATH_LIMIT


def test_rename_preserves_pdf_bytes_and_openable():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = root / 'draft.pdf'
        src.write_bytes(_pdf_bytes())
        ProjectPaths.for_root(root).ensure()
        idx = LibraryIndex(root)
        res = archive_pdf(root, src, _entry(title='旧标题', year=2020), index=idx)
        entry = idx.get(res.entry.id)
        entry.title = '一个完全不同的新标题'
        new_res = rename_archived_entry(root, entry, index=idx)
        assert new_res.pdf.read_bytes() == _pdf_bytes()
        ensure_pdf_openable(new_res.pdf)
        assert len(str(new_res.pdf)) < WINDOWS_SHELL_PATH_LIMIT


_FAKE_PDF = b'%PDF-1.4\nfake renderer output\n%%EOF\n'


@pytest.fixture(autouse=True)
def _offline_assets(monkeypatch):
    monkeypatch.setattr(mdview, "_ASSET_READY", {k: True for k, *_ in mdview._ASSETS})


@pytest.fixture
def fake_renderer(monkeypatch):
    monkeypatch.setattr(mdview, "_find_browser", lambda: "fake-browser")
    payload = {"data": _FAKE_PDF}

    def fake_cdp(browser, url, pt, note):
        note(50, "fake")
        return payload["data"]

    monkeypatch.setattr(mdview, "_cdp_pdf", fake_cdp)
    return payload


@pytest.fixture
def server(tmp_path):
    srv = mdview.MDViewServer(str(tmp_path))
    srv.start()
    try:
        yield srv
    finally:
        srv.stop()


def _md(root: Path, name: str = "paper.md") -> Path:
    p = root / name
    p.write_text("# paper\n\n正文\n", encoding="utf-8")
    return p


def _leftovers(root: Path, keep: set[str]) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.name not in keep)


def test_md_to_pdf_rejects_output_equal_to_source(tmp_path, fake_renderer):
    md = _md(tmp_path)
    before = md.read_bytes()
    with pytest.raises(PermissionError):
        mdview.md_to_pdf(md, md)
    assert md.read_bytes() == before, "Markdown 源文件被 PDF 覆盖"


def test_md_to_pdf_rejects_wrong_suffix_and_directory(tmp_path, fake_renderer):
    md = _md(tmp_path)
    with pytest.raises(ValueError):
        mdview.md_to_pdf(md, tmp_path / "out.txt")
    with pytest.raises((IsADirectoryError, ValueError)):
        mdview.md_to_pdf(md, tmp_path)


def test_explicit_target_never_overwrites_sibling_pdf(tmp_path, fake_renderer):
    md = _md(tmp_path)
    original = tmp_path / "paper.pdf"
    original.write_bytes(b"%PDF-1.4\noriginal literature\n%%EOF\n")

    out = mdview.md_to_pdf(md, tmp_path / "exported.pdf")

    assert out.name == "exported.pdf" and out.read_bytes() == _FAKE_PDF
    assert original.read_bytes() == b"%PDF-1.4\noriginal literature\n%%EOF\n", \
        "源目录同名的原始 PDF 被先覆盖再搬走（PDF-06）"
    assert _leftovers(tmp_path, {"paper.md", "paper.pdf", "exported.pdf"}) == []


def test_default_export_uses_unique_name_when_sibling_pdf_exists(tmp_path, fake_renderer):
    md = _md(tmp_path)
    original = tmp_path / "paper.pdf"
    original.write_bytes(b"%PDF-1.4\noriginal\n%%EOF\n")

    out = mdview.md_to_pdf(md)
    assert out.name == "paper-export.pdf"
    assert original.read_bytes() == b"%PDF-1.4\noriginal\n%%EOF\n"
    again = mdview.md_to_pdf(md)
    assert again.name == "paper-export.pdf"


def test_existing_explicit_target_requires_replace_and_backs_up(tmp_path, fake_renderer):
    md = _md(tmp_path)
    target = tmp_path / "exists.pdf"
    target.write_bytes(b"%PDF-1.4\nmine\n%%EOF\n")

    with pytest.raises(FileExistsError):
        mdview.md_to_pdf(md, target)
    assert target.read_bytes() == b"%PDF-1.4\nmine\n%%EOF\n"

    out = mdview.md_to_pdf(md, target, replace=True)
    assert out == target.resolve()
    assert target.read_bytes() == _FAKE_PDF
    bak = tmp_path / "exists.pdf.bak"
    assert bak.exists() and bak.read_bytes() == b"%PDF-1.4\nmine\n%%EOF\n"


def test_hardlink_alias_of_source_is_rejected(tmp_path, fake_renderer):
    md = _md(tmp_path)
    alias = tmp_path / "alias.pdf"
    try:
        os.link(md, alias)
    except OSError:
        pytest.skip("当前文件系统不支持 hardlink")
    with pytest.raises(PermissionError):
        mdview.md_to_pdf(md, alias)
    assert md.read_text(encoding="utf-8").startswith("# paper")


def test_export_failure_leaves_no_target_and_no_staging(tmp_path, server, monkeypatch):
    md = _md(tmp_path)
    monkeypatch.setattr(mdview, "_find_browser", lambda: "fake-browser")

    def boom(*_a, **_k):
        raise RuntimeError("渲染失败")

    monkeypatch.setattr(mdview, "_cdp_pdf", boom)
    monkeypatch.setattr(mdview, "_cli_pdf", boom)
    with pytest.raises(RuntimeError):
        mdview.export_pdf(server, md)
    assert not (tmp_path / "paper.pdf").exists(), "失败的任务不能留下目标文件"
    assert _leftovers(tmp_path, {"paper.md"}) == [], "staging 目录没有清理"


def test_non_pdf_bytes_are_rejected_before_publish(tmp_path, server, fake_renderer):
    md = _md(tmp_path)
    fake_renderer["data"] = b"<html>not a pdf</html>"
    with pytest.raises(RuntimeError):
        mdview.export_pdf(server, md)
    assert not (tmp_path / "paper.pdf").exists()
    assert _leftovers(tmp_path, {"paper.md"}) == []


def test_cli_backend_writes_into_private_staging(tmp_path, server, monkeypatch):
    md = _md(tmp_path)
    seen = []
    monkeypatch.setattr(mdview, "_find_browser", lambda: "fake-browser")

    def fail_cdp(*_a, **_k):
        raise RuntimeError("no cdp")

    def fake_cli(browser, url, out, note):
        seen.append(Path(out))
        assert not out.exists(), "staging 文件必须一开始不存在"
        out.write_bytes(_FAKE_PDF)

    monkeypatch.setattr(mdview, "_cdp_pdf", fail_cdp)
    monkeypatch.setattr(mdview, "_cli_pdf", fake_cli)

    rel = mdview.export_pdf(server, md)
    final = tmp_path / rel
    assert final.read_bytes() == _FAKE_PDF
    assert len(seen) == 1 and seen[0].parent.name.startswith(".wk-pdf-")
    assert seen[0] != final
    assert _leftovers(tmp_path, {"paper.md", "paper.pdf"}) == []


def test_export_overwrites_its_own_previous_output(tmp_path, server, fake_renderer):
    md = _md(tmp_path)
    first = mdview.export_pdf(server, md)
    fake_renderer["data"] = b"%PDF-1.4\nsecond\n%%EOF\n"
    second = mdview.export_pdf(server, md)
    assert first == second == "paper.pdf"
    assert (tmp_path / "paper.pdf").read_bytes().startswith(b"%PDF-1.4\nsecond")
