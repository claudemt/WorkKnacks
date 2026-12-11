from __future__ import annotations

import json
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


def _edit_url(root, server, name="note.md"):
    rel = urllib.parse.quote(name)
    return f"{server.base_url}/edit?path={rel}&token={urllib.parse.quote(server.token)}"


def _save(server, name, text, **extra):
    import urllib.request

    payload = {"path": name, "text": text, "token": server.token, **extra}
    req = urllib.request.Request(
        f"{server.base_url}/save",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, {}
    except urllib.error.HTTPError as e:
        return e.code, {}


def test_editor_page_has_autosave_and_leave_hooks(root, server):
    (root / "note.md").write_text("# t\n", encoding="utf-8")
    import urllib.request

    with urllib.request.urlopen(_edit_url(root, server), timeout=20) as r:
        body = r.read().decode("utf-8")

    assert "scheduleSave" in body
    assert "flushSave" in body
    assert "window.__wkLeave" in body
    assert "window.__wkPing" in body
    assert "persisted" in body


def test_save_with_bye_writes_then_requests_shutdown(root, server):
    p = root / "note.md"
    p.write_text("旧内容\n", encoding="utf-8")
    assert server.stop_requested is False
    status, _ = _save(server, "note.md", "最后的改动\n", bye=True)
    assert status == 204
    assert p.read_text(encoding="utf-8") == "最后的改动\n"
    assert server.stop_requested is True


def _view(server, name):
    url = f"{server.base_url}/view?path={urllib.parse.quote(name)}"
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.read().decode("utf-8")


def _ping(server, cid):
    with urllib.request.urlopen(f"{server.base_url}/ping?c={cid}", timeout=20) as r:
        return r.status


def _bye(server, cid=""):
    url = f"{server.base_url}/bye" + (f"?c={cid}" if cid else "")
    req = urllib.request.Request(url, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def test_link_navigation_keeps_server_alive(root, server):
    (root / "a.md").write_text("# a\n", encoding="utf-8")
    (root / "b.md").write_text("# b\n", encoding="utf-8")
    _ping(server, "page-a")
    _view(server, "b.md")
    _bye(server, "page-a")
    assert server.stop_requested is False
    assert server.should_stop(3600) is False


def test_back_navigation_revives_server(root, server, monkeypatch):
    monkeypatch.setattr(mdview, "_LEAVE_GRACE", 0.05)
    (root / "a.md").write_text("# a\n", encoding="utf-8")
    _ping(server, "page-b")
    _bye(server, "page-b")
    time.sleep(0.12)
    _view(server, "a.md")
    assert server.stop_requested is False
    assert server.should_stop(3600) is False


def test_other_tab_keeps_server_alive(root, server, monkeypatch):
    monkeypatch.setattr(mdview, "_LEAVE_GRACE", 0.05)
    tab1 = server.new_client()
    tab2 = server.new_client()
    _ping(server, tab1)
    _ping(server, tab2)
    _bye(server, tab1)
    time.sleep(0.12)
    assert server.should_stop(3600) is False, "还有别的页面在看，不能关"


def test_last_page_leaving_stops_server(root, server, monkeypatch):
    monkeypatch.setattr(mdview, "_LEAVE_GRACE", 0.05)
    only = server.new_client()
    _ping(server, only)
    _bye(server, only)
    time.sleep(0.12)
    assert server.should_stop(3600) is True, "页面都走了，宽限期过后该退出"


def test_forged_client_id_does_not_keep_server_alive(root, server, monkeypatch):
    monkeypatch.setattr(mdview, "_LEAVE_GRACE", 0.0)
    server.client_gone("")
    server.client_alive("forged-page")
    server.client_alive("")
    server.client_alive("../../bad")
    assert server.should_stop(3600) is True, "未知/畸形 cid 不能无限续命"


def test_pages_carry_client_id(root, server):
    body = _editor_body(root, server)
    assert "const CID" in body
    assert "/ping?c=" in body
    assert "/bye?c=" in body
    assert "pageshow" in body
    view = _view(server, "note.md")
    assert "/ping?c=" in view and "/bye?c=" in view and "pageshow" in view


def test_idle_default_is_long_enough():
    import inspect

    src = inspect.getsource(mdview.main)
    assert "default=3600" in src, "空闲退出应设为 1 小时，避免后台标签页被误杀"


def _editor_body(root, server):
    (root / "note.md").write_text("# t\n", encoding="utf-8")
    import urllib.request

    with urllib.request.urlopen(_edit_url(root, server), timeout=20) as r:
        return r.read().decode("utf-8")


def test_autosave_is_not_too_eager(root, server):
    import re

    body = _editor_body(root, server)
    m = re.search(r"const _AS_IDLE = (\d+), _AS_MAX = (\d+);", body)
    assert m, "找不到自动保存节奏常量"
    idle, max_gap = int(m.group(1)), int(m.group(2))
    assert idle >= 2000, f"停手落盘间隔太短({idle}ms)，会打断输入"
    assert max_gap >= 15000, f"连续输入兜底间隔太短({max_gap}ms)"


def test_typing_path_has_no_full_text_compare(root, server):
    body = _editor_body(root, server)
    assert "_editSeq" in body and "_savedSeq" in body
    assert "=== _savedText" not in body, "仍在用全文比对判断是否有改动"
    assert "source.value !== _savedText" not in body


def test_heartbeat_does_not_postpone_autosave(root, server):
    import re

    body = _editor_body(root, server)
    m = re.search(r"window\.__wkPing = async function\(\)\{(.*?)\n\};", body, re.S)
    assert m, "找不到心跳实现"
    assert "scheduleSave(" not in m.group(1), "心跳里不能调用 scheduleSave"


def test_autosave_waits_for_ime_composition(root, server):
    body = _editor_body(root, server)
    assert "compositionstart" in body
    assert "compositionend" in body
    assert "if(_composing) return false;" in body


def test_no_dead_save_path_left(root, server):
    body = _editor_body(root, server)
    assert "sT=null" not in body, "残留已废弃的 sT 定时器"
    assert "_oSn" not in body, "残留废弃的 saveNow 包装器"


def test_save_leaves_no_part_file(root, server):
    p = root / "note.md"
    p.write_text("a\n", encoding="utf-8")
    _save(server, "note.md", "b\n")
    left = sorted(x.name for x in root.iterdir())
    assert left == ["note.md"], f"不该留下临时文件: {left}"


def test_save_preserves_crlf(root, server):
    p = root / "crlf.md"
    p.write_bytes("# 标题\r\n\r\n正文\r\n".encode("utf-8"))
    _save(server, "crlf.md", "# 标题\n\n正文改过\n")
    raw = p.read_bytes()
    assert b"\r\n" in raw
    assert raw.replace(b"\r\n", b"") .find(b"\n") == -1, "混进了裸 LF"
    assert raw.decode("utf-8") == "# 标题\r\n\r\n正文改过\r\n"


def test_save_preserves_lf(root, server):
    p = root / "lf.md"
    p.write_bytes("# 标题\n\n正文\n".encode("utf-8"))
    _save(server, "lf.md", "# 标题\n\n正文改过\n")
    raw = p.read_bytes()
    assert b"\r" not in raw


def test_server_speaks_http11(server):
    handler = server._make_handler()
    assert handler.protocol_version == "HTTP/1.1"
    assert handler.timeout and handler.timeout > 0


def test_connection_is_reused(server):
    import http.client

    host, port = "127.0.0.1", server.httpd.server_address[1]
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        for _ in range(5):
            conn.request("GET", "/ping")
            r = conn.getresponse()
            r.read()
            assert r.status == 204
            assert r.version == 11
    finally:
        conn.close()


def test_ime_primary_language_parsing():
    from app.core import ime

    assert ime._primary(0x04090409) == 0x09
    assert ime._primary(0x08040804) == 0x04


def test_ime_can_be_switched_off(monkeypatch):
    from app.core import ime

    monkeypatch.setenv("MD_EDITOR_IME", "0")
    assert ime.enabled() is False
    guard = ime.ImeGuard().start()
    assert guard.running is False
    guard.stop()


def test_ime_hint_matches_editor_title():
    from app.core import ime

    assert ime.WINDOW_HINT == "编辑 · "
    assert "编辑 · __TITLE__" in mdview.EDITOR_TEMPLATE


def test_ime_mode_bit_means_chinese():
    from app.core import ime

    assert ime.chinese_mode(0x0401) is True
    assert ime.chinese_mode(0x0400) is False
    assert ime.chinese_mode(0x0000) is False


def test_ime_picks_microsoft_pinyin_layout(monkeypatch):
    from app.core import ime

    monkeypatch.setattr(ime, "installed_layouts", lambda: [0x04090409, 0x08040804])
    assert ime.chinese_layout() == 0x08040804

    monkeypatch.setattr(ime, "installed_layouts", lambda: [0x04090409])
    assert ime.chinese_layout() is None, "只有英文布局时不该硬撑"


class _World:

    def __init__(self, layout=0x08040804, mode=0x0401):
        self.fg = 4242
        self.layout = layout
        self.mode = mode
        self.now = 1000.0
        self.layout_requests = []
        self.mode_writes = []


def _guard(monkeypatch, world):
    from app.core import ime

    class _Clock:
        @staticmethod
        def monotonic():
            return world.now

    monkeypatch.setattr(ime, "time", _Clock)
    monkeypatch.setattr(ime, "foreground_window", lambda: world.fg)
    monkeypatch.setattr(ime, "window_text", lambda h: "编辑 · a.md")
    monkeypatch.setattr(ime, "layout_of_window", lambda h: world.layout)
    monkeypatch.setattr(ime, "conversion_mode", lambda h: world.mode)

    def _set(h, m):
        world.mode_writes.append(m & 0xFFFF)
        world.mode = m & 0xFFFF
        return True

    monkeypatch.setattr(ime, "set_conversion_mode", _set)
    monkeypatch.setattr(ime, "request_layout",
                        lambda h, hkl: world.layout_requests.append(hkl) or True)

    g = ime.ImeGuard()
    g._layout = 0x08040804
    return g


def test_ime_forces_english_when_entering(monkeypatch):
    world = _World(mode=0x0401)
    g = _guard(monkeypatch, world)

    g._tick()

    assert world.mode == 0x0000, "进场应切英文"
    assert world.mode_writes == [0x0000]


def test_ime_respects_user_shift_and_restores_it(monkeypatch):
    world = _World(mode=0x0401)
    g = _guard(monkeypatch, world)
    g._tick()
    assert world.mode == 0x0000

    world.now += 1.0
    world.mode = 0x0401
    g._tick()
    assert world.mode == 0x0401
    assert g._states[world.fg]["user_mode"] == 0x0401

    world.now += 0.5
    g._tick()
    assert world.mode == 0x0401, "稳定期不许抢回英文"

    world.fg = 0
    g._tick()
    world.fg = 4242
    world.now += 1.0
    writes = len(world.mode_writes)
    g._tick()
    assert world.mode == 0x0401, "切回来应恢复用户上次的中文选择"
    assert len(world.mode_writes) == writes, "已经一致就不该再写"


def test_ime_switches_layout_before_touching_mode(monkeypatch):
    world = _World(layout=0x04090409, mode=0x0401)
    g = _guard(monkeypatch, world)

    g._tick()

    assert world.layout_requests == [0x08040804]
    assert world.mode_writes == [], "布局还没切过来时不该动模式"


def test_ime_stops_fighting_layout_after_grace(monkeypatch):
    from app.core import ime

    world = _World(layout=0x04090409)
    g = _guard(monkeypatch, world)

    g._tick()
    world.now += 1.1
    g._tick()
    world.now += ime.LAYOUT_GRACE + 1
    g._tick()

    assert len(world.layout_requests) == 2
    assert world.mode_writes == []


def test_block_ranges_align_with_split_blocks():
    text = "# 一\n\n正文 A\n\n```py\nx=1\n```\n\n- 列表\n- 列表2\n"
    lines, ranges = mdview.block_ranges(text)
    assert ["\n".join(lines[s:e]) for s, e in ranges] == [
        "# 一",
        "正文 A",
        "```py\nx=1\n```",
        "- 列表\n- 列表2",
    ]
    assert [s for s, _e in ranges] == [0, 2, 4, 8]
    for s, e in ranges:
        assert lines[s].strip(), "块不会以空行开头"
        assert e <= len(lines)


def test_render_reports_block_start_lines(server):
    text = "# 一\n\n正文 A\n\n正文 B\n"
    req = urllib.request.Request(
        f"{server.base_url}/render",
        data=json.dumps({"path": "note.md", "text": text, "have": []}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode("utf-8"))
    assert len(d["lines"]) == len(d["keys"])
    assert d["lines"] == sorted(d["lines"]), "块行号必须递增"
    src = text.split("\n")
    for ln in d["lines"]:
        assert src[ln].strip(), f"第 {ln} 行是空行，不该成为块的起点"


def test_editor_has_gutter_wrap_and_line_mapping():
    js = mdview.EDITOR_TEMPLATE + mdview.EXTRA_JS
    assert "counter-increment:mmln" in js and "content:counter(mmln)" in js
    assert "mmPatch" in js and "className='mml'" in js, "逐行渲染 + 增量更新"
    assert "wrapBtn" in js and "mdview.wrap" in js, "软换行开关与记忆"
    assert "data-l" in js and "mmLineOffset" in js, "按行号定位，不按标题"
    for dead in ("MM_SEG", "mmWin(", "MM_WINTXT", "srcHeadLines"):
        assert dead not in js, f"旧实现残留: {dead}"


def test_overlay_box_is_css_driven_not_pixel_snapshot():
    js = mdview.EDITOR_TEMPLATE + mdview.EXTRA_JS
    assert "position:absolute;inset:0" in js, "覆盖层靠 inset:0 撑满，宽度自动跟随面板"
    assert "mdhl.style.width" not in js and "mdhl.style.height" not in js, "不许再快照像素宽高"
    assert "calc(18px + var(--sbw,0px))" in js, "右侧要补滚动条宽度"
    assert "source.offsetWidth-source.clientWidth" in js, "滚动条宽度按当次布局实测"


def test_line_nodes_built_one_by_one_into_fragment():
    js = mdview.EDITOR_TEMPLATE + mdview.EXTRA_JS
    assert "createDocumentFragment" in js, "批量插入前先攒 fragment"
    assert "box.insertBefore(frag,ref)" in js
    assert "tmp.innerHTML" not in js, "不许把多行拼成一个大字符串再解析"


def test_stale_pdf_is_invalidated():
    import re

    js = mdview.EDITOR_TEMPLATE + mdview.EXTRA_JS
    inp = re.search(r"source\.addEventListener\('input',function\(\)\{.*?\}\);", js, re.S)
    assert inp, "找不到 input 监听"
    assert "pdfRel=null" in inp.group(0), "输入后要作废缓存的 PDF"

    chg = re.search(r"sel\.addEventListener\('change',function\(\)\{.*?\n  \}\);", js, re.S)
    assert chg, "找不到字号选择监听"
    handler = chg.group(0)
    assert "pdfRel=null" in handler, "改字号后要作废缓存的 PDF"
    assert handler.index("pdfRel=null") < handler.index("exportPdf()"), "先作废再重做"


def test_all_help_doc_targets_exist():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    docs = {p.stem for p in (root / "app" / "docs").glob("*.md")}
    assert docs, "没有找到任何帮助文档"
    for py in (root / "app").rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"open_docs\(\s*['\"]([\w-]+)['\"]", text):
            assert m.group(1) in docs, f"{py.name} 指向不存在的帮助文档：{m.group(1)}"
