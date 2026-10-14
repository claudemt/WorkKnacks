"""WorkKnacks 内置 Markdown 引擎的测试。

原则：**默认不联网、不依赖浏览器**。所有用例都在本机零副作用地跑完；需要浏览器或需要下载
前端库的用例会自行 skip，而不是失败。

运行：
    pip install pytest
    python -m pytest tests/test_mdview.py -q
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import threading
import time
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

import pytest

from src.library import md as mdview


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """把「本地缓存已就绪」直接钉死，避免任何用例真的去联网下载前端库。"""
    monkeypatch.setattr(mdview, "_ASSET_READY", {k: True for k, *_ in mdview._ASSETS})
    yield


@pytest.fixture
def doc(tmp_path):
    """一个临时目录 + 一份覆盖各种语法的 md，外加一个用于测试越界的邻居目录。"""
    (tmp_path / "note.md").write_text(
        "---\ntitle: t\n---\n\n# 一级标题\n\n"
        "正文里有 **粗体**、*斜体*、`inline code`、[链接](https://example.com/a)。\n\n"
        "行内公式 $E=mc^2$ 与块级：\n\n$$\n\\int_0^1 x\\,dx = \\frac12\n$$\n\n"
        "> 引用\n\n- 列表项\n- 又一项\n\n1. 有序\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n---\n\n"
        "```python\ndef f(x):\n    # 中文注释\n    return x + 1\n```\n",
        encoding="utf-8")
    outside = tmp_path.parent / "outside.md"
    outside.write_text("# 不该被访问到\n", encoding="utf-8")
    return {"root": tmp_path, "abs": tmp_path / "note.md", "outside": outside}


@pytest.fixture
def server(doc):
    srv = mdview.MDViewServer(str(doc["root"]))
    srv.start()
    try:
        yield srv
    finally:
        srv.stop()


def get(url: str, expect: int = 200):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code != expect:
            raise
        return e.code, ""


def get_json(url: str, expect: int = 200):
    """和 get() 一样，但把响应体解析成 JSON 再返回。"""
    status, body = get(url, expect)
    return status, (json.loads(body) if body else {})


def post(url: str, payload: dict):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, {}


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------

def test_version_is_semver():
    assert mdview.__version__.count(".") == 2


def test_inline_formatting():
    out = mdview._inline("**b** 与 *i* 与 `c` 与 [t](http://x/y)")
    assert "<strong>b</strong>" in out
    assert "<em>i</em>" in out
    assert "<code>c</code>" in out
    assert '<a href="http://x/y">t</a>' in out


def test_inline_escapes_html():
    assert "&lt;script&gt;" in mdview._inline("<script>alert(1)</script>")


def test_fragment_covers_blocks():
    frag = mdview.markdown_to_fragment(
        "# 标题\n\n正文 **粗**。\n\n```python\nx = 1\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert "标题" in frag and "粗" in frag
    # 围栏代码与表格至少要产出对应标签（具体形态取决于装了哪个渲染器）
    assert "<pre" in frag or "<code" in frag
    assert "<table" in frag or "<td" in frag


def test_fragment_handles_cjk_and_math():
    frag = mdview.markdown_to_fragment("设 $H \\le G$，则 $$|G|=[G:H]|H|$$。")
    assert "$" in frag  # 公式原样留给浏览器里的 MathJax


# ---------------------------------------------------------------------------
# ATX 标题规范化：裸 # / #标题（无空格）应识别为标题，代码块内不误伤
# ---------------------------------------------------------------------------

def test_bare_hash_is_heading():
    frag = mdview.markdown_to_fragment("#")
    assert "<h1" in frag


def test_hash_without_space_is_heading():
    frag = mdview.markdown_to_fragment("#标题")
    assert "<h1>标题</h1>" in frag


def test_hash_with_space_still_heading():
    frag = mdview.markdown_to_fragment("# 标题")
    assert "<h1>标题</h1>" in frag


def test_six_hashes_are_h6():
    assert "<h6>标题</h6>" in mdview.markdown_to_fragment("######标题")
    assert "<h6>标题</h6>" in mdview.markdown_to_fragment("###### 标题")


def test_normalize_atx_headings_contract():
    """规范化函数自身的契约：7 个及以上 # 不动；裸 # 与 #标题补空格；已有空格不动。"""
    norm = mdview._normalize_atx_headings
    assert norm("#######x") == "#######x"
    assert norm("#######") == "#######"
    assert norm("#标题") == "# 标题"
    assert norm("#") == "# "
    assert norm("# 标题") == "# 标题"
    assert norm("> # 引用") == "> # 引用"
    assert norm("- # 列表") == "- # 列表"
    assert norm("    # 缩进代码") == "    # 缩进代码"


def test_headings_inside_code_fence_untouched():
    src = "```python\n# 这是注释\nx = 1\n```"
    frag = mdview.markdown_to_fragment(src)
    assert "# 这是注释" in frag
    assert "<h1" not in frag


def test_headings_in_quote_and_list_still_render():
    """引用/列表里的 # 行不做规范化，交给解析器按原样渲染。"""
    frag = mdview.markdown_to_fragment("> # 引用里的标题")
    assert "<blockquote>" in frag and "<h1>引用里的标题</h1>" in frag
    frag2 = mdview.markdown_to_fragment("- # 列表里的标题")
    assert "<ul>" in frag2 and "<li>" in frag2 and "<h1>列表里的标题</h1>" in frag2


