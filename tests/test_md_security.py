from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from app.library import md as mdview


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(mdview, "_ASSET_READY", {k: True for k, *_ in mdview._ASSETS})


@pytest.fixture
def root(tmp_path):
    return tmp_path


@pytest.fixture
def server(root):
    srv = mdview.MDViewServer(str(root))
    srv.start()
    try:
        yield srv
    finally:
        srv.stop()


def _get(url, expect=200):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        if e.code != expect:
            raise
        return e.code, dict(e.headers), b""


def _get_text(url, expect=200):
    status, headers, raw = _get(url, expect)
    return status, headers, raw.decode("utf-8", "replace")


def _post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode() or ""
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {}


def _raw_request(server, method, path, body: dict | None = None, headers: dict | None = None):
    host, port = "127.0.0.1", server.httpd.server_address[1]
    conn = http.client.HTTPConnection(host, port, timeout=20)
    try:
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                     headers=hdrs)
        r = conn.getresponse()
        r.read()
        return r.status
    finally:
        conn.close()


def test_sanitizer_removes_scripts_and_handlers():
    frag = mdview.markdown_to_fragment(
        '<script>alert(1)</script>\n\n'
        '<img src="x" onerror="alert(2)">\n\n'
        '<iframe src="https://evil"></iframe>\n\n'
        '<svg onload="alert(3)"></svg>\n\n'
        '<div onclick="alert(4)">正文</div>\n')
    low = frag.lower()
    assert "<script" not in low and "alert(1)" not in frag
    assert "onerror" not in low and "onload" not in low and "onclick" not in low
    assert "<iframe" not in low and "<svg" not in low
    assert "正文" in frag, "普通文字不能跟着标签一起被吞掉"


def test_sanitizer_blocks_dangerous_url_schemes():
    for url in ("javascript:alert(1)", "JavaScript:alert(1)",
                "java\tscript:alert(1)", "vbscript:msgbox(1)",
                "data:text/html;base64,PHNjcmlwdD4="):
        frag = mdview.markdown_to_fragment(f'[点我]({url})')
        low = frag.lower().replace("\t", "")
        assert "javascript" not in low and "vbscript" not in low
        assert "data:text/html" not in low
        assert "点我" in frag, "链接文字要保留，只去掉危险地址"
    img = mdview.markdown_to_fragment('<img src="data:image/png;base64,iVBORw0KGgo=">')
    assert "data:image/png" in img, "安全的内嵌图片要保留"
    bad_img = mdview.markdown_to_fragment('<img src="data:text/html,<script>alert(1)</script>">')
    assert "data:text/html" not in bad_img


def test_relativize_strips_executable_schemes():
    out = mdview._relativize('<a href="javascript:alert(1)">x</a>', Path("."), "a.md")
    assert "javascript:" not in out and 'href=""' in out


def test_preview_and_print_share_the_same_sanitized_output(root, server):
    evil = ('# 标题\n\n<img src=y onerror="alert(1)">\n\n'
            '[链接](javascript:alert(2))\n\n```\n<script>alert(3)</script>\n```\n')
    (root / "evil.md").write_text(evil, encoding="utf-8")

    status, data = _post(f"{server.base_url}/render", {"path": "evil.md", "text": evil})
    assert status == 200
    rendered = data["html"].lower()
    assert "onerror" not in rendered and "javascript:alert" not in rendered

    print_html = mdview._print_html(root / "evil.md", server, 10.5)
    assert "onerror" not in print_html.lower()
    assert "javascript:alert" not in print_html

    assert "&lt;script&gt;alert(3)&lt;/script&gt;" in print_html


def test_view_and_edit_do_not_break_out_of_script_context(root, server):
    payload = '正常开头\n\n</script><script>window.__pwned=1</script>\n'
    (root / "xss.md").write_text(payload, encoding="utf-8")

    _, _, view = _get_text(f"{server.base_url}/view?path=xss.md")
    _, _, edit = _get_text(
        f"{server.base_url}/edit?path=xss.md&token={urllib.parse.quote(server.token)}")
    for body in (view, edit):
        assert "</script><script>window.__pwned" not in body, "源文本提前截断了脚本块"
        assert "\\u003c/script\\u003e" in body, "SRC 应以 script 上下文安全的 JSON 编码嵌入"
        m = re.search(r'const SRC=("(?:[^"\\]|\\.)*")', body)
        assert m, "找不到 SRC 变量"
        assert json.loads(m.group(1)) == payload


