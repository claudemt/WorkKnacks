from __future__ import annotations

import base64
import hashlib
import json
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

from app.library import md as mdview


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(mdview, "_ASSET_READY", {k: True for k, *_ in mdview._ASSETS})
    yield


@pytest.fixture
def doc(tmp_path):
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
    assert "<pre" in frag or "<code" in frag
    assert "<table" in frag or "<td" in frag


def test_fragment_handles_cjk_and_math():
    frag = mdview.markdown_to_fragment("设 $H \\le G$，则 $$|G|=[G:H]|H|$$。")
    assert "$" in frag


def test_task_list_renders_a_box_not_literal_brackets():
    frag = mdview.markdown_to_fragment("- [ ] 待办\n- [x] 已办\n- [X] 大写也算\n")
    assert "[ ]" not in frag and "[x]" not in frag and "[X]" not in frag
    assert frag.count('<span class="task-box"></span>') == 3
    assert 'class="tasks"' in frag
    assert frag.count('class="task done"') == 2
    assert 'class="task"' in frag.replace('class="task done"', "")


def test_task_list_box_is_drawn_by_the_shared_paper_css():
    rules = mdview.PAPER_RULES
    assert "ul.tasks,ol.tasks{list-style:none" in rules
    assert "li.task>.task-box" in rules and '::after{content:""' in rules
    preview = mdview.preview_css()
    assert "#preview li.task>.task-box" in preview and "#preview ul.tasks" in preview
    assert "li.task.done>.task-box,li.task.done>p>.task-box{background:" in rules


def test_strikethrough_is_a_delete_not_two_tildes():
    assert "<del>删掉</del>" in mdview.markdown_to_fragment("保留 ~~删掉~~ 保留")
    assert "~~x~~" in mdview.markdown_to_fragment("`~~x~~`")
    assert "~~y~~" in mdview.markdown_to_fragment("```\n~~y~~\n```")
    assert "~~z~~" in mdview.markdown_to_fragment("    ~~z~~\n")
    frag = mdview.markdown_to_fragment("这里有个 ~~ 没配对\n\n下一段照常排。")
    assert "<del>" not in frag and "下一段照常排" in frag


def test_task_item_in_a_loose_list_keeps_working():
    frag = mdview.markdown_to_fragment("- [ ] 第一项\n\n- [x] 第二项\n")
    assert frag.count('<span class="task-box"></span>') == 2
    assert '<li class="task">\n<p><span class="task-box"></span>第一项</p>' in frag


def _block_gap_em(rules: str, selector: str) -> float:
    rule = re.search(r"(?:^|\n)[ \t]*" + re.escape(selector) + r"\{([^}]*)\}", rules)
    assert rule, selector
    body = rule.group(1)
    ratio = re.search(r"font-size:([\d.]+)em", body)
    ratio = float(ratio.group(1)) if ratio else 1.0
    m = re.search(r"margin:calc\(([\d.]+)em/([\d.]+)\) 0", body)
    if m:
        return float(m.group(1)) / float(m.group(2)) * ratio
    m = re.search(r"(?:^|[;{\s])margin:([\d.]+)em 0(?: !important)?;", body)
    assert m, rule.group(0) + " 没写上下同值的 margin"
    return float(m.group(1)) * ratio


def test_big_blocks_get_the_same_gap_above_and_below():
    rules = mdview.PAPER_RULES
    gaps = {sel: _block_gap_em(rules, sel)
            for sel in ("table", "pre", "figure", 'mjx-container[display="true"]')}
    for sel, em in gaps.items():
        assert em >= 1.1, f"{sel} 的上下留白还是偏窄：{em}em"
    assert max(gaps.values()) - min(gaps.values()) < 0.01, gaps


def test_structural_blocks_share_one_gap():
    rules = mdview.PAPER_RULES
    ref = _block_gap_em(rules, 'mjx-container[display="true"]')
    for sel in ("table", "pre", "figure", "blockquote", "hr"):
        assert abs(_block_gap_em(rules, sel) - ref) < 0.01, sel


_GRID_BORDERED = """正文：

  ----------------------------------------
  部分            说明
  --------------- ------------
  填空            第一项
  ----------------------------------------
"""
_GRID_PLAIN = """常见过程：

  气体           $f$
  ------------ ---------
  单原子         $|q|B$
"""


def test_dashed_tables_become_pipe_tables():
    frag = mdview.markdown_to_fragment(_GRID_BORDERED)
    assert "<table>" in frag and "------------" not in frag
    assert "<th>部分</th>" in frag and "<td>第一项</td>" in frag


def test_dashed_table_without_border_and_math_cells():
    frag = mdview.markdown_to_fragment(_GRID_PLAIN)
    assert "<th>气体</th>" in frag and "<td>单原子</td>" in frag
    assert "$|q|B$" in frag


def test_dashed_table_is_not_taken_from_indented_code():
    frag = mdview.markdown_to_fragment("    代码\n    ---- ---\n    x    y\n")
    assert "<table>" not in frag and "<pre>" in frag


def test_backslash_at_line_end_is_a_hard_break():
    frag = mdview.markdown_to_fragment("第一行\\\n第二行\n")
    assert "<br>" in frag
    frag = mdview.markdown_to_fragment("$$\na\\\\\nb\n$$\n")
    assert "<br>" not in frag


def test_dashes_get_typeset_like_pandoc():
    frag = mdview.markdown_to_fragment(
        "第 31---40 届；斯忒藩---玻尔兹曼定律；Stern--Gerlach 实验；`a---b`")
    assert "31\u201340" in frag, "数字区间该用短横"
    assert "斯忒藩\u2014玻尔兹曼" in frag, "专名之间该用长横"
    assert "Stern\u2013Gerlach" in frag
    assert "a---b" in frag, "行内代码里的横线是内容"
    frag = mdview.markdown_to_fragment("```\nprog --help\n```\n\n    prog --dry-run\n")
    assert frag.count("--help") == 1 and "--dry-run" in frag


def test_compat_layer_never_rewrites_the_source_file(tmp_path):
    raw = (
        "# 标题\n\n"
        "  部分      说明\n"
        "  --------  ----------\n"
        "  甲        第一项\n"
        "  乙        第二项\n\n"
        "第 31---40 届复习目标\\\n"
        "接着写下一行。\n"
    )
    src = tmp_path / "pandoc.md"
    src.write_text(raw, encoding="utf-8")
    before = src.read_bytes()

    frag = mdview.markdown_to_fragment(raw)
    assert "<table>" in frag, "虚线表要当表格排"
    assert "31\u201340" in frag and "<br>" in frag

    blocks = mdview.render_blocks(raw, tmp_path, "pandoc.md")
    assert any("<table" in h for _k, h in blocks), "预览分块也要认得出这张表"

    assert src.read_bytes() == before, "渲染不许回写源文件"


def test_compat_rules_survive_being_run_twice():
    src = _GRID_BORDERED + "\n第 31---40 届，斯忒藩---玻尔兹曼\\\n完。\n"
    once = mdview._compat_inline(mdview._compat_block(src))
    twice = mdview._compat_inline(mdview._compat_block(once))
    assert twice == once
    assert twice.count("\u2014") == once.count("\u2014")
    assert twice.count("\u2013") == once.count("\u2013")


def test_escaped_math_delimiters_are_recognized():
    frag = mdview.markdown_to_fragment(
        "文字\n\n"
        r"\\[ \boxed{ \gamma=\frac{\omega}{\omega\_{\mathrm t}} } \\]" "\n\n"
        r"其中 \\(F_0\\) 为峰值。" "\n")
    assert "\\\\[" not in frag and "\\\\(" not in frag
    assert r"\omega_{\mathrm t}" in frag, "公式里的 \\_ 是下标，要还原成 _"
    assert r"\(F_0\)" in frag, "行内公式要认出来，交给 MathJax"


def test_escaped_math_keeps_tex_spacing():
    frag = mdview.markdown_to_fragment(r"\\[ a \\\\[6pt] b \\]" "\n")
    assert "\\\\[6pt]" in frag


def test_escaped_bold_is_read_as_bold():
    frag = mdview.markdown_to_fragment(r"- \*\*时间尺度：\*\*光场变化" "\n")
    assert "<strong>时间尺度：</strong>" in frag
    frag = mdview.markdown_to_fragment(r"`\*\*x\*\*`")
    assert r"<code>\*\*x\*\*</code>" in frag