def test_bom_at_file_start_no_longer_breaks_headings():
    """UTF-8 BOM（\\ufeff）在行首会挡住 # 导致标题失效——必须剥离。"""
    frag = mdview.markdown_to_fragment("\ufeff# 上大分")
    assert "<h1>上大分</h1>" in frag
    frag2 = mdview.markdown_to_fragment("\ufeff# 上大分\n\n正文")
    assert "<h1>上大分</h1>" in frag2


def test_render_payload_strips_leading_bom(server):
    """/render 收到带 BOM 的 text 时应正确产出 h1（对应客户端编辑器场景）。"""
    status, data = post(server.base_url + "/render", {"text": "\ufeff# 上大分", "path": "note.md", "have": []})
    assert status == 200
    html = data.get("blocks", {}).get(data["keys"][0], "")
    assert "<h1>上大分</h1>" in html


def test_edit_page_strips_bom_from_src(doc, server):
    """打开带 BOM 的文件时，__SRC__ 不应再包含 \\ufeff，否则首行标题失效。"""
    bom = doc["root"] / "bom.md"
    bom.write_bytes(b"\xef\xbb\xbf" + "# 上大分\n".encode("utf-8"))
    status, body = get(f"{server.base_url}/edit?path=bom.md&token={server.token}")
    assert status == 200
    m = re.search(r'const SRC=("(?:[^"\\]|\\.)*")', body)
    assert m, "找不到 SRC 变量"
    import json as _json
    assert _json.loads(m.group(1)) == "# 上大分\n"   # BOM 已剥离，正文原样保留


# ---------------------------------------------------------------------------
# 打印页（导出 PDF 用的模板）
# ---------------------------------------------------------------------------

def test_clamp_pt():
    assert mdview.clamp_pt(8) == 8.0
    assert mdview.clamp_pt("9") == 9.0
    assert mdview.clamp_pt(7.5) == 7.5
    assert mdview.clamp_pt(5) == 6.0          # 下界
    assert mdview.clamp_pt(99) == 14.0        # 上界
    assert mdview.clamp_pt("abc") == mdview.PRINT_PT_DEFAULT
    assert mdview.clamp_pt(None) == mdview.PRINT_PT_DEFAULT
    assert mdview.clamp_pt("") == mdview.PRINT_PT_DEFAULT
    assert mdview.clamp_pt(float("nan")) == mdview.PRINT_PT_DEFAULT


def test_print_html_is_a4_with_per_page_margins(doc, server):
    """关键回归：纸张必须是带单位的 A4，页边距必须走 @page（逐页生效）。

    曾经写成 @page{size:A4} + article{padding}，结果纸张退回 Letter、且从第 2 页起没有上边距。
    """
    html = mdview._print_html(doc["abs"], server, 8)
    assert "@page{size:210mm 297mm;margin:18mm;}" in html
    # 纸张尺寸必须带单位：@page 里出现的每一个 size 都得是 210mm 297mm
    sizes = re.findall(r"@page\{[^}]*size:([^;}]+)", html)
    assert sizes and all(s.strip() == "210mm 297mm" for s in sizes), sizes
    # article 的 padding 必须是 0，否则会叠加到首尾页的边距上
    assert "article.markdown-body{max-width:none;width:auto;margin:0;padding:0;}" in html


def test_print_css_comments_are_well_formed(doc, server):
    """CSS 注释里出现占位符或注释结束符，会把紧跟其后的规则吃掉。

    真出过这个 bug：打印用的等宽字体规则紧跟在一条注释后面，而那条注释的正文里写了
    一个 `*/`，注释提前闭合，「多余的尾巴」被当成语法错误并把下一条规则一起吞了——
    表现是代码块在 PDF 里变成 Type3 位图字形（放大就糊、还搜不到）。
    这里直接验证：基础样式只被注入一次（占位符没有落进注释里）。
    """
    html = mdview._print_html(doc["abs"], server, 8)
    assert html.count(mdview.BASE_CSS) == 1, "BASE_CSS 被重复注入——占位符多半出现在注释里了"
    for css in re.findall(r"<style>(.*?)</style>", html, re.S):
        depth, i = 0, 0
        while i < len(css) - 1:
            if css[i:i + 2] == "/*":
                depth += 1
                i += 2
            elif css[i:i + 2] == "*/":
                depth -= 1
                assert depth >= 0, "出现了没有开头的注释结束符（会吃掉后面的规则）"
                i += 2
            else:
                i += 1
        assert depth == 0, "有注释没有闭合"


def test_print_code_font_is_print_safe(doc, server):
    """打印路径的等宽字体表里不能有可变字体（Cascadia Code）——Chrome 会把它出成 Type3 位图。"""
    html = mdview._print_html(doc["abs"], server, 8)
    rule = re.search(r"pre,code\{font-family:([^}]*)\}", html)
    assert rule, "打印页缺少 pre/code 的字体覆盖规则"
    assert "Cascadia" not in rule.group(1)
    assert "Consolas" in rule.group(1)


def test_print_html_applies_font_size(doc, server):
    html = mdview._print_html(doc["abs"], server, 7.5)
    assert "font-size:7.5pt" in html
    assert "__FS__" not in html