def test_html_docs_carry_csp_and_nosniff(root, server):
    (root / "note.md").write_text("# t\n", encoding="utf-8")
    status, headers, _ = _get_text(f"{server.base_url}/view?path=note.md")
    assert status == 200
    csp = headers.get("Content-Security-Policy", "")
    assert "object-src 'none'" in csp and "script-src" in csp
    assert headers.get("X-Content-Type-Options") == "nosniff"


def test_host_header_must_be_loopback(root, server):
    (root / "note.md").write_text("# t\n", encoding="utf-8")
    port = server.httpd.server_address[1]
    assert _raw_request(server, "GET", "/view?path=note.md") == 200
    assert _raw_request(server, "GET", "/view?path=note.md",
                        headers={"Host": f"evil.example:{port}"}) == 403


def test_cross_origin_requests_are_rejected(root, server):
    (root / "note.md").write_text("# t\n", encoding="utf-8")
    port = server.httpd.server_address[1]
    save = {"path": "note.md", "text": "覆盖\n", "token": server.token}
    assert _raw_request(server, "POST", "/save", body=save,
                        headers={"Origin": "http://evil.example"}) == 403
    assert (root / "note.md").read_text(encoding="utf-8") == "# t\n"
    assert _raw_request(server, "POST", "/save", body=save,
                        headers={"Origin": f"http://127.0.0.1:{port}"}) == 200