def test_heading_bold_is_dropped():
    frag = mdview.markdown_to_fragment("## **标题**\n\n正文里的 **重点** 要保留\n")
    assert "<h2>标题</h2>" in frag
    assert "<strong>重点</strong>" in frag, "正文的加粗不能一起删掉"


def test_cjk_soft_break_leaves_no_space():
    assert "第一行。第二行。" in mdview.markdown_to_fragment("第一行。\n第二行。\n")
    assert "<p>第一行。<strong>加粗开头</strong>" in mdview.markdown_to_fragment(
        "第一行。\n**加粗开头**的下一行。\n"), "软换行落在行内标签前面也不该留空格"
    assert "one\ntwo" in mdview.markdown_to_fragment("one\ntwo\n")
    assert "中文\n下一行" in mdview.markdown_to_fragment("```\n中文\n下一行\n```\n")


def test_headings_use_bold_body_font_without_heiti():
    rule = re.search(r"h1,h2,h3,h4,h5,h6\{([^}]*)\}", mdview.PAPER_RULES).group(1)
    assert "font-weight:700" in rule
    assert "font-family" not in rule, "标题应继承正文的 PAPER_FONT（中文宋体、英文 Latin Modern）"
    assert "SimHei" not in mdview.PAPER_RULES and "黑体" not in mdview.PAPER_RULES


def test_heading_font_matches_body_in_both_scripts():
    assert '"Latin Modern Roman 10"' in mdview.PAPER_FONT
    assert '"SimSun"' in mdview.PAPER_FONT and '"宋体"' in mdview.PAPER_FONT
    assert "SimHei" not in mdview.PAPER_FONT


def test_table_header_uses_bold_body_font_without_heiti():
    rule = re.search(r"th\{([^}]*)\}", mdview.PAPER_RULES).group(1)
    assert "font-weight:700" in rule
    assert "font-family" not in rule
    stat = re.search(r"p\.stat\{([^}]*)\}", mdview.PAPER_RULES).group(1)
    assert "font-weight:700" in stat and "font-family" not in stat


def test_lone_number_heading_becomes_a_stat_value():
    assert '<p class="stat">0.00729735</p>' in mdview.markdown_to_fragment("# **0.00729735**")
    assert '<p class="stat">7.2382e-4</p>' in mdview.markdown_to_fragment("## **7.2382e-4**")
    assert "<h1>1. 从 QED 拉格朗日量出发</h1>" in mdview.markdown_to_fragment(
        "# **1. 从 QED 拉格朗日量出发**")
    assert "<h2>2. 方法</h2>" in mdview.markdown_to_fragment("## 2. 方法")


def test_citation_favicon_links_are_dropped():
    src = ("正文一句。\n\n"
           "[image](https://www.google.com/s2/favicons?domain=https://example.org\\&sz=32)\n\n"
           "example.org+1\n")
    frag = mdview.markdown_to_fragment(src)
    assert "favicons" not in frag and ">image<" not in frag
    assert "example.org+1" in frag, "域名文字是正文，不能一起删"
    frag = mdview.markdown_to_fragment("[官网](https://example.org/a) ![图](pic.png)")
    assert 'href="https://example.org/a"' in frag and 'src="pic.png"' in frag


def test_broken_images_are_hidden_in_print_and_view():
    for tpl in (mdview.PRINT_TEMPLATE, mdview.VIEW_TEMPLATE):
        assert "addEventListener('error'" in tpl
        assert "display='none'" in tpl


def test_cross_document_anchor_and_back_scroll():
    tpl = mdview.VIEW_TEMPLATE
    assert "location.hash" in tpl and "scrollIntoView" in tpl
    assert "back_forward" in tpl and "sessionStorage" in tpl
    assert tpl.index("  landing();") > tpl.index("typesetPromise([c])")
    assert "setItem(SKEY" in tpl, "离开时要记下滚动位置"


def test_md_links_stay_inside_this_server(server):
    _, data = post(f"{server.base_url}/render",
                   {"path": "note.md",
                    "text": "# A\n\n[去 B](b.md) [带锚点](b.md#sec) [图](pic.png) [外站](https://example.org)\n"})
    html = data["html"]
    assert 'href="/view?path=b.md"' in html
    assert 'href="/view?path=b.md#sec"' in html, "锚点要跟着一起带过去"
    assert 'href="/file?path=pic.png"' in html
    assert 'href="https://example.org"' in html, "外链原样保留"


def test_links_open_in_a_new_tab_except_anchors():
    root = Path(".").resolve()
    frag = mdview._relativize(
        '<a href="b.md">跨文档</a> <a href="#sec">锚点</a> '
        '<a href="https://example.org">外链</a> <a href="mailto:a@b.c">邮箱</a> '
        '<a href="c.md" target="_self">自带 target</a> <a href="d.md" rel="nofollow">自带 rel</a>',
        root, "a.md")
    links = dict(re.findall(r'<a href="([^"]*)"([^>]*)>', frag))
    assert 'target="_blank"' in links["/view?path=b.md"] and 'noopener' in links["/view?path=b.md"]
    assert 'target="_blank"' in links["https://example.org"] and 'noopener' in links["https://example.org"]
    assert "target=" not in links["#sec"], "页内锚点不能开新标签"
    assert "target=" not in links["mailto:a@b.c"], "邮件链接交给系统处理"
    assert 'target="_self"' in links["/view?path=c.md"], "作者写了 _self 就按作者的来"
    assert "noopener" not in links["/view?path=c.md"], "同标签不需要 noopener"
    assert 'target="_blank"' in links["/view?path=d.md"] and "nofollow noopener" in links["/view?path=d.md"]


def test_editor_flushes_before_opening_a_link():
    js = mdview.EXTRA_JS
    handler = re.search(r"previewPane\.addEventListener\('click',function\(e\)\{(.*?)\n\}\);", js, re.S)
    assert handler, "预览里缺少链接点击处理"
    body = handler.group(1)
    assert "flushSave()" in body and "window.open" in body
    assert "await flushSave()" in body
    assert body.rindex("go();") > body.index("await flushSave()"), "要先写盘再开标签"
    assert body.count("window.open") == 1, "打开动作集中在一处，避免两套逻辑"
    assert "href.charAt(0)==='#'" in body.replace(" ", ""), "页内锚点不能拦"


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
    frag = mdview.markdown_to_fragment("> # 引用里的标题")
    assert "<blockquote>" in frag and "<h1>引用里的标题</h1>" in frag
    frag2 = mdview.markdown_to_fragment("- # 列表里的标题")
    assert "<ul>" in frag2 and "<li>" in frag2 and "<h1>列表里的标题</h1>" in frag2


def test_bom_at_file_start_no_longer_breaks_headings():
    frag = mdview.markdown_to_fragment("\ufeff# 上大分")
    assert "<h1>上大分</h1>" in frag
    frag2 = mdview.markdown_to_fragment("\ufeff# 上大分\n\n正文")
    assert "<h1>上大分</h1>" in frag2


def test_render_payload_strips_leading_bom(server):
    status, data = post(server.base_url + "/render", {"text": "\ufeff# 上大分", "path": "note.md", "have": []})
    assert status == 200
    html = data.get("blocks", {}).get(data["keys"][0], "")
    assert '<h1 id="上大分">上大分</h1>' in html


def test_edit_page_strips_bom_from_src(doc, server):
    bom = doc["root"] / "bom.md"
    bom.write_bytes(b"\xef\xbb\xbf" + "# 上大分\n".encode("utf-8"))
    status, body = get(f"{server.base_url}/edit?path=bom.md&token={server.token}")
    assert status == 200
    m = re.search(r'const SRC=("(?:[^"\\]|\\.)*")', body)
    assert m, "找不到 SRC 变量"
    import json as _json
    assert _json.loads(m.group(1)) == "# 上大分\n"


def test_resolve_does_not_double_unquote_percent_in_filename(doc, server):
    weird = doc["root"] / "PINEM_%E6%9C%9F%E6%9C%AB.md"
    weird.write_text("# 标题内容\n", encoding="utf-8")
    rel = weird.relative_to(doc["root"]).as_posix()
    qs = urllib.parse.urlencode({"path": rel, "token": server.token})
    status, body = get(f"{server.base_url}/edit?{qs}")
    assert status == 200
    m = re.search(r'const SRC=("(?:[^"\\]|\\.)*")', body)
    assert m, "找不到 SRC 变量"
    import json as _json
    assert _json.loads(m.group(1)) == "# 标题内容\n"


