from __future__ import annotations

import html as html_lib
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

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


def _get_status(url):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def _raw_status(server, head: bytes, body: bytes = b"") -> int:
    s = socket.create_connection(
        ("127.0.0.1", server.httpd.server_address[1]), timeout=10)
    try:
        s.sendall(head + body)
        data = b""
        while b"\r\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        return int(data.split(b"\r\n", 1)[0].split()[1])
    finally:
        s.close()


@pytest.mark.parametrize("src", [
    '他说"**重点**是这里"',
    '这是"带[链接](a.md)的话"',
    '开头"*斜体*结尾"',
    '引号"跨 `code` 与 **粗体** 收尾"',
])
def test_smart_quotes_stay_paired_across_inline_elements(src):
    frag = mdview.markdown_to_fragment(src)
    assert frag.count('<span class="cq">“</span>') == 1, frag
    assert frag.count('<span class="cq">”</span>') == 1, frag


def test_smart_quote_state_resets_per_block():
    frag = mdview.markdown_to_fragment('第一段"甲"\n\n第二段"乙"')
    assert frag.count('<span class="cq">“</span>') == 2
    assert frag.count('<span class="cq">”</span>') == 2


def test_render_keys_include_presentation_font_size(server):
    text = "|a|b|\n|-|-|\n|1|2|\n\n正文\n"
    status, first = _post(f"{server.base_url}/render",
                          {"path": "note.md", "text": text, "have": [], "fs": 10.5})
    assert status == 200
    keys = first["keys"]
    assert keys and all(k.endswith("@10.5") for k in keys), keys
    assert all('data-k="%s"' % k in first["blocks"][k] for k in keys)

    status, second = _post(f"{server.base_url}/render",
                           {"path": "note.md", "text": text, "have": keys, "fs": 12})
    assert status == 200
    assert all(k.endswith("@12") for k in second["keys"])
    assert set(second["blocks"]) == set(second["keys"]), "字号变了却复用了旧块"

    status, third = _post(f"{server.base_url}/render",
                          {"path": "note.md", "text": text,
                           "have": second["keys"], "fs": 12})
    assert third["blocks"] == {}, "同字号同内容应完全命中缓存"


def test_render_preview_rechecks_sequence_after_typeset_wait():
    js = mdview.EDITOR_TEMPLATE + mdview.EXTRA_JS
    body = re.search(r"async function renderPreview\(force\)\{(.*?)\n\}",
                     js, re.S).group(1)
    assert "await fetch('/render'" in body
    assert body.count("if(seq!==_decoSeq) return;") >= 2, \
        "等 MathJax 排版期间可能又发起了新请求，返回后必须再验一次序号"


def test_export_rejects_stale_base_revision(root, server):
    doc = root / "note.md"
    doc.write_text("# v1\n", encoding="utf-8")
    base = server.document_revision(doc)
    doc.write_text("# v2 外部改的\n", encoding="utf-8")

    status, data = _post(f"{server.base_url}/export",
                         {"path": "note.md", "token": server.token,
                          "fs": 10.5, "base": base})
    assert status == 409 and data.get("error") == "conflict"
    assert data.get("rev") != base


def test_export_rejects_malformed_base(server):
    status, _ = _post(f"{server.base_url}/export",
                      {"path": "note.md", "token": server.token, "base": "not-a-number"})
    assert status == 400


def test_export_job_marks_stale_when_revision_changed(root, server, monkeypatch):
    doc = root / "note.md"
    doc.write_text("# 初始\n", encoding="utf-8")
    base = server.document_revision(doc)
    job = "job-stale"
    assert server.export_start(job, key=("note.md", "10.5", base)) == job

    def fake_export(_server, path, prog=None, pt=10.5, on_mode=None, guard=None):
        path.write_text("# 渲染期间被改\n", encoding="utf-8")
        return "note.pdf"

    monkeypatch.setattr(mdview, "export_pdf", fake_export)
    mdview._run_export_job(server, job, doc, 10.5, base)
    st = server.export_job(job)
    assert st["state"] == "done" and st["stale"] is True, st


def test_export_job_not_stale_when_version_unchanged(root, server, monkeypatch):
    doc = root / "note.md"
    doc.write_text("# 初始\n", encoding="utf-8")
    base = server.document_revision(doc)
    job = "job-fresh"
    assert server.export_start(job, key=("note.md", "10.5", base)) == job
    monkeypatch.setattr(mdview, "export_pdf",
                        lambda *_a, **_k: "note.pdf")
    mdview._run_export_job(server, job, doc, 10.5, base)
    st = server.export_job(job)
    assert st["state"] == "done" and st["stale"] is False, st