def test_file_route_serves_active_content_as_download(root, server):
    (root / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    status, headers, raw = _get(
        f"{server.base_url}/file?path=" + urllib.parse.quote("page.html"))
    assert status == 200
    assert headers.get("Content-Type") == "application/octet-stream"
    assert "attachment" in headers.get("Content-Disposition", "")
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert raw == b"<script>alert(1)</script>"


def test_file_route_sandboxes_svg(root, server):
    (root / "pic.svg").write_text('<svg onload="alert(1)"></svg>', encoding="utf-8")
    status, headers, _ = _get(f"{server.base_url}/file?path=pic.svg")
    assert status == 200
    assert headers.get("Content-Type") == "image/svg+xml"
    assert "sandbox" in headers.get("Content-Security-Policy", "").lower()


def test_file_route_rejects_hidden_and_outside_paths(root, server):
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    outside = root.parent / "outside_secret.txt"
    outside.write_text("SECRET", encoding="utf-8")
    assert _raw_request(server, "GET", "/file?path=.env") == 403
    assert _raw_request(server, "GET", "/file?path=..%2Foutside_secret.txt") == 403
    assert _raw_request(server, "GET", "/view?path=..%2Foutside_secret.txt") == 403


def test_edit_and_export_still_require_token(root, server):
    (root / "note.md").write_text("# t\n", encoding="utf-8")
    assert _get(f"{server.base_url}/edit?path=note.md", expect=403)[0] == 403
    assert _post(f"{server.base_url}/export", {"path": "note.md"})[0] == 403


def _save(server, **payload):
    payload.setdefault("token", server.token)
    return _post(f"{server.base_url}/save", payload)


def test_stale_tab_save_is_rejected(root, server):
    doc = root / "note.md"
    doc.write_text("初始\n", encoding="utf-8")
    base = server.document_revision(doc)

    status, data = _save(server, path="note.md", text="窗口A\n", base=base)
    assert status == 200 and data["ok"] is True and data["rev"] == base + 1

    status, data = _save(server, path="note.md", text="窗口B\n", base=base)
    assert status == 409 and data["error"] == "conflict"
    assert data["rev"] == base + 1
    assert doc.read_text(encoding="utf-8") == "窗口A\n"


def test_external_edit_is_detected(root, server):
    doc = root / "note.md"
    doc.write_text("原始\n", encoding="utf-8")
    base = server.document_revision(doc)

    doc.write_text("外部编辑器改的\n", encoding="utf-8")
    status, data = _save(server, path="note.md", text="网页里的旧稿\n", base=base)
    assert status == 409, "外部改动后旧 revision 必须被拒绝"
    assert doc.read_text(encoding="utf-8") == "外部编辑器改的\n"


def test_save_response_carries_revision_for_chaining(root, server):
    doc = root / "note.md"
    doc.write_text("a\n", encoding="utf-8")
    rev = server.document_revision(doc)
    status, data = _save(server, path="note.md", text="b\n", base=rev)
    assert status == 200 and data["rev"] > rev
    status, data2 = _save(server, path="note.md", text="c\n", base=data["rev"])
    assert status == 200 and data2["rev"] == data["rev"] + 1


def test_legacy_save_without_base_still_works(root, server):
    doc = root / "note.md"
    doc.write_text("a\n", encoding="utf-8")
    status, data = _save(server, path="note.md", text="b\n")
    assert status == 200 and data["ok"] is True
    assert doc.read_text(encoding="utf-8") == "b\n"


def test_stale_beacon_save_is_rejected(root, server):
    doc = root / "note.md"
    doc.write_text("a\n", encoding="utf-8")
    base = server.document_revision(doc)
    assert _save(server, path="note.md", text="新\n", base=base)[0] == 200
    status, _ = _save(server, path="note.md", text="迟到的旧内容\n", base=base, bye=True)
    assert status == 409
    assert doc.read_text(encoding="utf-8") == "新\n"


def test_editor_page_embeds_revision_and_conflict_handling(root, server):
    (root / "note.md").write_text("# t\n", encoding="utf-8")
    _, _, body = _get_text(
        f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")
    assert "__REV__" not in body and "const REV=" in body
    assert "base:_baseRev" in body and "_showConflict" in body
    assert "409" in body


def test_latest_save_can_follow_inflight_save_from_same_editor(root, server):
    doc = root / "note.md"
    doc.write_text("original", encoding="utf-8")
    base = server.document_revision(doc)
    client = server.new_client()

    assert _save(server, path="note.md", text="first", base=base, c=client, seq=1)[0] == 200
    status, _ = _save(server, path="note.md", text="latest", base=base, c=client, seq=2, bye=True)
    assert status == 204
    assert doc.read_text(encoding="utf-8") == "latest"


def test_late_save_cannot_undo_newer_unchanged_snapshot(root, server):
    doc = root / "note.md"
    doc.write_text("original", encoding="utf-8")
    base = server.document_revision(doc)
    client = server.new_client()

    assert _save(server, path="note.md", text="original", base=base, c=client, seq=2)[0] == 200
    assert _save(server, path="note.md", text="older edit", base=base, c=client, seq=1)[0] == 409
    assert doc.read_text(encoding="utf-8") == "original"


def test_editor_snapshot_does_not_bind_old_text_to_new_revision(root, server, monkeypatch):
    doc = root / "note.md"
    doc.write_text("old content", encoding="utf-8")
    read_bytes = Path.read_bytes

    def read_then_edit(path):
        raw = read_bytes(path)
        if path == doc and raw == b"old content":
            doc.write_bytes(b"user edit")
        return raw

    monkeypatch.setattr(Path, "read_bytes", read_then_edit)
    source, revision = server.document_snapshot(doc)

    assert source == "old content"
    assert _save(server, path="note.md", text="old draft", base=revision)[0] == 409
    assert doc.read_text(encoding="utf-8") == "user edit"


def test_editor_source_preserves_literal_template_markers(root, server):
    source = "__EXTRA__ __PAPER_CSS__ __CID__ __ABS_JS__"
    (root / "note.md").write_text(source, encoding="utf-8")
    _, _, body = _get_text(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")

    assert f"const SRC={json.dumps(source)};" in body
    assert "__HIGHLIGHT____MATHJAX__" not in body


def test_atomic_write_keeps_user_part_file(root, server):
    doc = root / "x.md"
    doc.write_text("旧\n", encoding="utf-8")
    user_part = root / "x.md.part"
    user_part.write_text("用户自己的同名文件\n", encoding="utf-8")

    status, _ = _save(server, path="x.md", text="新内容\n")
    assert status == 200
    assert doc.read_text(encoding="utf-8") == "新内容\n"
    assert user_part.read_text(encoding="utf-8") == "用户自己的同名文件\n", \
        "固定 .part 名会破坏用户合法同名文件"
    leftovers = sorted(p.name for p in root.iterdir() if p.name not in ("x.md", "x.md.part"))
    assert leftovers == [], f"残留临时文件: {leftovers}"