def test_resolve_chinese_filename_still_works(doc, server):
    cn = doc["root"] / "期末复习.md"
    cn.write_text("# 中文标题\n", encoding="utf-8")
    qs = urllib.parse.urlencode({"path": "期末复习.md", "token": server.token})
    status, body = get(f"{server.base_url}/edit?{qs}")
    assert status == 200
    m = re.search(r'const SRC=("(?:[^"\\]|\\.)*")', body)
    assert m, "找不到 SRC 变量"
    import json as _json
    assert _json.loads(m.group(1)) == "# 中文标题\n"


def test_clamp_pt():
    assert mdview.clamp_pt(10.5) == 10.5
    assert mdview.clamp_pt(8) == mdview.PRINT_PT_MIN
    assert mdview.clamp_pt("9") == 9.0
    assert mdview.clamp_pt(12.5) == 12.5
    assert mdview.clamp_pt(5) == mdview.PRINT_PT_MIN
    assert mdview.clamp_pt(99) == mdview.PRINT_PT_MAX
    assert mdview.clamp_pt("abc") == mdview.PRINT_PT_DEFAULT
    assert mdview.clamp_pt(None) == mdview.PRINT_PT_DEFAULT
    assert mdview.clamp_pt("") == mdview.PRINT_PT_DEFAULT
    assert mdview.clamp_pt(float("nan")) == mdview.PRINT_PT_DEFAULT


def test_print_default_size_is_chinese_wuhao():
    assert mdview.PRINT_PT_DEFAULT == 10.5, "默认正文该是五号(10.5pt)"


def test_print_pt_presets_are_familiar_zh_sizes():
    word_sizes = {7.5: "小六", 9.0: "小五", 10.5: "五号", 12.0: "小四",
                  14.0: "四号", 15.0: "小三", 16.0: "三号", 18.0: "小二",
                  22.0: "二号"}
    presets = list(mdview._PRINT_PT_PRESETS)
    sizes = [pt for pt, _name in presets]
    assert sizes == sorted(sizes) and len(set(sizes)) == len(sizes)
    assert len(presets) >= 5, "挡位太少，用户没得选"
    for pt, name in presets:
        assert word_sizes.get(pt) == name, f"{pt}pt 对应的是「{word_sizes.get(pt)}」而不是「{name}」"
    assert mdview.PRINT_PT_DEFAULT in sizes, "默认字号必须在挡位里，否则下拉框会显示成自定义值"
    assert max(sizes) >= 16, "最大挡位得够大"
    assert min(sizes) == 10.5, f"正文最小挡不该低于五号，实际: {min(sizes)}pt"
    assert 9.0 not in sizes, "小五(9pt) 对正文太小，已经从下拉里去掉"


def test_caption_size_is_one_notch_below_body():
    assert mdview.caption_pt(10.5) == 9.0
    assert mdview.caption_pt(12.0) == 10.5
    assert mdview.caption_pt(14.0) == 12.0
    assert mdview.caption_pt(18.0) == 16.0
    assert mdview.caption_pt(11.0) == 10.5
    assert mdview.caption_pt(13.0) == 12.0
    assert mdview.caption_pt(9.0) == 9.0
    for pt in (9, 10.5, 11, 12, 14, 15, 16, 18, 24):
        assert mdview.caption_pt(pt) <= mdview.clamp_pt(pt)


def test_editor_font_select_uses_named_sizes(doc, server):
    url = (f"{server.base_url}/edit?path=note.md"
           f"&token={urllib.parse.quote(server.token)}")
    _status, body = get(url)
    assert "__FSOPTS__" not in body and "__FSLABEL__" not in body, "占位符没替换"
    assert '<option value="10.5">五号 10.5pt</option>' in body
    assert '<option value="12">小四 12pt</option>' in body
    assert 'value="9"' not in body, "小五太小，正文不该给这个选项"
    assert 'value="6"' not in body and 'value="7"' not in body, "6/7pt 这种挡位太小，已经去掉"


def test_print_has_first_line_indent_and_loose_spacing(doc, server):
    html = mdview._print_html(doc["abs"], server, 10.5)
    assert "text-indent:2em" in html, "正文段落要首行缩进两字"
    m = re.search(r"body\{font-size:[\d.]+pt;line-height:([\d.]+);", html)
    assert m, "找不到正文字号/行距规则"
    assert float(m.group(1)) >= 1.7, "行距太紧，中文正文至少要 1.7 倍"
    assert "p{margin:.35em 0;text-indent:2em" in html
    assert "li{margin:.18em 0;line-height:1.75" in html
    assert "li p,blockquote p,td p,th p,dd p,dt p,figcaption p{margin:.2em 0;text-indent:0" in html


_PNG_1PX = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
            "z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")


def test_print_marks_image_only_paragraphs(doc, server):
    (doc["root"] / "fig.png").write_bytes(base64.b64decode(_PNG_1PX))
    (doc["root"] / "pic.md").write_text(
        "# 插图\n\n![示意](fig.png)\n\n图1　这是一个图注\n\n"
        "图1显示的是另一种情形，这句是正文，不该当图注。\n",
        encoding="utf-8")
    html = mdview._print_html(doc["root"] / "pic.md", server, 10.5)
    assert "p.fig{text-indent:0;text-align:center;" in html
    assert 'class="fig"' in html, "只有一张图的段落要标成插图（不缩进、居中）"
    assert html.count('class="figcap"') == 1, "只该有一个图注，正文里以「图1」开头的句子不能误判"
    assert "font-size:9pt;line-height:1.6" in html
    for placeholder in ("__FSCAP__", "__FS__"):
        assert placeholder not in html


def test_print_headings_centered_and_evenly_spaced(doc, server):
    html = mdview._print_html(doc["abs"], server, 10.5)
    h1 = re.search(r"h1\{[^}]*\}", html).group(0)
    assert "text-align:center" in h1, "书名/一级标题要居中"
    base = re.search(r"h1,h2,h3,h4,h5,h6\{([^}]*)\}", html).group(1)
    assert "margin-top" not in base and "margin-bottom" not in base, base

    gaps = {}
    for sel in ("h1", "h2", "h3", "h4,h5,h6"):
        assert not re.search(r"(?:^|[;{\s])margin:0 0 ", re.search(
            re.escape(sel) + r"\{([^}]*)\}", html).group(1))
        gaps[sel] = _block_gap_em(html, sel)
    assert max(gaps.values()) - min(gaps.values()) < 0.01, gaps
    assert 1.0 <= gaps["h2"] <= 1.4, f"标题留白偏离正文太多: {gaps}"

    assert abs(gaps["h2"] - _block_gap_em(html, "table")) < 0.01


def test_print_does_not_force_page_breaks(doc, server):
    html = mdview._print_html(doc["abs"], server, 10.5)
    assert "break-before:page" not in html
    assert "page-break-before" not in html


def test_preview_css_is_the_print_sheet_scoped_to_the_pane():
    stripped = mdview.preview_css().replace("#preview ", "").strip()
    cap = f"{mdview.caption_pt(mdview.PRINT_PT_DEFAULT):g}pt"
    assert stripped.endswith(
        mdview.PAPER_RULES.replace("__FSCAP__", f"var(--wk-fscap,{cap})").strip())
    for line in mdview.preview_css().splitlines():
        s = line.strip()
        if not s or s.startswith(("/*", "*")) or "{" not in s:
            continue
        for part in s.split("{", 1)[0].split(","):
            assert part.strip().startswith("#preview"), part