def test_export_guard_prevents_publishing_stale_output(root, server, monkeypatch):
    doc = root / "note.md"
    doc.write_text("# v1\n", encoding="utf-8")
    rev = server.document_revision(doc)

    def fake_cdp(_browser, _url, _pt, _note):
        doc.write_text("# v2 外部改的\n", encoding="utf-8")
        return b"%PDF-1.4\nrendered\n%%EOF\n"

    monkeypatch.setattr(mdview, "_find_browser", lambda: "edge")
    monkeypatch.setattr(mdview, "_cdp_pdf", fake_cdp)

    with pytest.raises(RuntimeError, match="作废"):
        mdview.export_pdf(server, doc,
                          guard=lambda: server.document_revision(doc) == rev)
    assert not (root / "note.pdf").exists(), "过期结果不能发布"
    assert not (root / "note-export.pdf").exists()
    leftovers = [p.name for p in root.iterdir() if p.name.startswith(".wk-pdf-")]
    assert leftovers == []


def test_export_client_aborts_on_save_failure_and_base_mismatch():
    js = mdview.EDITOR_TEMPLATE + mdview.EXTRA_JS
    body = re.search(r"exportPdf=async function\(\)\{(.*?)\n  \};", js, re.S).group(1)
    assert body.index("busy=true") < body.index("await saveNow()"), \
        "busy 必须在第一个 await 之前置位，避免并发导出"
    assert "if(!saved)" in body and "已取消导出" in body
    assert "base:rev0" in body, "导出请求必须带上已保存的版本号"
    assert "s.stale" in body or "s.stale" in body.replace(" ", ""), body
    assert "stale=!!s.stale" in body
    assert "_baseRev!==rev0" in body and "pdfRel=null" in body, \
        "导出期间版本变化必须作废旧结果"


def test_watchdog_stops_after_last_client_leaves(root, server, monkeypatch):
    monkeypatch.setattr(mdview, "_LEAVE_GRACE", 0.05)
    cid = server.new_client()
    t = threading.Thread(target=mdview._idle_watchdog, args=(server, 3600.0), daemon=True)
    t.start()
    try:
        time.sleep(1.2)
        assert t.is_alive(), "还有活页面时 watchdog 不能退出"
        server.client_gone(cid)
        t.join(5)
        assert not t.is_alive(), "最后一个页面走了，宽限期过后 watchdog 必须退出"
        assert server.should_stop(3600) is True
    finally:
        if t.is_alive():
            server.client_gone("")


def test_watchdog_survives_delayed_back_navigation(root, server, monkeypatch):
    monkeypatch.setattr(mdview, "_LEAVE_GRACE", 0.05)
    old = server.new_client()
    t = threading.Thread(target=mdview._idle_watchdog, args=(server, 3600.0), daemon=True)
    t.start()
    try:
        server.client_gone(old)
        fresh = server.new_client()
        time.sleep(1.5)
        assert t.is_alive(), "新页面已经登记，watchdog 不能因为旧截止时间退出"
        assert server.should_stop(3600) is False
        server.client_gone(fresh)
        t.join(5)
        assert not t.is_alive()
    finally:
        if t.is_alive():
            server.client_gone("")


def test_running_export_keeps_server_alive(root, server, monkeypatch):
    monkeypatch.setattr(mdview, "_LEAVE_GRACE", 0.0)
    assert server.export_start("keepalive-job") == "keepalive-job"
    server.client_gone("")
    assert server.should_stop(3600) is False, "导出渲染期间不能把服务关掉"
    server.export_update("keepalive-job", state="done")
    assert server.should_stop(3600) is True


def test_math_scanner_skips_code_and_currency():
    assert mdview._math_spans("公式 $x$ 结束")
    assert mdview._math_spans("$$\\alpha$$")
    assert mdview._math_spans("`$x$`") == []
    assert mdview._math_spans("```\n$x$\n```") == []
    assert mdview._math_spans("~~~py\n$x$\n~~~") == []
    assert mdview._math_spans("价格 $5 和 $10") == []
    assert mdview._math_spans("$5-$10") == []


def test_math_placeholder_does_not_collide_with_document_text():
    frag = mdview.markdown_to_fragment("MJXMATH0Z 与 $x$")
    assert "MJXMATH0Z" in frag, "占位符冲突时正文被吃了"
    assert "$x$" in frag


