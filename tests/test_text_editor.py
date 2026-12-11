from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

import pytest
from fastapi.testclient import TestClient

from app import server as srv
from app.library import md as mdview
from app.library.entry import Attachment, LibraryEntry
from app.library.index import LibraryIndex


def _get(url: str, expect: int = 200):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code != expect:
            raise
        return e.code, ""


def _post(url: str, payload: dict):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return e.code, data


@pytest.fixture
def root(tmp_path):
    (tmp_path / "note.txt").write_text("hello\n\tworld\n", encoding="utf-8")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "paper.tex").write_text("\\section{Hi}\n", encoding="utf-8")
    (tmp_path / "data.json").write_text('{"a": 1}\n', encoding="utf-8")
    (tmp_path / "note.md").write_text("# md\n", encoding="utf-8")
    (tmp_path / ".secret.txt").write_text("secret\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def md_server(root):
    srv_obj = mdview.MDViewServer(str(root))
    srv_obj.start()
    try:
        yield srv_obj
    finally:
        srv_obj.stop()


@pytest.fixture
def api_client(root):
    index = LibraryIndex(root)
    entry = LibraryEntry(
        title="Test Paper",
        tags=["AI/LLM/Reasoning", "AI/LLM", "AI", "Rust"],
        attachments=[Attachment(path="paper.pdf")],
    )
    index.upsert(entry)
    (root / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    old = (
        srv.state.root,
        srv.state.workspace,
        srv.state.index,
        srv.state.history,
        srv.state.agent,
        srv.state.md_server,
    )
    with srv.state.lock:
        srv.state.root = root
        srv.state.workspace = object()
        srv.state.index = index
        srv.state.history = object()
        srv.state.agent = object()
        srv.state.md_server = None
    client = TestClient(srv.app, base_url="http://127.0.0.1")
    headers = {srv.LOCAL_TOKEN_HEADER: srv.LOCAL_SESSION_TOKEN}
    try:
        yield client, headers
    finally:
        md = srv.state.md_server
        with srv.state.lock:
            (srv.state.root, srv.state.workspace, srv.state.index,
             srv.state.history, srv.state.agent, srv.state.md_server) = old
        if md is not None:
            md.stop()


def test_text_editor_requires_token_and_scopes_suffixes(root, md_server):
    txt = root / "note.txt"
    url = md_server.text_edit_url(txt)
    assert "/text?path=note.txt&token=" in url
    status, html = _get(url)
    assert status == 200
    assert 'id="source"' in html and "__SRC__" not in html
    q = urllib.parse.quote(md_server.token)
    assert _get(f"{md_server.base_url}/text?path=note.txt", expect=403)[0] == 403
    assert _get(f"{md_server.base_url}/text?path=note.md&token={q}", expect=403)[0] == 403
    assert _get(f"{md_server.base_url}/text?path=.secret.txt&token={q}", expect=403)[0] == 403
    assert _get(f"{md_server.base_url}/text?path=..%2Foutside.txt&token={q}", expect=403)[0] == 403


def test_text_save_roundtrip_and_conflict(root, md_server):
    txt = root / "note.txt"
    status, html = _get(md_server.text_edit_url(txt))
    assert status == 200
    rev = int(re.search(r"REV=(\d+)", html).group(1))
    assert _post(f"{md_server.base_url}/textsave", {"path": "note.txt", "text": "x"})[0] == 403

    status, data = _post(f"{md_server.base_url}/textsave", {
        "path": "note.txt",
        "text": "changed\nline2\n",
        "token": md_server.token,
        "c": "client12345",
        "base": rev,
        "seq": 1,
    })
    assert status == 200 and data["ok"] is True
    new_rev = data["rev"]
    assert txt.read_text(encoding="utf-8") == "changed\nline2\n"

    status, data = _post(f"{md_server.base_url}/textsave", {
        "path": "note.txt",
        "text": "stale\n",
        "token": md_server.token,
        "c": "otherclient1",
        "base": rev,
        "seq": 1,
    })
    assert status == 409 and data.get("rev") == new_rev
    assert txt.read_text(encoding="utf-8") == "changed\nline2\n"

    status, data = _post(f"{md_server.base_url}/textsave", {
        "path": "note.txt",
        "text": "forced\n",
        "token": md_server.token,
        "c": "otherclient1",
        "base": new_rev,
        "seq": 2,
        "force": True,
    })
    assert status == 200 and data["ok"] is True
    assert txt.read_text(encoding="utf-8") == "forced\n"
    assert _post(f"{md_server.base_url}/save", {
        "path": "note.txt", "text": "bad\n", "token": md_server.token,
    })[0] == 403

    status, data = _post(f"{md_server.base_url}/textsave", {
        "path": "sub/paper.tex",
        "text": "\\section{Edited}\n",
        "token": md_server.token,
        "c": "client12345",
        "base": rev,
        "seq": 1,
    })
    assert status == 200 and data["ok"] is True
    assert (root / "sub" / "paper.tex").read_text(encoding="utf-8") == "\\section{Edited}\n"


def test_tag_endpoint_returns_full_entry_tags(api_client):
    client, headers = api_client
    r = client.get("/api/file/tags", params={"path": "paper.pdf"}, headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["title"] == "Test Paper"
    assert data["tags"] == ["AI/LLM/Reasoning", "AI/LLM", "AI", "Rust"]
    assert data["exists"] is True
    assert client.get("/api/file/tags", params={"path": "missing.pdf"}, headers=headers).status_code == 400


def test_text_open_endpoint_returns_editor_url(api_client):
    client, headers = api_client
    r = client.post("/api/text/open", json={"path": "data.json"}, headers=headers)
    assert r.status_code == 200
    url = r.json()["url"]
    assert "/text?path=data.json&token=" in url
    assert client.post("/api/text/open", json={"path": "paper.pdf"}, headers=headers).status_code == 400
    assert client.post("/api/text/open", json={"path": "note.md"}, headers=headers).status_code == 400
    assert client.post("/api/text/open", json={"path": "note.txt"}, headers=headers).status_code == 200
    status, html = _get(url)
    assert status == 200 and "data.json" in html


def test_text_editor_has_line_numbers_soft_wrap_and_minimal_toolbar(root, md_server):
    txt = root / "note.txt"
    status, html = _get(md_server.text_edit_url(txt))
    assert status == 200
    assert 'id="txthl"' in html and 'class="txthl"' in html
    assert "getElementById('txthl')" in html
    assert "getElementById('txhl')" not in html
    assert 'wrap="soft"' in html and 'wrap="off"' not in html
    assert "white-space:pre-wrap" in html and "overflow-wrap:anywhere" in html
    assert 'id="title"' not in html and 'id="path"' not in html
    assert 'id="status"' in html and 'id="pos"' in html and 'id="saveBtn"' in html


def test_markdown_view_close_button_uses_parent_bridge(root, md_server):
    status, html = _get(f"{md_server.base_url}/view?path=note.md")
    assert status == 200
    assert 'id="closeView"' in html
    assert "workknacks:close-pane" in html
    assert "window.parent.postMessage" in html


def test_markdown_editor_defaults_to_preview_fullscreen(root, md_server):
    status, html = _get(md_server.edit_url(root / "note.md"))
    assert status == 200
    assert "clearView(); body.classList.add('prev-max');" in html


def test_text_editor_matches_markdown_save_status_without_custom_undo(root, md_server):
    status, html = _get(md_server.text_edit_url(root / "note.txt"))
    assert status == 200
    assert 'class="status ok" id="status"' in html
    assert 'id="savedbar"' in html
    assert 'id="undoBtn"' not in html
    assert "AS_IDLE=2500,AS_MAX=20000" in html
    assert "undoStack" not in html and "undoLastSave" not in html
    assert "source.value=SRC;" in html and "source.value=entry.text" not in html
    assert "lastSaved" not in html
    assert "renderOffBar" in html and "下载当前内容" in html


def test_editor_templates_bind_ctrl_w_to_close_pane(root, md_server):
    _, md_html = _get(md_server.edit_url(root / "note.md"))
    _, txt_html = _get(md_server.text_edit_url(root / "note.txt"))
    _, view_html = _get(f"{md_server.base_url}/view?path=note.md")
    for html in (md_html, txt_html):
        assert "e.key==='w'||e.key==='W'" in html
        assert "workknacks:close-pane" in html
    assert "e.key!=='w'&&e.key!=='W'" in view_html
    assert "closeViewPane" in view_html and "workknacks:close-pane" in view_html


@pytest.mark.skipif(mdview._find_browser() is None, reason="本机没有 Chrome/Edge")
def test_editor_preview_default_and_text_autosave_native_undo(root, md_server):
    browser_api = pytest.importorskip("playwright.sync_api")
    original = (root / "note.txt").read_text(encoding="utf-8")
    original_md = (root / "note.md").read_text(encoding="utf-8")
    with browser_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=mdview._find_browser(), headless=True)
        errors = []
        page = browser.new_page(viewport={"width": 1200, "height": 700})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(md_server.edit_url(root / "note.md"))
        page.locator("#preview h1").wait_for(timeout=15000)
        assert page.locator("#srcwrap").is_hidden()
        assert page.locator("#preview").is_visible()
        page.locator("#srcBtn").click()
        assert page.locator("#srcwrap").is_visible()
        assert page.locator("#preview").is_hidden()
        page.locator("#source").evaluate("el => { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }")
        page.keyboard.type("extra")
        for _ in range(80):
            if (root / "note.md").read_text(encoding="utf-8") == original_md + "extra":
                break
            page.wait_for_timeout(100)
        assert (root / "note.md").read_text(encoding="utf-8") == original_md + "extra"
        for _ in range(8):
            if page.locator("#source").input_value() == original_md:
                break
            page.keyboard.press("Control+z")
            page.wait_for_timeout(50)
        assert page.locator("#source").input_value() == original_md
        for _ in range(80):
            if (root / "note.md").read_text(encoding="utf-8") == original_md:
                break
            page.wait_for_timeout(100)
        assert (root / "note.md").read_text(encoding="utf-8") == original_md
        page.locator("#backBtn").click()
        assert page.locator("#srcwrap").is_visible()
        assert page.locator("#preview").is_visible()
        page.close()

        page = browser.new_page(viewport={"width": 1200, "height": 700})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(md_server.text_edit_url(root / "note.txt"))
        page.locator("#source").wait_for(timeout=15000)
        assert page.locator("#status").inner_text() == "已保存"
        assert page.locator("#undoBtn").count() == 0
        page.locator("#source").evaluate("el => { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }")
        page.keyboard.type("changed")
        assert page.locator("#status").inner_text() == "未保存"
        page.locator("#status").filter(has_text="已保存").wait_for(timeout=6000)
        edited = original + "changed"
        assert (root / "note.txt").read_text(encoding="utf-8") == edited
        for _ in range(12):
            if page.locator("#source").input_value() == original:
                break
            page.keyboard.press("Control+z")
            page.wait_for_timeout(50)
        assert page.locator("#source").input_value() == original
        for _ in range(80):
            if (root / "note.txt").read_text(encoding="utf-8") == original:
                break
            page.wait_for_timeout(100)
        assert (root / "note.txt").read_text(encoding="utf-8") == original
        page.locator("#status").filter(has_text="已保存").wait_for(timeout=6000)
        assert page.locator("#status").inner_text() == "已保存"
        page.close()
        assert not errors
        browser.close()


@pytest.mark.skipif(mdview._find_browser() is None, reason="本机没有 Chrome/Edge")
def test_editor_templates_ctrl_w_posts_close_pane(root, md_server):
    browser_api = pytest.importorskip("playwright.sync_api")
    urls = [
        ("md", md_server.edit_url(root / "note.md"), "#source"),
        ("text", md_server.text_edit_url(root / "note.txt"), "#source"),
        ("view", f"{md_server.base_url}/view?path=note.md", "#closeView"),
    ]
    with browser_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=mdview._find_browser(), headless=True)
        errors = []
        for label, url, selector in urls:
            page = browser.new_page(viewport={"width": 1000, "height": 650})
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            page.set_content(
                "<!doctype html><body><script>"
                "window.__msgs=[];"
                "window.addEventListener('message',function(e){"
                "if(e.data&&e.data.type==='workknacks:close-pane')window.__msgs.push(e.data.type);"
                "});"
                "</script><iframe id='f' style='width:900px;height:600px'></iframe></body>"
            )
            page.evaluate("url => { document.getElementById('f').src = url; }", url)
            frame = None
            for _ in range(100):
                frame = next((item for item in page.frames if item.url == url), None)
                if frame is not None:
                    break
                page.wait_for_timeout(50)
            assert frame is not None, label
            frame.locator(selector).wait_for(state="attached", timeout=15000)
            result = frame.evaluate("""() => {
              const event = new KeyboardEvent('keydown', {key: 'w', ctrlKey: true, bubbles: true, cancelable: true});
              const dispatched = document.dispatchEvent(event);
              return {dispatched, prevented: event.defaultPrevented};
            }""")
            assert result["prevented"] is True, label
            page.wait_for_function("() => window.__msgs.length > 0")
            assert page.evaluate("() => window.__msgs") == ["workknacks:close-pane"], label
            page.close()
        assert not errors
        browser.close()

def test_actions_advertise_only_supported_operations(root):
    from pathlib import Path

    assert dict(srv._actions_for(Path("a.json"))) == {"text_edit": "编辑", "ai": "AI"}
    assert dict(srv._actions_for(Path("a.csv"))) == {"text_edit": "编辑", "ai": "AI"}
    assert dict(srv._actions_for(Path("a.srt"))) == {"text_edit": "编辑", "ai": "AI"}
    assert dict(srv._actions_for(Path("a.vtt"))) == {"text_edit": "编辑", "ai": "AI"}
    assert dict(srv._actions_for(Path("a.txt"))) == {"text_edit": "编辑", "translate": "翻译", "ai": "AI"}
    assert dict(srv._actions_for(Path("a.tex"))) == {"text_edit": "编辑", "translate": "翻译", "ai": "AI"}
    for suffix in (".json", ".csv", ".srt", ".vtt", ".yaml", ".py", ".log", ".xml", ".rst", ".ini", ".toml"):
        assert "text_edit" in dict(srv._actions_for(Path("a" + suffix)))
    for suffix in (".json", ".csv", ".srt", ".vtt"):
        actions = {i.get("action") for i in srv._context_for(Path("a" + suffix), False, False)}
        assert "text_edit" in actions and "translate" not in actions
    for suffix in (".txt", ".tex"):
        actions = {i.get("action") for i in srv._context_for(Path("a" + suffix), False, False)}
        assert "text_edit" in actions and "translate" in actions


def test_markdown_open_always_returns_editor(api_client):
    client, headers = api_client
    for payload in ({"path": "note.md"}, {"path": "note.md", "mode": "view"}):
        r = client.post("/api/md/open", json=payload, headers=headers)
        assert r.status_code == 200
        data = r.json()
        assert "/edit?path=note.md&token=" in data["url"]
        assert data["path"] == "note.md"
        assert "mode" not in data
    assert client.post("/api/md/open", json={"path": "note.txt"}, headers=headers).status_code == 400


def test_settings_save_preserves_unexposed_fields(api_client, monkeypatch):
    client, headers = api_client
    captured: dict[str, str] = {}
    monkeypatch.setattr(srv.config, "set_many", lambda values: captured.update(values))
    monkeypatch.setattr(srv, "_settings_snapshot", lambda: {})
    monkeypatch.setattr(srv, "_settings_status", lambda: {})
    r = client.post("/api/settings/save", json={
        "translate_provider": "deepl_oneshot",
        "tex_bin_dir": "  C:/tex  ",
        "mineru_token": "   ",
    }, headers=headers)
    assert r.status_code == 200 and r.json()["ok"] is True
    assert captured == {
        "DEFAULT_PROVIDER_PARSE": "mineru",
        "DEFAULT_PROVIDER_TRANSLATE": "deepl_oneshot",
        "TEX_BIN_DIR": "C:/tex",
    }
    captured.clear()
    r = client.post("/api/settings/save", json={
        "translate_provider": "deepl_oneshot",
        "mineru_token": " tok-123 ",
    }, headers=headers)
    assert r.status_code == 200
    assert captured["MINERU_TOKEN"] == "tok-123"