def test_print_html_uses_svg_mathjax(doc, server):
    """打印必须用 tex-svg（矢量），CHTML 会在 Chrome 打印路径里退化成 Type3 位图字形。"""
    html = mdview._print_html(doc["abs"], server, 8)
    assert "/asset/mathjax_svg" in html
    assert "/asset/mathjax" not in html.replace("/asset/mathjax_svg", "")
    assert "mtextInheritFont" in html


@pytest.mark.parametrize("placeholder", ["__TITLE__", "__CSS__", "__HIGHLIGHT__",
                                         "__MATHJAX__", "__CONTENT__", "__FS__", "__REL__",
                                         "__TOK__", "__SRC__", "__ABS_TEXT__", "__ABS_JS__",
                                         "__EXTRA__"])
def test_no_leftover_placeholders(doc, server, placeholder):
    """模板占位符一个都不能漏——漏了会直接把 __XXX__ 印在用户页面上。"""
    pages = [
        mdview._print_html(doc["abs"], server, 8),
        get(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")[1],
        get(f"{server.base_url}/view?path=note.md")[1],
    ]
    for page in pages:
        assert placeholder not in page, f"{placeholder} 未被替换"


# ---------------------------------------------------------------------------
# 编辑器页面里的交互控件
# ---------------------------------------------------------------------------

def test_editor_page_has_all_controls(server):
    _, html = get(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")
    for marker in ('id="mdhl"', 'id="hlBtn"', 'id="fsSel"', 'id="printBtn"',
                   'class="srcwrap"', 'id="source"'):
        assert marker in html, f"编辑页缺少 {marker}"
    # 进度条与 exportPdf 覆盖都来自注入的 EXTRA_JS
    assert "pgbar" in html and "exportstatus" in html
    # 源码着色叠层的关键 CSS：只改颜色，绝不能出现 font-weight/font-size 覆盖
    assert ".mdhl" in html


def test_editor_requires_token(server):
    assert get(f"{server.base_url}/edit?path=note.md", expect=403)[0] == 403


def test_view_does_not_require_token(server):
    """/view 只读，不要 token；正文是打开后由前端 fetch /render 填进去的，所以这里只看外壳。"""
    status, html = get(f"{server.base_url}/view?path=note.md")
    assert status == 200
    assert 'id="content"' in html and "/render" in html


# ---------------------------------------------------------------------------
# 服务路由与鉴权
# ---------------------------------------------------------------------------

def test_render_endpoint(server):
    _, data = post(f"{server.base_url}/render", {"path": "note.md", "text": "# 你好\n"})
    assert "你好" in data["html"]


def test_export_needs_token(server):
    assert post(f"{server.base_url}/export", {"path": "note.md"})[0] == 403


def test_exportstatus_unknown_job(server):
    q = urllib.parse.quote(server.token)
    _, data = get_json(f"{server.base_url}/exportstatus?id=nope&token={q}")
    assert data["state"] == "error"


def test_exportstatus_needs_token(server):
    assert get(f"{server.base_url}/exportstatus?id=x", expect=403)[0] == 403


def test_save_roundtrip(server, doc):
    status, data = post(f"{server.base_url}/save",
                        {"path": "note.md", "text": "# 改过了\n", "token": server.token})
    assert status == 200 and data["ok"] is True
    assert doc["abs"].read_text(encoding="utf-8") == "# 改过了\n"


def test_save_needs_token(server, doc):
    assert post(f"{server.base_url}/save", {"path": "note.md", "text": "x"})[0] == 403
    assert "一级标题" in doc["abs"].read_text(encoding="utf-8")  # 没被改动


def test_traversal_is_rejected(server, doc):
    with pytest.raises(PermissionError):
        server._resolve("../outside.md")
    with pytest.raises(PermissionError):
        server._resolve("../../etc/passwd")
    assert get(f"{server.base_url}/view?path=..%2Foutside.md", expect=403)[0] == 403


def test_non_markdown_is_rejected(server):
    with pytest.raises(PermissionError):
        server._resolve("note.txt")
    with pytest.raises(PermissionError):
        server._resolve("note.py")


def test_unknown_route_is_404(server):
    assert get(f"{server.base_url}/nope", expect=404)[0] == 404


def test_asset_route(server):
    """缓存存在时，资源由本地服务提供。"""
    if not (mdview.assets_dir() / "highlight.min.js").exists():
        pytest.skip("assets/ 里没有 highlight.min.js")
    status, body = get(f"{server.base_url}/asset/hljs")
    assert status == 200 and "hljs" in body


def test_asset_url_falls_back_to_cdn(monkeypatch):
    monkeypatch.setattr(mdview, "_ASSET_READY", {"hljs": False})
    assert mdview._asset_url("hljs").startswith("http")


# ---------------------------------------------------------------------------
# 需要浏览器的用例（没有就跳过）
# ---------------------------------------------------------------------------

@pytest.mark.skipif(mdview._find_browser() is None, reason="本机没有 Chrome/Edge")
def test_export_pdf_end_to_end(server, doc):
    """真出一份 PDF：验证 A4、逐页页边距、字号、以及页面里的公式确实是矢量。

    这条比较慢（要起无头浏览器，约 10–30s），但它守的是最容易悄悄坏掉的几条不变量。
    """
    pytest.importorskip("fitz", reason="需要 PyMuPDF 才能量 PDF 几何")
    import pymupdf as fitz

    rel = mdview.export_pdf(server, doc["abs"], pt=9)
    out = doc["root"] / rel
    assert out.exists() and out.stat().st_size > 0

    pdf = fitz.open(str(out))
    mm = lambda v: round(v * 25.4 / 72, 1)
    assert abs(mm(pdf[0].rect.width) - 210) < 1.0   # A4
    assert abs(mm(pdf[0].rect.height) - 297) < 1.0

    tops = []
    for page in pdf:
        blocks = [b for b in page.get_text("blocks") if b[4].strip()]
        if blocks:
            tops.append(mm(min(b[1] for b in blocks)))
    assert tops, "PDF 里没有文字"
    assert min(tops) >= 15.0, f"有页面几乎贴到纸边（最小上边距 {min(tops)}mm）"

    assert sum(1 for i in range(pdf.page_count)
               for f in pdf[i].get_fonts() if f[2] == "Type3") == 0, "出现了 Type3 位图字形"
    pdf.close()


# ---------------------------------------------------------------------------
# 块级切分与块级缓存（编辑器增量渲染的地基）
#
# 这里的验收标准是「逐块等价」：render_blocks(doc) 的第 i 块必须等于「把该块源码单独
# 喂给 markdown_to_fragment」的结果。**不是** "".join(逐块) == markdown_to_fragment(整篇)
# ——后者已被实测证伪：Python-Markdown 相邻块之间的分隔符不固定（</table>\n\n<p> vs \n），
# 那是拼接口径问题，与渲染正确性无关。
# ---------------------------------------------------------------------------

def test_split_no_empty_blocks():
    """连续空行（含首尾、纯空白行）不能吐出空块——空块会让增量渲染凭空多插入换行。"""
    for text in ["", "\n", "\n\n\n", "   \n\t\n",
                 "a\n\n\n\n b\n", "\n\n# 标题\n\n\n", "a\n\n   \n\t\nb"]:
        blocks = mdview.split_md_blocks(text)
        assert all(b.strip() for b in blocks), (text, blocks)
    assert mdview.split_md_blocks("") == []


def test_split_fence_with_blank_lines():
    """围栏代码块里的空行不是块分隔符——切错了会把一个代码块劈成两半。"""
    text = "前言\n\n```python\na = 1\n\n\nb = 2\n```\n\n后记\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert "a = 1" in blocks[1] and "b = 2" in blocks[1]
    assert blocks[1].startswith("```") and blocks[1].endswith("```")


def test_split_tilde_fence():
    """~~~ 也是围栏（Python-Markdown 的 fenced_code 认它），不认就会切坏。"""
    text = "前言\n\n~~~\nx = 1\n\n\ny = 2\n~~~\n\n后记\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert "x = 1" in blocks[1] and "y = 2" in blocks[1]


def test_split_fence_needs_matching_char_and_length():
    """``` 关不掉 ~~~，短围栏关不掉长围栏。"""
    text = "~~~\na\n\nb\n```\n\nc\n~~~\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 1, blocks
    assert "b" in blocks[0] and "c" in blocks[0]


def test_split_display_math_spanning_blank_line():
    r"""块级公式可以跨空行（_math_spans 是全篇扫描的），切分必须跟着它走。"""
    for op, cl in [("$$", "$$"), (r"\[", r"\]")]:
        text = "前言\n\n%s\n\frac{a}{b}\n\n\nc = d\n%s\n\n后记\n" % (op, cl)
        blocks = mdview.split_md_blocks(text)
        assert len(blocks) == 3, (op, blocks)
        assert "\frac{a}{b}" in blocks[1] and "c = d" in blocks[1]


def test_split_inline_math_does_not_span():
    r"""行内公式不参与切分——只有 $$ 和 \[ 才开未闭合区间。"""
    text = "含 $a\n\nb$ 的两段\n"
    assert len(mdview.split_md_blocks(text)) == 2


def test_split_front_matter():
    """前置元数据自成一块，且必须保持 --- 包夹的完整形态。"""
    text = "---\ntitle: t\nkey: v\n---\n\n# 标题\n\n正文\n"
    blocks = mdview.split_md_blocks(text)
    assert blocks[0].startswith("---") and blocks[0].endswith("---")
    assert "title: t" in blocks[0]


def test_split_raw_html_block_swallows_blank_lines():
    """未闭合的块级 HTML 标签里，空行不是分隔符。

    真实案例：<div class="center"> … </div> 包着一张 markdown 表格。Python-Markdown 的
    md_in_html 会把内部 markdown 当**字面文本**，所以整篇渲染时那张表不是表格。切分器若在
    空行处切开，单独渲染这个片段就会把它渲染成真表格 —— 两处不一致。
    """
    text = ('前言\n\n<div class="center">\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n</div>\n\n后记\n')
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert "<div" in blocks[1] and "</div>" in blocks[1] and "| a | b |" in blocks[1]
    assert mdview.markdown_to_fragment(blocks[1]).count("<table") == 0


def test_split_indented_continuation_merges_into_previous():
    """缩进续行要并进上一块。

    真实案例：4 空格缩进的 "- 全自动操作…" 单独成块时会被渲染成缩进代码块，
    在上下文里却是列表项。宁可多吞行（块变大、增量收益略降），也不能切错。
    """
    text = "- 第一项\n\n    - 缩进续行，仍是上面这个列表的一部分\n\n- 第二项\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 2, blocks
    assert "缩进续行" in blocks[0] and "第二项" in blocks[1]


def test_blocks_match_whole_document_text():
    """逐块渲染的文本内容与整篇渲染一致（剥掉标签比文本，避开分隔符口径）。"""
    text = ("# 标题\n\n段落一\n\n```py\nx=1\n\ny=2\n```\n\n> 引用\n\n- a\n- b\n\n"
            r"$$\n\int_0^1 x\n$$\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    strip = lambda s: re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", s))
    whole = strip(mdview.markdown_to_fragment(text))
    per_block = strip("".join(h for _, h in mdview.render_blocks(text, Path("."))))
    assert per_block == whole


def test_render_blocks_each_block_is_self_consistent(doc):
    """块级缓存的正确性契约：每块的结果 == 该块源码单独渲染的结果（逐字节）。"""
    text = doc["abs"].read_text(encoding="utf-8")
    pairs = mdview.render_blocks(text, doc["root"], "note.md")
    blocks = mdview.split_md_blocks(text)
    assert len(pairs) == len(blocks)
    for (key, frag), src in zip(pairs, blocks):
        assert key == mdview.block_key("note.md", src)
        assert frag == mdview._relativize(mdview.markdown_to_fragment(src),
                                          doc["root"], "note.md")
        assert key != mdview.block_key("note.md", src + "x")   # key 真的跟内容绑


def test_render_blocks_cache_hit_is_stable(doc):
    """同一份文档渲染两次：key 序列相同、块内容相同（缓存没有串味）。"""
    text = doc["abs"].read_text(encoding="utf-8")
    a = mdview.render_blocks(text, doc["root"], "note.md")
    b = mdview.render_blocks(text, doc["root"], "note.md")
    assert [k for k, _ in a] == [k for k, _ in b]
    assert [h for _, h in a] == [h for _, h in b]


def test_render_blocks_editing_one_block_keeps_other_keys(doc):
    """改一段文字：只有那一个块的 key 变，其余全部复用（增量渲染的前提）。"""
    text = doc["abs"].read_text(encoding="utf-8")
    before = [k for k, _ in mdview.render_blocks(text, doc["root"], "note.md")]
    after = [k for k, _ in mdview.render_blocks(text + "\n追加一段。\n", doc["root"], "note.md")]
    assert after[:-1] == before
    assert len(after) == len(before) + 1


def test_render_blocks_global_definition_falls_back_to_whole_document():
    """引用式链接定义是文档级语法，块级渲染会渲染错 → 必须退回整篇（只回一块）。"""
    for text in ["见 [文档][d]。\n\n# 标题\n\n[d]: https://example.com\n",
                 "见 [^n]。\n\n# 标题\n\n[^n]: 脚注内容\n"]:
        pairs = mdview.render_blocks(text, Path("."), "")
        assert len(pairs) == 1, text
    plain = "# 标题\n\n正文\n\n第二段\n"
    assert len(mdview.render_blocks(plain, Path("."), "")) == 3


def test_render_endpoint_have_returns_only_missing_blocks(server):
    """带 have 时只回传客户端没有的块；不带 have 时退回整篇 html（向后兼容）。"""
    text = "# 一\n\n段落 A\n\n# 二\n\n段落 B\n"
    _, full = post(f"{server.base_url}/render", {"path": "note.md", "text": text})
    assert "html" in full and "keys" not in full

    _, first = post(f"{server.base_url}/render",
                    {"path": "note.md", "text": text, "have": []})
    keys = first["keys"]
    assert len(keys) == 4 and set(first["blocks"]) == set(keys)
    assert all(k in first["blocks"][k] and 'data-k="%s"' % k in first["blocks"][k]
               for k in keys)

    # 客户端已经有了前两块 → 只回后两块
    _, second = post(f"{server.base_url}/render",
                     {"path": "note.md", "text": text, "have": keys[:2]})
    assert second["keys"] == keys
    assert set(second["blocks"]) == set(keys[2:])

    # 重复 key（同样的块出现两次）按个数扣减，不会少回
    dup = "同样的段\n\n同样的段\n"
    _, d1 = post(f"{server.base_url}/render", {"path": "note.md", "text": dup, "have": []})
    _, d2 = post(f"{server.base_url}/render",
                 {"path": "note.md", "text": dup, "have": d1["keys"][:1]})
    assert len(d2["blocks"]) == 1


# ---------------------------------------------------------------------------
# 块级缓存的容量（这块出过一个「缓存比不用还慢 6 倍」的真 bug，必须有测试盯着）
# ---------------------------------------------------------------------------

def _count_renders(monkeypatch):
    """数一数 markdown_to_fragment 真的被调用了多少次（= 缓存未命中数）。"""
    calls = {"n": 0}
    real = mdview.markdown_to_fragment

    def spy(src):
        calls["n"] += 1
        return real(src)

    monkeypatch.setattr(mdview, "markdown_to_fragment", spy)
    return calls


def _doc_of_blocks(n: int) -> str:
    """造一份有 n 个块、且每块内容都不一样的文档（内容一样会共用同一个 key）。"""
    return "\n\n".join("第 %d 段。" % i for i in range(n))


def test_editing_one_block_rerenders_only_that_block(tmp_path, monkeypatch):
    """改一处只许重渲染一块——这是整个增量方案的全部意义所在。"""
    n = 400
    text = _doc_of_blocks(n)
    assert len(mdview.split_md_blocks(text)) == n

    mdview._block_cache.clear()
    calls = _count_renders(monkeypatch)
    mdview.render_blocks(text, tmp_path, "x.md")
    assert calls["n"] == n                       # 冷启动：n 块全渲染一遍

    lines = text.split("\n")
    lines.insert(int(len(lines) * 0.6), "改动的这一行")
    calls["n"] = 0
    mdview.render_blocks("\n".join(lines), tmp_path, "x.md")
    assert calls["n"] == 1, f"改一处却重渲染了 {calls['n']} 块"


def test_block_cache_capacity_exceeds_realistic_documents():
    """容量必须远大于任何一份真实文档的块数，否则会连锁淘汰成 100% 未命中。

    用户最大的一份 md（5794 行）有 2161 个块、2079 个唯一 key。这里用「容量必须至少是它的
    10 倍」来钉住下限——当年就是 2000 < 2161 才踩的坑，留出余量才不会被下一次文档长大顶破。
    """
    realistic_blocks = 2161
    assert mdview._BLOCK_CACHE_MAX >= realistic_blocks * 10
    assert mdview._BLOCK_CACHE_CHARS >= 16 * 1024 * 1024


def test_block_cache_does_not_grow_without_bound(tmp_path, monkeypatch):
    """超限时真的淘汰，且字符账本不会算漂。"""
    monkeypatch.setattr(mdview, "_BLOCK_CACHE_MAX", 64)
    monkeypatch.setattr(mdview, "_BLOCK_CACHE_CHARS", 10 ** 9)
    mdview._block_cache.clear()
    for i in range(30):                          # 30 份文档 × 20 块 = 600 个块
        mdview.render_blocks(_doc_of_blocks(20) + f"\n\n独有 {i}\n", tmp_path, f"f{i}.md")
    assert len(mdview._block_cache) <= 64
    assert mdview._block_cache_chars == sum(len(v) for v in mdview._block_cache.values())


def test_block_cache_char_budget_evicts(tmp_path, monkeypatch):
    """字符预算生效：装不下大块时也会淘汰，而不是无限涨。"""
    monkeypatch.setattr(mdview, "_BLOCK_CACHE_CHARS", 4000)
    mdview._block_cache.clear()
    for i in range(30):
        mdview.render_blocks(f"# 标题 {i}\n\n" + ("x" * 300) + f"\n", tmp_path, f"g{i}.md")
    assert mdview._block_cache_chars <= 4000 * 1.5
    assert mdview._block_cache_chars == sum(len(v) for v in mdview._block_cache.values())


# ---------- MathJax 开机自动排版：编辑器必须关掉 ----------
# 这条不是「配置洁癖」，是实测踩出来的：MathJax 开机自动排版会把整个 document.body 一次排完，
# 而编辑器自己还有一套分批排版（_chunkDeco）。两边排的是同一批公式，于是每个公式被排两遍——
# DOM 里出现嵌套 mjx-container，MathJax 内部还会因为节点被对方中途摘走而抛 replaceChild 报错。
# 实测（5794 行 / 1982 个公式）：开着 = 3962 个容器 / 1963 个嵌套 / 偶发报错；
# 关掉 = 1985 个容器 / 0 个嵌套。谁要是「顺手」把编辑器这行改回默认值，这里会拦住。


def test_editor_page_disables_mathjax_autotypeset():
    """编辑器页面必须关掉 MathJax 开机自动排版，否则公式会被排两遍。"""
    block = mdview.mathjax_block(typeset=False)
    assert re.search(r"startup\s*:\s*\{\s*typeset\s*:\s*false\s*\}", block), block
    assert "window.MathJax = {" in block


def test_view_page_keeps_mathjax_autotypeset():
    """/view、/print 没有自己的排版代码，必须保留开机自动排版，否则公式是生 TeX。"""
    for block in (mdview.mathjax_block(), mdview.mathjax_block(svg=True)):
        assert "typeset: false" not in block
        assert re.search(r"window\.MathJax\s*=\s*\{", block)


def test_only_editor_route_disables_autotypeset():
    """盯住「只有编辑器这一条路关」——另两条路改关了就没人排版了。"""
    src = Path(mdview.__file__).read_text(encoding="utf-8")
    assert "mathjax_block(typeset=False)" in src
    assert src.count("mathjax_block(typeset=False)") == 1
    # /print 用 svg、/view 用 chtml，都不带参数
    assert "mathjax_block(svg=True)" in src
    assert src.count("mathjax_block()") >= 1


def test_disabled_autotypeset_still_declares_mathjax_config():
    """关掉自动排版不等于不要配置：内联/显示公式的分隔符定义还在，_chunkDeco 靠它认公式。"""
    block = mdview.mathjax_block(typeset=False)
    assert "inlineMath" in block and "displayMath" in block
    # 资源地址可能是本地缓存（/asset/mathjax）也可能是 CDN，这里只要求「确实挂上了脚本」
    assert re.search(r'<script defer src="[^"]+"></script>', block), block


# ---------------------------------------------------------------------------
# 导出 PDF 的页脚页码：纯函数部分
# ---------------------------------------------------------------------------

def test_footer_template_follows_font_size():
    """页脚字号跟着「PDF 字号」下拉走，用的是 Chrome 的两个内建占位符。"""
    for pt in (6, 8, 10.5, 14):
        html = mdview._footer_template(pt)
        assert "pageNumber" in html and "totalPages" in html
        assert "%gpt" % pt in html
        assert "text-align:center" in html
    # 越界值先被 clamp_pt 处理，不能把非法字号写进样式：
    # 超出上限夹回 14pt，低于下限夹回 6pt，非正数/非数字退回默认 8pt
    assert "14pt" in mdview._footer_template(999)
    assert "6pt" in mdview._footer_template(1)
    assert "8pt" in mdview._footer_template(0)


def test_footer_template_is_comment_free():
    """页脚 HTML 会被 Chrome 塞进打印页，里面出现 */ 会把后面的规则吃掉。"""
    for pt in (6, 8, 14):
        html = mdview._footer_template(pt)
        assert "/*" not in html and "*/" not in html


def test_cdp_print_params_pin_a4_and_keep_footer():
    p = mdview._cdp_print_params(8)
    # 少了 preferCSSPageSize，CDP 默认的纸张（Letter）会盖掉 @page{size:210mm 297mm}
    assert p["preferCSSPageSize"] is True
    assert p["displayHeaderFooter"] is True
    # headerTemplate 为空会把 Chrome 的默认页眉放回来
    assert p["headerTemplate"].strip()
    assert p["footerTemplate"] == mdview._footer_template(8)


def test_print_url_carries_fs_and_token(server, doc):
    url = mdview._print_url(server, doc["abs"], 9)
    assert url.startswith(server.base_url + "/print?")
    assert "fs=9" in url
    assert urllib.parse.quote(server.token) in url
    assert urllib.parse.quote("note.md") in url


# ---------------------------------------------------------------------------
# 极简 WebSocket 客户端：拿进程内的回环服务端驱动
# ---------------------------------------------------------------------------

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _read_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("连接提前关闭")
        buf += chunk
    return buf


def _read_frame(sock):
    """服务端视角读一帧，返回 (opcode, payload, 客户端是否加了掩码)。"""
    b1, b2 = _read_exact(sock, 2)
    op, masked, n = b1 & 0x0F, bool(b2 & 0x80), b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", _read_exact(sock, 2))[0]
    elif n == 127:
        n = struct.unpack(">Q", _read_exact(sock, 8))[0]
    mask = _read_exact(sock, 4) if masked else b""
    data = _read_exact(sock, n)
    if masked:
        data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    return op, data, masked


def _send_frame(sock, payload, opcode=1, split=False):
    def once(body, op, last):
        head = bytearray([(0x80 if last else 0) | op])
        n = len(body)
        if n < 126:
            head.append(n)
        elif n < 65536:
            head.append(126)
            head += struct.pack(">H", n)
        else:
            head.append(127)
            head += struct.pack(">Q", n)
        sock.sendall(bytes(head) + body)

    if split and len(payload) > 1:
        cut = len(payload) // 2
        once(payload[:cut], opcode, False)
        once(payload[cut:], 0, True)
    else:
        once(payload, opcode, True)


class FakeCdp:
    """进程内的 WebSocket 服务端，只为驱动 mdview._WS，不碰浏览器。

    它做真服务端才会做的事：**不**给帧加掩码、在回复前面插 event、把回复分片、先发 ping。
    这些正是「拿字节串硬断言」测不出来的部分。
    """

    def __init__(self, script=None, fragment=False, ping_first=False, n_events=1,
                 bad_accept=False):
        self.script = dict(script or {})
        self.fragment = fragment
        self.ping_first = ping_first
        self.n_events = n_events
        self.bad_accept = bad_accept
        self.seen = []
        self.masked = []
        self.pongs = 0
        self.error = None
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return "ws://127.0.0.1:%d/devtools/page/abc" % self.port

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
            head = b""
            while b"\r\n\r\n" not in head:
                head += conn.recv(1)
            key = ""
            for line in head.decode("latin-1").split("\r\n"):
                name, _, value = line.partition(":")
                if name.strip().lower() == "sec-websocket-key":
                    key = value.strip()
            accept = base64.b64encode(
                hashlib.sha1((key + _GUID).encode()).digest()).decode()
            if self.bad_accept:
                accept = "not-the-right-digest"
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          "Connection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n"
                          % accept).encode())
            while True:
                op, data, masked = _read_frame(conn)
                self.masked.append(masked)
                if op == 0xA:
                    self.pongs += 1
                    continue
                if op == 0x8:
                    return
                if op != 0x1:
                    continue
                msg = json.loads(data)
                self.seen.append(msg["method"])
                for i in range(self.n_events):
                    _send_frame(conn, json.dumps(
                        {"method": "Runtime.consoleAPICalled", "params": {"n": i}}).encode())
                if self.ping_first:
                    _send_frame(conn, b"", opcode=0x9)
                val = self.script.get(msg["method"], {"ok": True})
                reply = ({"id": msg["id"], "error": {"code": -32601, "message": "没有这个方法"}}
                         if val.get("__error__") else {"id": msg["id"], "result": val})
                body = json.dumps(reply).encode()
                _send_frame(conn, body, split=self.fragment)
        except Exception as exc:      # 线程里的异常没法直接抛给测试，记下来
            self.error = exc

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def test_ws_call_skips_events_and_matches_reply_by_id():
    """CDP 会往里插 event；接收循环必须只认自己那条 id 的回复。"""
    fake = FakeCdp(script={"Page.enable": {"a": 1}, "Page.printToPDF": {"data": "x"}},
                   n_events=2)
    try:
        ws = mdview._WS(fake.url)
        assert ws.call("Page.enable") == {"a": 1}
        assert ws.call("Page.printToPDF") == {"data": "x"}
        ws.close()
    finally:
        fake.close()
    assert fake.seen == ["Page.enable", "Page.printToPDF"]
    assert fake.masked and all(fake.masked), "客户端发出的每一帧都必须加掩码"