def test_oversized_body_is_rejected_without_reading(server):
    host = "127.0.0.1:%d" % server.httpd.server_address[1]
    head = ("POST /render HTTP/1.1\r\nHost: %s\r\n"
            "Content-Type: application/json\r\nContent-Length: %d\r\n\r\n"
            % (host, mdview._MAX_BODY_BYTES + 1)).encode()
    assert _raw_status(server, head) == 413


def test_bad_content_length_is_rejected(server):
    host = "127.0.0.1:%d" % server.httpd.server_address[1]
    head = ("POST /render HTTP/1.1\r\nHost: %s\r\n"
            "Content-Type: application/json\r\nContent-Length: abc\r\n\r\n" % host).encode()
    assert _raw_status(server, head) == 400


def test_non_json_content_type_is_rejected(server):
    host = "127.0.0.1:%d" % server.httpd.server_address[1]
    head = ("POST /render HTTP/1.1\r\nHost: %s\r\n"
            "Content-Type: text/plain\r\nContent-Length: 2\r\n\r\n" % host).encode()
    assert _raw_status(server, head, b"{}") == 415


def test_broken_or_non_object_json_is_rejected(server):
    host = "127.0.0.1:%d" % server.httpd.server_address[1]
    head = ("POST /render HTTP/1.1\r\nHost: %s\r\n"
            "Content-Type: application/json\r\nContent-Length: 3\r\n\r\n" % host).encode()
    assert _raw_status(server, head, b"xxx") == 400

    head = ("POST /render HTTP/1.1\r\nHost: %s\r\n"
            "Content-Type: application/json\r\nContent-Length: 2\r\n\r\n" % host).encode()
    assert _raw_status(server, head, b"[]") == 400


def test_export_jobs_are_deduped_and_capped(server):
    first = server.export_start("job-a", key=("doc", "10.5", 1))
    assert first == "job-a"
    assert server.export_start("job-b", key=("doc", "10.5", 1)) == "job-a"
    for i in range(mdview._MAX_RUNNING_EXPORTS - 1):
        assert server.export_start("fill-%d" % i) == "fill-%d" % i
    assert server.export_start("overflow") is None


def test_finished_export_ttl_never_evicts_running_job(server):
    assert server.export_start("long-running") == "long-running"
    with server._export_lock:
        server.exports["long-running"]["t"] = time.monotonic() - mdview._EXPORT_TTL - 1
    assert server.export_start("fresh-job") == "fresh-job"
    assert server.export_job("long-running") is not None, "运行中的任务不能被 TTL 清掉"


def test_relative_link_percent_encoding_is_not_doubled(root, server):
    (root / "a b.md").write_text("# t\n", encoding="utf-8")
    out = mdview._relativize('<a href="a%20b.md">文档</a>', root, "note.md")
    href = re.search(r'href="([^"]+)"', out).group(1)
    href = html_lib.unescape(href)
    assert "%2520" not in href, "路径被重复 URL 编码"
    assert "path=a+b.md" in href
    assert _get_status(server.base_url + href) == 200


def test_html_entity_is_not_part_of_the_filename(root, server):
    (root / "a&b.md").write_text("# t\n", encoding="utf-8")
    out = mdview._relativize('<a href="a&amp;b.md">x</a>', root, "note.md")
    href = re.search(r'href="([^"]+)"', out).group(1)
    assert "path=a%26b.md" in href, href
    assert "path=a&amp;b.md" not in href
    assert _get_status(server.base_url + href) == 200


def test_malformed_uri_does_not_break_relativize(root):
    out = mdview._relativize('<a href="http://[::1">x</a>', root, "note.md")
    assert 'href="http://[::1"' in out, "畸形 URI 保持原样，不能让整篇渲染失败"


def test_heartbeat_clears_connection_not_save_failure():
    js = mdview.EXTRA_JS
    ping = re.search(r"window\.__wkPing = async function\(\)\{(.*?)\n\};",
                     js, re.S).group(1)
    assert "_saveDown" in ping and "_clearOffline();" in ping
    assert "saveDown = false" not in ping, "心跳不能顺手清掉保存失败提示"
    assert "flushSave()" in ping and "scheduleSave(" not in ping

    clear = re.search(r"function _clearOffline\(\)\{([^}]*)\}", js).group(1)
    assert "_connDown" in clear and "_saveDown" not in clear

    save_body = re.search(r"async function flushSave\(force\)\{(.*?)\n\}",
                          js, re.S).group(1)
    assert "_saveDown = false" in save_body, "只有真正保存成功才清保存失败标记"
    assert "status===0 || res.status>=500" in save_body, "只对网络错误/5xx 重试"