def test_preview_uses_the_same_font_as_the_pdf(doc, server):
    css = mdview.preview_css()
    assert "#preview{font-family:" + mdview.PAPER_FONT in css
    assert '"SimSun"' in mdview.PAPER_FONT and '"宋体"' in mdview.PAPER_FONT
    assert '"Latin Modern Roman 10"' in mdview.PAPER_FONT
    html = mdview._print_html(doc["abs"], server, 10.5)
    assert "font-family:" + mdview.PAPER_FONT + ";" in html
    _, edit = get(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")
    assert "#preview{font-family:" + mdview.PAPER_FONT in edit


def test_view_uses_the_same_font_and_rules_as_the_print_sheet(server):
    css = mdview.view_css()
    assert css.startswith("#content{font-family:" + mdview.PAPER_FONT + ";}")
    stripped = css.replace("#content ", "").strip()
    cap = f"{mdview.caption_pt(mdview.PRINT_PT_DEFAULT):g}pt"
    assert stripped.endswith(
        mdview.PAPER_RULES.replace("__FSCAP__", f"var(--wk-fscap,{cap})").strip())
    for line in css.splitlines():
        s = line.strip()
        if not s or s.startswith(("/*", "*")) or "{" not in s:
            continue
        for part in s.split("{", 1)[0].split(","):
            assert part.strip().startswith("#content"), part
    status, html = get(f"{server.base_url}/view?path=note.md")
    assert status == 200
    assert "#content{font-family:" + mdview.PAPER_FONT in html


def test_paper_rules_are_the_single_source(doc, server):
    html = mdview._print_html(doc["abs"], server, 10.5)
    assert mdview.PAPER_RULES.replace("__FSCAP__", "9pt").strip() in html, \
        "打印页应原样展开 PAPER_RULES，而不是另抄一份"
    css = mdview.preview_css()
    cap = f"{mdview.caption_pt(mdview.PRINT_PT_DEFAULT):g}pt"
    for fragment in ("text-indent:2em", "p.fig{", f"font-size:var(--wk-fscap,{cap})"):
        assert fragment in css
    assert "@page" not in css, "分页尺寸只属于打印页"


def test_editor_preview_is_an_a4_sheet(server):
    _, html = get(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")
    assert 'id="previewPane"' in html and '<article id="preview">' in html
    assert "width:210mm" in html and "min-height:297mm" in html
    assert "padding:20mm 18mm" in html
    assert "font-size:var(--wk-fs,10.5pt)" in html and "line-height:1.8" in html
    assert "#preview p{" in html
    assert "__PAPER_CSS__" not in html
    assert "FSLADDER=" in html and "setPaperFs" in html


def test_render_preview_marks_figures_and_balances_tables(server):
    _, d = post(f"{server.base_url}/render", {
        "path": "note.md",
        "fs": 12,
        "text": "![示意](f.png)\n\n图1　这是图注\n\n"
                "| 维度 | 说明 |\n|---|---|\n| 甲 | 一段很长很长的说明文字，长到必须折行才行 |\n",
    })
    html = d["html"]
    assert 'class="fig"' in html and 'class="figcap"' in html, "预览也要认出插图和图注"
    assert '<table class="autofit' in html and "<colgroup>" in html, "预览的表格列宽要跟打印一致"


def test_only_a_blank_line_starts_a_new_paragraph():
    text = "前一句\n$$\n\\alpha=1\n$$\n后一句\n\n真正的另一段\n"
    lines = text.split("\n")
    pairs = mdview.render_blocks_with_lines(text, Path("."), "t.md")
    starts = [ln for _k, _h, ln in pairs]
    flags = [mdview.block_is_continuation(lines, ln) for ln in starts]
    assert len(starts) == 4, starts
    assert flags == [False, True, True, False], flags


def test_continuation_block_is_not_indented_in_the_preview(server):
    text = "前一句\n$$\n\\alpha=1\n$$\n后一句\n\n真正的另一段\n"
    _, d = post(f"{server.base_url}/render", {"path": "t.md", "fs": 10.5, "text": text, "have": []})
    blocks = list(d["blocks"].values())
    assert len(blocks) == 4, blocks
    assert '<p class="cont-before">前一句</p>' in blocks[0]
    assert 'class="cont cont-before"' in blocks[1]
    assert '<p class="cont">后一句</p>' in blocks[2]
    assert '<p>真正的另一段</p>' in blocks[3]


def test_continuation_rules_live_in_the_shared_sheet():
    assert "p.cont{text-indent:0;margin-top:0;}" in mdview.PAPER_RULES
    assert "p.cont-before{margin-bottom:0;}" in mdview.PAPER_RULES
    assert "#preview p.cont{text-indent:0" in mdview.preview_css()


def test_print_keeps_formula_and_following_text_in_one_paragraph(doc, server):
    text = "# 标题\n前一句\n$$\n\\alpha=1\n$$\n后一句\n"
    (doc["root"] / "math.md").write_text(text, encoding="utf-8")
    html = mdview._print_html(doc["root"] / "math.md", server, 10.5)
    body = html.split('<article class="markdown-body">', 1)[1].split("</article>", 1)[0]
    assert body.count("<p>") == 1, body
    assert "前一句" in body and "后一句" in body and "\\alpha=1" in body


def test_ascii_quotes_become_chinese_pairs():
    frag = mdview.markdown_to_fragment('内地"释法阐明立法原意"的说法')
    assert '内地<span class="cq">“</span>释法阐明立法原意<span class="cq">”</span>' in frag
    text = re.sub(r"<[^>]+>", "", frag)
    assert '"' not in text, "正文里不该再剩直引号"


def test_smart_quotes_skip_code_and_keep_pairing_across_inline_tags():
    assert '<code>x = "a"</code>' in mdview.markdown_to_fragment('`x = "a"`')
    frag = mdview.markdown_to_fragment('这是"带**加粗**的话"的例子')
    assert frag.count("<span class=\"cq\">“</span>") == 1
    assert frag.count("<span class=\"cq\">”</span>") == 1
    assert "Hong Kong’s Court" in mdview.markdown_to_fragment("Hong Kong's Court")


def test_cjk_latin_gap_is_inserted_both_ways():
    frag = mdview.markdown_to_fragment("我是David，现在读Basic Law")
    assert "我是\u2009David" in frag, "汉字紧跟英文时要补细空隙"
    assert "读\u2009Basic" in frag
    assert "David\u2009，" not in frag, "标点前不该补空隙"
    assert "\u2009" in frag and " David" not in frag


def test_cjk_latin_gap_skips_numbers_and_existing_spaces():
    assert "1997年" in mdview.markdown_to_fragment("1997年7月1日")
    assert "第三十四条" in mdview.markdown_to_fragment("第三十四条")
    assert "已经有 空格" in mdview.markdown_to_fragment("已经有 空格 的")
    assert "我是David" in mdview.markdown_to_fragment("`我是David`")


def test_cjk_latin_gap_crosses_inline_tags():
    frag = mdview.markdown_to_fragment("中文**David**后面")
    text = re.sub(r"<[^>]+>", "", frag)
    assert "中文\u2009David\u2009后面" in text, "加了粗体的英文词，两侧也得各有一个空隙"


def test_cjk_quotes_use_chinese_glyph(doc, server):
    html = mdview._print_html(doc["abs"], server, 10.5)
    rule = re.search(r"span\.cq\{([^}]*)\}", html)
    assert rule, "中文引号没有单独的字体规则"
    assert "SimSun" in rule.group(1), "引号要用宋体全角字形，不能落到 Latin Modern 的窄引号"


def test_page_number_lifted_off_the_paper_edge():
    for pt in (10.5, 18):
        assert "padding:0 0 0.8em 0" in mdview._footer_template(pt)


def test_print_uses_latex_fonts(doc, server):
    html = mdview._print_html(doc["abs"], server, 10.5)
    body = re.search(r"body\{font-size:10\.5pt;[^}]*font-family:([^;]+);", html, re.S)
    assert body, "打印页没设正文字体"
    assert "Latin Modern Roman 10" in body.group(1), "西文该用 LaTeX 默认的 Latin Modern"
    assert "SimSun" in body.group(1), "汉字该回落到宋体"
    head = re.search(r"h1,h2,h3,h4,h5,h6\{([^}]*)\}", html).group(1)
    assert "font-weight:700" in head, "标题该加粗"
    assert "font-family" not in head, "标题该沿用正文字体，不再单独用黑体"
    assert "SimHei" not in head


def test_table_columns_are_sized_by_content(doc, server):
    (doc["root"] / "t.md").write_text(
        "| 次数 | 时间 | 说明 |\n|---|---|---|\n"
        "| 第一次 | 二〇二二年十二月 | 很长的一段说明文字，需要折成两三行才放得下 |\n",
        encoding="utf-8")
    html = mdview._print_html(doc["root"] / "t.md", server, 10.5)
    assert '<table class="autofit' in html and "<colgroup>" in html
    cols = [float(x) for x in re.findall(r'<col style="width:([\d.]+)%"', html)]
    assert len(cols) == 3
    assert abs(sum(cols) - 100) < 0.5, cols
    assert cols[0] >= 9.0, cols
    assert cols[2] == max(cols), cols


def test_short_columns_are_kept_whole():
    widths = mdview._spread_widths([5, 8, 23, 15, 17], 44)
    assert widths[0] >= 5 and widths[1] >= 8
    assert abs(sum(widths) - 44) < 2, widths
    assert widths[2] > widths[3], widths


def test_tables_with_spans_are_left_alone(doc, server):
    (doc["root"] / "sp.md").write_text(
        '<table><tr><td colspan="2">合并</td></tr><tr><td>a</td><td>b</td></tr></table>\n',
        encoding="utf-8")
    html = mdview._print_html(doc["root"] / "sp.md", server, 10.5)
    assert '<table class="autofit"' not in html, "有合并单元格的表不该硬套列宽"


def test_print_page_numbers_match_body_size(doc, server):
    mdview._print_html(doc["abs"], server, 18)
    assert mdview._footer_template(18).count("font-size:18pt") == 1


def test_explicit_hr_is_preserved_in_print_even_next_to_headings(doc, server):
    (doc["root"] / "chap.md").write_text(
        "# 书名\n\n---\n\n## 导论\n\n正文一。\n\n---\n\n## 第一章\n\n正文二。\n\n"
        "正文三。\n\n---\n\n正文四（这里的 --- 是真正的分隔，要保留）。\n",
        encoding="utf-8")
    html = mdview._print_html(doc["root"] / "chap.md", server, 10.5)
    body = html.split("<article", 1)[1]
    assert "<h1" in body and "<h2" in body
    assert "border-bottom" not in re.search(r"h1\{[^}]*\}", html).group(0)
    assert body.count("<hr") == 3, body
    assert not hasattr(mdview, "_strip_heading_rules")


def test_editor_preview_does_not_hide_explicit_hr():
    js = mdview.EDITOR_TEMPLATE + mdview.EXTRA_JS
    assert "tidyRules" not in js
    assert "el.tagName!=='HR'" not in js
    text = "## 导论\n\n---\n\n正文一。\n\n---\n\n正文二。\n"
    frag = mdview.markdown_to_fragment(text)
    assert frag.count("<hr") == 2
    blocks = [h for _k, h in mdview.render_blocks(text, Path("."), "t.md")]
    assert sum("<hr" in h for h in blocks) == 2


def test_print_html_is_a4_with_per_page_margins(doc, server):
    html = mdview._print_html(doc["abs"], server, 8)
    assert "@page{size:210mm 297mm;margin:20mm 18mm;}" in html
    sizes = re.findall(r"@page\{[^}]*size:([^;}]+)", html)
    assert sizes and all(s.strip() == "210mm 297mm" for s in sizes), sizes
    assert "article.markdown-body{max-width:none;width:auto;margin:0;padding:0;" in html


def test_print_css_comments_are_well_formed(doc, server):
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
    html = mdview._print_html(doc["abs"], server, 8)
    rule = re.search(r"pre,code\{font-family:([^}]*)\}", html)
    assert rule, "打印页缺少 pre/code 的字体覆盖规则"
    assert "Cascadia" not in rule.group(1)
    assert "Consolas" in rule.group(1)


def test_print_html_applies_font_size(doc, server):
    html = mdview._print_html(doc["abs"], server, 12.5)
    assert "font-size:12.5pt" in html
    assert "__FS__" not in html


def test_print_html_uses_svg_mathjax(doc, server):
    html = mdview._print_html(doc["abs"], server, 8)
    assert "/asset/mathjax_svg" in html
    assert "/asset/mathjax" not in html.replace("/asset/mathjax_svg", "")
    assert "mtextInheritFont" in html


def test_formulas_never_inherit_bold(doc, server):
    rule = re.search(r"mjx-container\s*\{([^}]*)\}", mdview.BASE_CSS)
    assert rule, "缺少公式容器的字重规则"
    body = rule.group(1).replace(" ", "")
    assert re.search(r"font-weight:(?:400|normal)!important", body), body
    assert "font-synthesis:none" in body, body
    pages = {
        "print": mdview._print_html(doc["abs"], server, 10.5),
        "edit": get(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")[1],
        "view": get(f"{server.base_url}/view?path=note.md")[1],
    }
    for name, page in pages.items():
        assert "mjx-container { font-weight:400 !important;" in page, f"{name} 页没带这条规则"


def test_heading_and_table_header_do_not_add_weight_to_math(doc, server):
    css = mdview.PAPER_RULES
    for sel in ("h1,h2,h3,h4,h5,h6", "th"):
        rule = re.search(r"(?:^|\n)%s\{([^}]*)\}" % re.escape(sel), css)
        assert rule, f"缺少 {sel} 规则"
        assert "mjx" not in rule.group(1), f"{sel} 不该直接给公式加字重"
    frag = mdview.markdown_to_fragment("| \\(x\\) | b |\n|---|---|\n| 1 | 2 |\n\n**\\(x\\)**\n")
    assert frag.count("\\(x\\)") == 2
    assert "<strong>\\(x\\)</strong>" in frag


@pytest.mark.parametrize("placeholder", ["__TITLE__", "__CSS__", "__HIGHLIGHT__",
                                         "__MATHJAX__", "__NEEDSMATH__", "__CONTENT__", "__FS__",
                                         "__FSCAP__", "__REL__",
                                         "__TOK__", "__SRC__", "__ABS_TEXT__", "__ABS_JS__",
                                         "__EXTRA__", "__PAPER__", "__PAPER_CSS__", "__FSLADDER__"])
def test_no_leftover_placeholders(doc, server, placeholder):
    pages = [
        mdview._print_html(doc["abs"], server, 8),
        get(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")[1],
        get(f"{server.base_url}/view?path=note.md")[1],
    ]
    for page in pages:
        assert placeholder not in page, f"{placeholder} 未被替换"


def test_editor_page_has_all_controls(server):
    _, html = get(f"{server.base_url}/edit?path=note.md&token={urllib.parse.quote(server.token)}")
    for marker in ('id="mdhl"', 'id="hlBtn"', 'id="fsSel"', 'id="printBtn"',
                   'class="srcwrap"', 'id="source"'):
        assert marker in html, f"编辑页缺少 {marker}"
    assert "pgbar" in html and "exportstatus" in html
    assert ".mdhl" in html


def test_editor_requires_token(server):
    assert get(f"{server.base_url}/edit?path=note.md", expect=403)[0] == 403


def test_view_does_not_require_token(server):
    status, html = get(f"{server.base_url}/view?path=note.md")
    assert status == 200
    assert 'id="content"' in html and "/render" in html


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
    assert "一级标题" in doc["abs"].read_text(encoding="utf-8")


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
    if not (mdview.assets_dir() / "highlight.min.js").exists():
        pytest.skip("assets/ 里没有 highlight.min.js")
    status, body = get(f"{server.base_url}/asset/hljs")
    assert status == 200 and "hljs" in body


def test_asset_url_falls_back_to_cdn(monkeypatch):
    monkeypatch.setattr(mdview, "_ASSET_READY", {"hljs": False})
    assert mdview._asset_url("hljs").startswith("http")


def _bitmap_type3(pdf) -> int:
    bad = 0
    for xref in range(1, pdf.xref_length()):
        try:
            obj = pdf.xref_object(xref, compressed=False)
        except Exception:
            continue
        if "/Subtype /Type3" not in obj:
            continue
        procs = [int(x) for x in re.findall(r"/g\w+ (\d+) 0 R", obj)]
        for proc in procs[:4]:
            try:
                stream = pdf.xref_stream(proc) or b""
            except Exception:
                continue
            if b"BI" in stream and b"ID" in stream:
                bad += 1
                break
    return bad


@pytest.mark.skipif(mdview._find_browser() is None, reason="本机没有 Chrome/Edge")
def test_export_pdf_end_to_end(server, doc):
    pytest.importorskip("fitz", reason="需要 PyMuPDF 才能量 PDF 几何")
    import pymupdf as fitz

    rel = mdview.export_pdf(server, doc["abs"], pt=9)
    out = doc["root"] / rel
    assert out.exists() and out.stat().st_size > 0

    pdf = fitz.open(str(out))
    mm = lambda v: round(v * 25.4 / 72, 1)
    assert abs(mm(pdf[0].rect.width) - 210) < 1.0
    assert abs(mm(pdf[0].rect.height) - 297) < 1.0

    tops = []
    for page in pdf:
        blocks = [b for b in page.get_text("blocks") if b[4].strip()]
        if blocks:
            tops.append(mm(min(b[1] for b in blocks)))
    assert tops, "PDF 里没有文字"
    assert min(tops) >= 15.0, f"有页面几乎贴到纸边（最小上边距 {min(tops)}mm）"

    assert _bitmap_type3(pdf) == 0, "出现了 Type3 位图字形"
    pdf.close()


@pytest.mark.skipif(mdview._find_browser() is None, reason="本机没有 Chrome/Edge")
@pytest.mark.parametrize("reference_link", [False, True])
def test_editor_shortcuts_follow_caret_and_clicked_preview(server, doc, monkeypatch, reference_link):
    browser_api = pytest.importorskip("playwright.sync_api")
    pymupdf = pytest.importorskip("pymupdf")
    monkeypatch.setattr(mdview, "highlight_block", lambda: "")
    monkeypatch.setattr(mdview, "mathjax_block", lambda **_kwargs: "")
    text = "\n\n".join(f"## Section {i}\n\nBody text {i}" for i in range(60))
    if reference_link:
        text += "\n\n[Original link][destination]\n\n[destination]: https://example.com/reference\n"
    else:
        text += "\n\n[Original link](https://example.com/reference)\n"
    doc["abs"].write_text(text, encoding="utf-8")

    with browser_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=mdview._find_browser(), headless=True)
        page = browser.new_page(viewport={"width": 1200, "height": 650})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server.edit_url(doc["abs"]))
        page.locator("#preview h2").last.wait_for()
        page.locator("#source").focus()
        page.locator("#source").evaluate("(el,start) => el.setSelectionRange(start,start)", text.index("## Section 46"))
        page.keyboard.press("Control+Alt+ArrowRight")
        assert page.locator("#preview .jumpfl").inner_text() == "Section 46"
        assert page.locator("#previewPane").evaluate("el => el.scrollTop") > 0

        page.locator("#preview").get_by_text("Body text 46", exact=True).click()
        page.keyboard.press("Control+Alt+ArrowLeft")
        assert page.locator("#source").evaluate("el => el === document.activeElement && el.scrollTop > 0")
        assert page.locator("#source").evaluate("el => el.selectionStart") == text.index("Body text 46")

        page.keyboard.press("Control+p")
        page.locator("body.show-pdf-pages").wait_for(timeout=45000)
        assert page.locator("#source").is_visible()
        page.locator("#source").focus()
        page.locator("#source").evaluate("(el,start) => el.setSelectionRange(start,start)", text.index("## Section 46"))
        page.keyboard.press("Control+Alt+ArrowRight")
        sheet = page.locator(".pdf-sheet").filter(has=page.locator(".pdf-position.jumpfl"))
        number = int(sheet.get_attribute("data-page"))
        assert number > 0
        page.wait_for_function("document.querySelector('.pdf-position.jumpfl')?.parentNode.querySelector('img').naturalWidth > 0")

        with pymupdf.open(doc["root"] / "note.pdf") as pdf:
            pdf_page = pdf[number]
            heading, = pdf_page.search_for("Section 46")
            paragraph, = pdf_page.search_for("Body text 46")
            marked_y = sheet.locator(".pdf-position").evaluate("el => parseFloat(el.style.top)/100")
            assert abs(marked_y * pdf_page.rect.height - heading.y0) < 16
            x = (paragraph.x0 + paragraph.x1) / (2 * pdf_page.rect.width)
            y = (paragraph.y0 + paragraph.y1) / (2 * pdf_page.rect.height)
            links = [link["uri"] for p in pdf for link in p.get_links() if "uri" in link]
        box = sheet.bounding_box()
        page.mouse.click(box["x"] + x * box["width"], box["y"] + y * box["height"])
        page.keyboard.press("Alt+Shift+ArrowLeft")
        assert page.locator("#source").evaluate("el => el === document.activeElement")
        assert page.locator("#source").evaluate("el => el.selectionStart") == text.index("Body text 46")
        assert not errors
        browser.close()

    assert links == ["https://example.com/reference"]


def test_split_no_empty_blocks():
    for text in ["", "\n", "\n\n\n", "   \n\t\n",
                 "a\n\n\n\n b\n", "\n\n# 标题\n\n\n", "a\n\n   \n\t\nb"]:
        blocks = mdview.split_md_blocks(text)
        assert all(b.strip() for b in blocks), (text, blocks)
    assert mdview.split_md_blocks("") == []


def test_split_fence_with_blank_lines():
    text = "前言\n\n```python\na = 1\n\n\nb = 2\n```\n\n后记\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert "a = 1" in blocks[1] and "b = 2" in blocks[1]
    assert blocks[1].startswith("```") and blocks[1].endswith("```")


def test_split_tilde_fence():
    text = "前言\n\n~~~\nx = 1\n\n\ny = 2\n~~~\n\n后记\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert "x = 1" in blocks[1] and "y = 2" in blocks[1]


def test_split_fence_needs_matching_char_and_length():
    text = "~~~\na\n\nb\n```\n\nc\n~~~\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 1, blocks
    assert "b" in blocks[0] and "c" in blocks[0]


def test_split_display_math_spanning_blank_line():
    for op, cl in [("$$", "$$"), (r"\[", r"\]")]:
        text = "前言\n\n%s\n\frac{a}{b}\n\n\nc = d\n%s\n\n后记\n" % (op, cl)
        blocks = mdview.split_md_blocks(text)
        assert len(blocks) == 3, (op, blocks)
        assert "\frac{a}{b}" in blocks[1] and "c = d" in blocks[1]


def test_split_inline_math_does_not_span():
    text = "含 $a\n\nb$ 的两段\n"
    assert len(mdview.split_md_blocks(text)) == 2


def test_split_display_math_gets_its_own_block():
    text = "# 标题\n正文前一句\n$$\n\\alpha=\\beta^2\n$$\n正文后一句\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert blocks[1].startswith("$$") and blocks[1].endswith("$$")
    assert "正文前一句" in blocks[0] and "正文后一句" in blocks[2]
    assert blocks[0].count("$$") == 0 and blocks[2].count("$$") == 0

    b2 = mdview.split_md_blocks("前言\n\\[\nx = 1\n\\]\n后记\n")
    assert len(b2) == 3 and b2[1].startswith("\\[") and b2[1].endswith("\\]")


def test_split_keeps_inline_and_unbalanced_math_inline():
    assert len(mdview.split_md_blocks("前言 $$x$$ 后记\n")) == 1
    assert len(mdview.split_md_blocks("价格 $$5 元\n")) == 1
    assert len(mdview.split_md_blocks("含 $a\n\nb$ 的两段\n")) == 2


def test_split_latex_environment_gets_its_own_block():
    for env in ("equation", "align", "gather*", "eqnarray"):
        text = "前一句\n\\begin{%s}\na=1\n\\end{%s}\n后一句\n" % (env, env)
        blocks = mdview.split_md_blocks(text)
        assert len(blocks) == 3, (env, blocks)
        assert blocks[1].startswith("\\begin{%s}" % env) and blocks[1].endswith("\\end{%s}" % env)
        assert "前一句" in blocks[0] and "后一句" in blocks[2]


def test_split_latex_environment_survives_blank_lines_inside():
    text = "前一句\n\\begin{equation}\na = b\n\n+ c\n\\end{equation}\n后一句\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert blocks[1].count("\\begin{equation}") == 1 and blocks[1].count("\\end{equation}") == 1
    assert "+ c" in blocks[1]


def test_math_environment_state_ignores_fences_and_other_envs():
    fenced = "```\n\\begin{equation}\na=1\n\\end{equation}\n```\n\n后记\n"
    assert len(mdview.split_md_blocks(fenced)) == 2
    lst = "前\n\\begin{itemize}\n\\item 一\n\\end{itemize}\n后\n"
    assert len(mdview.split_md_blocks(lst)) == 1
    one = "前\n\\begin{equation} a=1 \\end{equation}\n后\n"
    assert len(mdview.split_md_blocks(one)) == 1


def test_editing_prose_never_rebuilds_the_formula_block():
    base = "正文一句话\n$$\n\\alpha=1\n$$\n后一句话\n"
    edited = "正文一句话啊\n$$\n\\alpha=1\n$$\n后一句话\n"
    a, b = mdview.split_md_blocks(base), mdview.split_md_blocks(edited)
    assert len(a) == len(b) == 3, (a, b)
    assert a[1] == b[1], "正文的改动不该牵动公式块"
    assert mdview.block_key("t.md", a[1]) == mdview.block_key("t.md", b[1])
    assert mdview.block_key("t.md", a[0]) != mdview.block_key("t.md", b[0])


def test_split_front_matter():
    text = "---\ntitle: t\nkey: v\n---\n\n# 标题\n\n正文\n"
    blocks = mdview.split_md_blocks(text)
    assert blocks[0].startswith("---") and blocks[0].endswith("---")
    assert "title: t" in blocks[0]


def test_split_raw_html_block_swallows_blank_lines():
    text = ('前言\n\n<div class="center">\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n</div>\n\n后记\n')
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 3, blocks
    assert "<div" in blocks[1] and "</div>" in blocks[1] and "| a | b |" in blocks[1]
    assert mdview.markdown_to_fragment(blocks[1]).count("<table") == 0


def test_readme_html_preserves_attributes_and_nested_blocks():
    text = (
        '<!-- Hidden\n\nREADME content -->\n\n'
        '<div align="center">\n<div>Badge row</div>\n\n'
        '<p align="RIGHT"><img src="https://example.com/badge--sample.svg"\n'
        ' title="cost $5--$8 > $2" alt="Badge"></p>\n</div>\n\n'
        '<input type="text">\n\n正文 -- 说明'
    )
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 4
    assert blocks[1].endswith("</div>")
    assert not mdview._needs_math(text)
    fragment = "".join(html for _key, html in mdview.render_blocks(text, Path(".")))
    assert '<div align="center">\n<div>Badge row</div>' in fragment
    assert '<p align="right"><img src="https://example.com/badge--sample.svg"' in fragment
    assert 'title="cost $5--$8 &gt; $2"' in fragment
    assert "Hidden" not in fragment and "README content" not in fragment
    assert "<input" not in fragment and "正文 – 说明" in fragment
    mixed = mdview.markdown_to_fragment('<a title="MJXMATH0Z">正文</a> $v$')
    assert 'title="MJXMATH0Z"' in mixed and "$v$" in mixed


def test_readme_heading_anchors_follow_current_block_order(server, doc):
    text = '<p align="center"><a href="#-功能">功能</a></p>\n\n## ✨ 功能\n\n## ✨ 功能\n'
    payload = {"path": "note.md", "text": text, "have": []}
    _, first = post(f"{server.base_url}/render", payload)
    first_heading, second_heading = first["keys"][-2:]
    assert 'href="#-功能"' in first["blocks"][first["keys"][0]]
    assert 'id="-功能"' in first["blocks"][first_heading]
    assert 'id="-功能-1"' in first["blocks"][second_heading]

    updated = text.replace("## ✨ 功能\n\n", "", 1)
    _, second = post(f"{server.base_url}/render", {**payload, "text": updated, "have": [second_heading]})
    assert second["keys"][-1] == first_heading
    assert 'id="-功能"' in second["blocks"][first_heading]

    doc["abs"].write_text(text, encoding="utf-8")
    output = mdview._print_html(doc["abs"], server)
    assert 'id="-功能"' in output and 'id="-功能-1"' in output


def test_split_indented_continuation_merges_into_previous():
    text = "- 第一项\n\n    - 缩进续行，仍是上面这个列表的一部分\n\n- 第二项\n"
    blocks = mdview.split_md_blocks(text)
    assert len(blocks) == 2, blocks
    assert "缩进续行" in blocks[0] and "第二项" in blocks[1]


def test_blocks_match_whole_document_text():
    text = ("# 标题\n\n段落一\n\n```py\nx=1\n\ny=2\n```\n\n> 引用\n\n- a\n- b\n\n"
            r"$$\n\int_0^1 x\n$$\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    strip = lambda s: re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", s))
    whole = strip(mdview.markdown_to_fragment(text))
    per_block = strip("".join(h for _, h in mdview.render_blocks(text, Path("."))))
    assert per_block == whole


def test_render_blocks_each_block_is_self_consistent(doc):
    text = doc["abs"].read_text(encoding="utf-8")
    pairs = mdview.render_blocks(text, doc["root"], "note.md")
    blocks = mdview.split_md_blocks(text)
    assert len(pairs) == len(blocks)
    for (key, frag), src in zip(pairs, blocks):
        assert key == mdview.block_key("note.md", src)
        assert frag == mdview._relativize(mdview.markdown_to_fragment(src),
                                          doc["root"], "note.md")
        assert key != mdview.block_key("note.md", src + "x")


def test_render_blocks_cache_hit_is_stable(doc):
    text = doc["abs"].read_text(encoding="utf-8")
    a = mdview.render_blocks(text, doc["root"], "note.md")
    b = mdview.render_blocks(text, doc["root"], "note.md")
    assert [k for k, _ in a] == [k for k, _ in b]
    assert [h for _, h in a] == [h for _, h in b]


def test_render_blocks_editing_one_block_keeps_other_keys(doc):
    text = doc["abs"].read_text(encoding="utf-8")
    before = [k for k, _ in mdview.render_blocks(text, doc["root"], "note.md")]
    after = [k for k, _ in mdview.render_blocks(text + "\n追加一段。\n", doc["root"], "note.md")]
    assert after[:-1] == before
    assert len(after) == len(before) + 1


def test_render_blocks_global_definition_falls_back_to_whole_document():
    for text in ["见 [文档][d]。\n\n# 标题\n\n[d]: https://example.com\n",
                 "见 [^n]。\n\n# 标题\n\n[^n]: 脚注内容\n"]:
        pairs = mdview.render_blocks(text, Path("."), "")
        assert len(pairs) == 1, text
    plain = "# 标题\n\n正文\n\n第二段\n"
    assert len(mdview.render_blocks(plain, Path("."), "")) == 3


def test_render_endpoint_have_returns_only_missing_blocks(server):
    text = "# 一\n\n段落 A\n\n# 二\n\n段落 B\n"
    _, full = post(f"{server.base_url}/render", {"path": "note.md", "text": text})
    assert "html" in full and "keys" not in full

    _, first = post(f"{server.base_url}/render",
                    {"path": "note.md", "text": text, "have": []})
    keys = first["keys"]
    assert len(keys) == 4 and set(first["blocks"]) == set(keys)
    assert all(k in first["blocks"][k] and 'data-k="%s"' % k in first["blocks"][k]
               for k in keys)

    _, second = post(f"{server.base_url}/render",
                     {"path": "note.md", "text": text, "have": keys[:2]})
    assert second["keys"] == keys
    assert set(second["blocks"]) == set(keys[2:])

    dup = "同样的段\n\n同样的段\n"
    _, d1 = post(f"{server.base_url}/render", {"path": "note.md", "text": dup, "have": []})
    _, d2 = post(f"{server.base_url}/render",
                 {"path": "note.md", "text": dup, "have": d1["keys"][:1]})
    assert len(d2["blocks"]) == 1


def _count_renders(monkeypatch):
    calls = {"n": 0}
    real = mdview.markdown_to_fragment

    def spy(src):
        calls["n"] += 1
        return real(src)

    monkeypatch.setattr(mdview, "markdown_to_fragment", spy)
    return calls


def _doc_of_blocks(n: int) -> str:
    return "\n\n".join("第 %d 段。" % i for i in range(n))


def test_editing_one_block_rerenders_only_that_block(tmp_path, monkeypatch):
    n = 400
    text = _doc_of_blocks(n)
    assert len(mdview.split_md_blocks(text)) == n

    mdview._block_cache.clear()
    calls = _count_renders(monkeypatch)
    mdview.render_blocks(text, tmp_path, "x.md")
    assert calls["n"] == n

    lines = text.split("\n")
    lines.insert(int(len(lines) * 0.6), "改动的这一行")
    calls["n"] = 0
    mdview.render_blocks("\n".join(lines), tmp_path, "x.md")
    assert calls["n"] == 1, f"改一处却重渲染了 {calls['n']} 块"


def test_block_cache_capacity_exceeds_realistic_documents():
    realistic_blocks = 2161
    assert mdview._BLOCK_CACHE_MAX >= realistic_blocks * 10
    assert mdview._BLOCK_CACHE_CHARS >= 16 * 1024 * 1024


def test_block_cache_does_not_grow_without_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(mdview, "_BLOCK_CACHE_MAX", 64)
    monkeypatch.setattr(mdview, "_BLOCK_CACHE_CHARS", 10 ** 9)
    mdview._block_cache.clear()
    for i in range(30):
        mdview.render_blocks(_doc_of_blocks(20) + f"\n\n独有 {i}\n", tmp_path, f"f{i}.md")
    assert len(mdview._block_cache) <= 64
    assert mdview._block_cache_chars == sum(len(v) for v in mdview._block_cache.values())


def test_block_cache_char_budget_evicts(tmp_path, monkeypatch):
    monkeypatch.setattr(mdview, "_BLOCK_CACHE_CHARS", 4000)
    mdview._block_cache.clear()
    for i in range(30):
        mdview.render_blocks(f"# 标题 {i}\n\n" + ("x" * 300) + f"\n", tmp_path, f"g{i}.md")
    assert mdview._block_cache_chars <= 4000 * 1.5
    assert mdview._block_cache_chars == sum(len(v) for v in mdview._block_cache.values())


def test_mathjax_extensions_ship_with_the_bundle():
    urls = {k: u for k, _n, u, _m in mdview._ASSETS}
    assert urls["mathjax_svg"].endswith("/tex-svg-full.js"), urls
    assert urls["mathjax"].endswith("/tex-chtml-full.js"), urls
    for svg in (False, True):
        block = mdview.mathjax_block(svg=svg)
        assert "loader" not in block, block
        assert "cdn.jsdelivr" not in block, block
        assert "'physics'" in block and "'boldsymbol'" in block, block


def test_bm_is_aliased_to_boldsymbol():
    block = mdview.mathjax_block()
    assert re.search(r"bm:\s*\['\\\\boldsymbol\{#1\}',\s*1\]", block), block


def test_editor_page_disables_mathjax_autotypeset():
    block = mdview.mathjax_block(typeset=False)
    assert re.search(r"startup\s*:\s*\{\s*typeset\s*:\s*false\s*\}", block), block
    assert "window.MathJax = {" in block


def test_view_page_keeps_mathjax_autotypeset():
    for block in (mdview.mathjax_block(), mdview.mathjax_block(svg=True)):
        assert "typeset: false" not in block
        assert re.search(r"window\.MathJax\s*=\s*\{", block)


def test_only_editor_route_disables_autotypeset():
    src = Path(mdview.__file__).read_text(encoding="utf-8")
    assert src.count("mathjax_block(svg=True, typeset=False)") == 1
    assert src.count("mathjax_block(typeset=False)") == 0
    assert src.count("mathjax_block(svg=True") >= 3
    assert "mathjax_block()" not in src


def test_disabled_autotypeset_still_declares_mathjax_config():
    block = mdview.mathjax_block(typeset=False)
    assert "inlineMath" in block and "displayMath" in block
    assert re.search(r'<script defer src="[^"]+"></script>', block), block


def test_footer_page_number_follows_body_size():
    for pt in (9, 10.5, 14, 18):
        html = mdview._footer_template(pt)
        assert "pageNumber" in html and "totalPages" in html
        assert f"font-size:{pt:g}pt" in html
        assert "text-align:center" in html
    assert "font-size:10.5pt" in mdview._footer_template(10.5)
    assert "font-size:24pt" in mdview._footer_template(999)


def test_footer_template_is_comment_free():
    for pt in (6, 8, 14):
        html = mdview._footer_template(pt)
        assert "/*" not in html and "*/" not in html


def test_cdp_print_params_pin_a4_and_keep_footer():
    p = mdview._cdp_print_params(8)
    assert p["preferCSSPageSize"] is True
    assert p["displayHeaderFooter"] is True
    assert p["headerTemplate"].strip()
    assert p["footerTemplate"] == mdview._footer_template(8)


def test_print_url_carries_fs_and_token(server, doc):
    url = mdview._print_url(server, doc["abs"], 9)
    assert url.startswith(server.base_url + "/print?")
    assert "fs=9" in url
    assert urllib.parse.quote(server.token) in url
    assert urllib.parse.quote("note.md") in url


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
        except Exception as exc:
            self.error = exc

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def test_ws_call_skips_events_and_matches_reply_by_id():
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


def test_chinese_error_detail_still_reaches_the_client(server, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("中文错误：这块渲染不了")

    monkeypatch.setattr(mdview, "render_blocks_with_lines", boom)
    req = urllib.request.Request(
        f"{server.base_url}/render",
        data=json.dumps({"path": "note.md", "text": "# x\n"}).encode(),
        headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(req, timeout=20)
    assert ei.value.code == 500
    assert "中文错误" in json.loads(ei.value.read().decode("utf-8"))["error"]


def test_export_page_numbers_match_the_path_actually_taken(server, doc):
    if mdview._find_browser() is None:
        pytest.skip("本机没有 Chrome/Edge")
    fitz = pytest.importorskip("fitz", reason="需要 PyMuPDF 才能读页脚")

    modes = []
    rel = mdview.export_pdf(server, doc["abs"], pt=9, on_mode=modes.append)
    assert modes in (["cdp"], ["cli"])
    pdf = fitz.open(str(doc["root"] / rel))
    footers = []
    for page in pdf:
        cut = page.rect.height - 45
        footers.append([b[4].strip() for b in page.get_text("blocks")
                        if b[4].strip() and b[1] > cut])
    n = pdf.page_count
    if modes == ["cdp"]:
        assert footers[0] == ["1/%d" % n], footers[0]
        assert footers[-1] == ["%d/%d" % (n, n)], footers[-1]
    else:
        assert all(f == [] for f in footers), footers


def test_export_falls_back_to_cli_when_cdp_is_off(server, doc, monkeypatch):
    if mdview._find_browser() is None:
        pytest.skip("本机没有 Chrome/Edge")
    monkeypatch.setenv("MDVIEW_NO_CDP", "1")
    modes = []
    mdview.export_pdf(server, doc["abs"], pt=9, on_mode=modes.append)
    assert modes == ["cli"]


def test_table_right_after_paragraph_still_renders():
    src = "上一段文字\n| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n"
    html = mdview.markdown_to_fragment(src)
    assert "<table" in html, html
    assert "<td>1</td>" in html


def test_table_after_heading_still_renders():
    html = mdview.markdown_to_fragment("## 小标题\n| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n")
    assert "<table" in html


def test_adjacent_table_detach_is_idempotent_and_narrow():
    f = mdview._detach_adjacent_tables
    spaced = "上一段\n\n| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n"
    assert f(spaced) == spaced, "已经有空行就不能再多插一个"
    doc = "上一段\n| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n"
    once = f(doc)
    assert f(once) == once
    assert once.count("\n\n") == doc.count("\n\n") + 1


def test_detach_leaves_code_fences_and_prose_alone():
    f = mdview._detach_adjacent_tables
    fenced = "```\n| a | b |\n|---|---|\n```\n"
    assert f(fenced) == fenced, "围栏里的竖线不是表格"
    prose = "用 a | b 表示二者\n这一行不是分隔行\n"
    assert f(prose) == prose
    quoted = "> 上段\n> | 甲 | 乙 |\n> |---|---|\n"
    assert f(quoted) == quoted, "引用里的表格由 markdown 自己处理，不在这里插空行"


def test_render_endpoint_returns_table_for_adjacent_markup(server, doc):
    _, d = post(f"{server.base_url}/render", {
        "path": "note.md",
        "fs": 10.5,
        "text": "前言\n| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n",
        "have": [],
    })
    html = "".join(d.get("blocks", {}).values())
    assert "<table" in html and "<td>1</td>" in html