def test_ws_handles_fragmented_reply_and_ping():
    fake = FakeCdp(script={"M": {"n": 7}}, fragment=True, ping_first=True)
    try:
        ws = mdview._WS(fake.url)
        assert ws.call("M") == {"n": 7}
        deadline = time.time() + 5
        while fake.pongs == 0 and time.time() < deadline:
            time.sleep(0.05)
        ws.close()
    finally:
        fake.close()
    assert fake.pongs >= 1, "收到 ping 必须回 pong，否则对端会判定连接已死"


def test_ws_rejects_tampered_accept_header():
    fake = FakeCdp(bad_accept=True)
    try:
        with pytest.raises(RuntimeError, match="Sec-WebSocket-Accept"):
            mdview._WS(fake.url)
    finally:
        fake.close()


def test_ws_survives_extended_lengths():
    """>125 字节的请求走 126 长度，>65535 的回复走 127 长度——两头都得对。"""
    fake = FakeCdp(script={"big": {"blob": "y" * 70000}})
    try:
        ws = mdview._WS(fake.url)
        assert ws.call("small", {"pad": "x" * 200}) == {"ok": True}
        assert ws.call("big")["blob"] == "y" * 70000
        ws.close()
    finally:
        fake.close()


def test_ws_reports_cdp_error_replies():
    fake = FakeCdp(script={"boom": {"__error__": True}})
    try:
        ws = mdview._WS(fake.url)
        with pytest.raises(RuntimeError):
            ws.call("boom")
        ws.close()
    finally:
        fake.close()