def test_leave_falls_back_when_beacon_is_rejected():
    js = mdview.EXTRA_JS
    leave = re.search(r"window\.__wkLeave = function\(e\)\{(.*?)\n\};",
                      js, re.S).group(1)
    assert "keepalive:true" in leave, "sendBeacon 失败时要用 keepalive fetch 兜底"
    assert "sent" in leave


def test_cli_success_without_output_never_publishes_old_pdf(root, server, monkeypatch):
    doc = root / "note.md"
    doc.write_text("# t\n", encoding="utf-8")
    old = root / "note.pdf"
    old_bytes = b"%PDF-1.4\nOLD\n%%EOF\n"
    old.write_bytes(old_bytes)

    monkeypatch.setattr(mdview, "_find_browser", lambda: "edge")
    monkeypatch.setenv("MDVIEW_NO_CDP", "1")
    monkeypatch.setattr(mdview, "_cli_pdf", lambda *_a, **_k: None)

    with pytest.raises(RuntimeError):
        mdview.export_pdf(server, doc)

    assert old.read_bytes() == old_bytes, "导出失败绝不能动到旧 PDF"
    leftovers = [p.name for p in root.iterdir() if p.name.startswith(".wk-pdf-")]
    assert leftovers == [], "失败后不能留下 staging 目录"
    published = [p.name for p in root.iterdir() if p.name.startswith("note-export")]
    assert published == [], "没有有效输出时不能发布新文件"


def test_verify_pdf_requires_complete_pdf(root):
    half = root / "half.pdf"
    half.write_bytes(b"%PDF-1.4\nno end marker")
    with pytest.raises(RuntimeError, match="%%EOF"):
        mdview._verify_pdf(half)
    html_like = root / "fake.pdf"
    html_like.write_bytes(b"<html>not pdf</html>")
    with pytest.raises(RuntimeError, match="%PDF"):
        mdview._verify_pdf(html_like)


def test_needs_math_matches_real_delimiters():
    assert mdview._needs_math("公式 $x^2$")
    assert mdview._needs_math("$$\\int_0^1 f$$")
    assert not mdview._needs_math("价格 $5 和 $10")
    assert not mdview._needs_math("`$x$`")
    assert not mdview._needs_math("```\n$x$\n```")


def test_print_page_declares_math_requirement(root, server):
    math_doc = root / "math.md"
    math_doc.write_text("公式 $x^2$\n", encoding="utf-8")
    html = mdview._print_html(math_doc, server, 10.5)
    assert "window.__mdviewNeedsMath=true" in html

    plain = root / "plain.md"
    plain.write_text("价格 $5 和 $10\n", encoding="utf-8")
    html = mdview._print_html(plain, server, 10.5)
    assert "window.__mdviewNeedsMath=false" in html


def test_print_ready_js_reports_mathjax_failure():
    js = mdview._PRINT_READY_JS
    assert "window.__mdviewReady=-1" in js
    assert "MathJax 未加载" in js
    assert "startup.promise" in js and "typesetPromise" in js


class _FakeReadyWs:
    def __init__(self, values, err="MathJax 未加载，公式无法渲染"):
        self.values = list(values)
        self.err = err
        self.seen = []

    def call(self, method, params=None):
        self.seen.append(method)
        if method != "Runtime.evaluate":
            raise AssertionError("unexpected CDP method: " + method)
        expr = (params or {}).get("expression", "")
        if expr == mdview._PRINT_READY_JS:
            return {"result": {"value": self.values.pop(0)}}
        return {"result": {"value": self.err}}


def test_page_ready_raises_on_mathjax_failure():
    ws = _FakeReadyWs([0, -1])
    with pytest.raises(RuntimeError, match="MathJax 未加载"):
        mdview._await_page_ready(ws, time.monotonic() + 5)


def test_page_ready_waits_then_succeeds():
    ws = _FakeReadyWs([0, 0, 1])
    mdview._await_page_ready(ws, time.monotonic() + 5)
    assert ws.values == []


def test_page_ready_times_out_instead_of_reporting_ready():
    ws = _FakeReadyWs([0] * 1000)
    with pytest.raises(RuntimeError, match="超时"):
        mdview._await_page_ready(ws, time.monotonic() + 0.01)