# ---------------------------------------------------------------------------
# 报错路径：中文异常也必须发出响应
# ---------------------------------------------------------------------------

def test_chinese_error_detail_still_reaches_the_client(server, monkeypatch):
    """异常信息是中文时也必须发出响应，而不是把处理器打崩。

    原先这里把 str(exc) 当 reason phrase 交给 send_error，而原因短语是按 latin-1 编码的，
    中文会抛 UnicodeEncodeError——处理器当场炸掉、一个字节都没发回浏览器，只能干等到超时。
    """
    def boom(*_a, **_k):
        raise RuntimeError("中文错误：这块渲染不了")

    monkeypatch.setattr(mdview, "render_blocks", boom)
    req = urllib.request.Request(
        f"{server.base_url}/render",
        data=json.dumps({"path": "note.md", "text": "# x\n"}).encode(),
        headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(req, timeout=20)
    assert ei.value.code == 500
    assert "中文错误" in json.loads(ei.value.read().decode("utf-8"))["error"]


# ---------------------------------------------------------------------------
# 端到端：页脚页码按实际走通的路径门控
# ---------------------------------------------------------------------------

def test_export_page_numbers_match_the_path_actually_taken(server, doc):
    """走 CDP 时每页底下是「当前页/总页数」；退回命令行时**没有**页码。

    按实际路径门控（on_mode 报回 cdp/cli），所以在没有 Chrome、或调试端口被策略禁掉的
    机器上会 skip，而不是假红。
    """
    if mdview._find_browser() is None:
        pytest.skip("本机没有 Chrome/Edge")
    fitz = pytest.importorskip("fitz", reason="需要 PyMuPDF 才能读页脚")

    modes = []
    rel = mdview.export_pdf(server, doc["abs"], pt=9, on_mode=modes.append)
    assert modes in (["cdp"], ["cli"])
    pdf = fitz.open(str(doc["root"] / rel))
    footers = []
    for page in pdf:
        cut = page.rect.height - 45          # 只取贴近下沿的那一条，正文到不了这里
        footers.append([b[4].strip() for b in page.get_text("blocks")
                        if b[4].strip() and b[1] > cut])
    n = pdf.page_count
    if modes == ["cdp"]:
        assert footers[0] == ["1/%d" % n], footers[0]
        assert footers[-1] == ["%d/%d" % (n, n)], footers[-1]
    else:
        assert all(f == [] for f in footers), footers


def test_export_falls_back_to_cli_when_cdp_is_off(server, doc, monkeypatch):
    """MDVIEW_NO_CDP=1 时必须老实退回命令行路径，并如实报告成 cli。"""
    if mdview._find_browser() is None:
        pytest.skip("本机没有 Chrome/Edge")
    monkeypatch.setenv("MDVIEW_NO_CDP", "1")
    modes = []
    mdview.export_pdf(server, doc["abs"], pt=9, on_mode=modes.append)
    assert modes == ["cli"]
