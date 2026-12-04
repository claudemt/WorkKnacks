from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter, OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

__version__ = "1.0.0"
__all__ = ["main", "MDViewServer", "markdown_to_fragment", "export_pdf", "md_to_pdf", "prepare_assets", "__version__"]


BASE_CSS = r"""
:root { color-scheme: light dark; }
html, body { max-width:none; margin:0; padding:0; }
body.editor { height:100%; overflow:hidden; }
body.view { height:100%; }
body.view article { max-width:980px; margin:0 auto; padding:42px 48px 80px; }
body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei UI",sans-serif; line-height:1.72; }
img { max-width:100%; height:auto; }
pre { overflow-x:auto; padding:14px 16px; border-radius:8px; background:rgba(127,127,127,.12); }
code { font-family:"Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace; }
:not(pre) > code { padding:.12em .35em; border-radius:4px; background:rgba(127,127,127,.12); }
blockquote { margin-left:0; padding-left:1rem; border-left:4px solid #888; opacity:.9; }
table { border-collapse:collapse; width:100%; margin:1rem 0; }
th, td { border:1px solid #9996; padding:.5rem .65rem; text-align:left; }
a { text-decoration:none; } a:hover { text-decoration:underline; }
hr { border:0; border-top:1px solid #9996; margin:2rem 0; }
.toolbar { height:44px; display:flex; align-items:center; gap:12px; padding:0 14px; border-bottom:1px solid #9995; }
.grid { display:grid; grid-template-columns:1fr 1fr; height:calc(100vh - 45px); }
textarea { width:100%; height:100%; resize:none; box-sizing:border-box; border:0; border-right:1px solid #9995;
           padding:18px; font:14px/1.6 "Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace; outline:none; background:transparent; color:inherit; }
.preview { overflow:auto; padding:18px 28px 70px; }
.back { display:inline-block; margin:14px 22px 0; opacity:.75; text-decoration:none; }
"""

ASSETS_SUBDIR = "assets"
_MATHJAX_CDN_BASE = "https://cdn.jsdelivr.net/npm/mathjax@3/es5"
_ASSETS = (
    ("mathjax", "mathjax-tex-mml-chtml.js", _MATHJAX_CDN_BASE + "/tex-mml-chtml.js", "application/javascript"),
    ("mathjax_svg", "mathjax-tex-svg.js", _MATHJAX_CDN_BASE + "/tex-svg.js", "application/javascript"),
    ("hljs", "highlight.min.js",
     "https://cdn.jsdelivr.net/npm/@highlightjs/cdn-assets@11.10.0/highlight.min.js", "application/javascript"),
    ("hljs_css", "highlight-github.min.css",
     "https://cdn.jsdelivr.net/npm/@highlightjs/cdn-assets@11.10.0/styles/github.min.css", "text/css"),
)
_ASSET_LOCK = threading.Lock()
_ASSET_READY = None


def assets_dir() -> Path:
    return Path(__file__).resolve().parent / ASSETS_SUBDIR / "mdview"


def _ensure_assets() -> dict:
    global _ASSET_READY
    if _ASSET_READY is not None:
        return _ASSET_READY
    with _ASSET_LOCK:
        if _ASSET_READY is not None:
            return _ASSET_READY
        state = {}
        d = assets_dir()
        for key, name, url, _mime in _ASSETS:
            p = d / name
            ok = p.exists() and p.stat().st_size > 0
            if not ok:
                try:
                    d.mkdir(parents=True, exist_ok=True)
                    req = urllib.request.Request(url, headers={"User-Agent": "WorkKnacks-Markdown/1.0"})
                    with urllib.request.urlopen(req, timeout=20) as resp:
                        data = resp.read()
                    if data:
                        p.write_bytes(data)
                        ok = True
                except Exception:
                    ok = False
            state[key] = ok
        _ASSET_READY = state
        return state


def prepare_assets() -> dict[str, bool]:
    return dict(_ensure_assets())


def _asset_url(key: str) -> str:
    st = _ASSET_READY
    if st and st.get(key):
        return "/asset/" + key
    for k, _n, url, _m in _ASSETS:
        if k == key:
            return url
    return ""


_MATHJAX_TMPL = r"""<script>
window.MathJax = {
  loader: {load: ['[tex]/physics'], paths: {mathjax: '%(base)s'}},
  tex: {
    packages: {'[+]': ['physics']},
    inlineMath: [['$','$'],['\\(','\\)']],
    displayMath: [['$$','$$'],['\\[','\\]']]
  },
  options: {skipHtmlTags:['script','noscript','style','textarea','pre','code']}%(extra)s%(startup)s
};
</script>
<script defer src="%(src)s"></script>
"""
_HIGHLIGHT_TMPL = r"""<link rel="stylesheet" href="%(css)s">
<script defer src="%(js)s" onload="document.querySelectorAll('pre:not(.mdhl)>code').forEach(el=>hljs.highlightElement(el))"></script>
"""


def mathjax_block(svg: bool = False, typeset: bool = True) -> str:
    return _MATHJAX_TMPL % {
        "base": _MATHJAX_CDN_BASE,
        "src": _asset_url("mathjax_svg" if svg else "mathjax"),
        "extra": ",\n  svg: {fontCache: 'local', mtextInheritFont: true}" if svg else "",
        "startup": "" if typeset else ",\n  startup: {typeset: false}",
    }


def highlight_block() -> str:
    return _HIGHLIGHT_TMPL % {"css": _asset_url("hljs_css"), "js": _asset_url("hljs")}


def _inline(value: str) -> str:
    s = html.escape(value)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    return s


def _md_fallback(text: str) -> str:
    lines = str(text or "").splitlines()
    out: list[str] = []
    para: list[str] = []
    in_code, lang, buf = False, "", []

    def flush() -> None:
        if para:
            out.append("<p>" + _inline(" ".join(x.strip() for x in para)) + "</p>")
            para.clear()

    for ln in lines:
        if ln.startswith("```"):
            if in_code:
                out.append(f'<pre><code class="language-{html.escape(lang)}">{html.escape(chr(10).join(buf))}</code></pre>')
                in_code, lang, buf = False, "", []
            else:
                flush()
                in_code, lang = True, ln[3:].strip()
            continue
        if in_code:
            buf.append(ln)
            continue
        if not ln.strip():
            flush()
            continue
        h = re.match(r"^(#{1,6})(?!#)[ \t]*(.*)$", ln)
        if h:
            flush()
            out.append(f"<h{len(h.group(1))}>{_inline(h.group(2))}</h{len(h.group(1))}>")
            continue
        if ln.startswith("> "):
            flush()
            out.append(f"<blockquote>{_inline(ln[2:])}</blockquote>")
            continue
        if re.match(r"^[-*+]\s+", ln):
            out.append("<li>" + _inline(re.sub(r"^[-*+]\s+", "", ln)) + "</li>")
            continue
        para.append(ln)
    flush()
    if in_code:
        out.append(f'<pre><code class="language-{html.escape(lang)}">{html.escape(chr(10).join(buf))}</code></pre>')
    joined = "\n".join(out)
    joined = re.sub(r"(?s)(?:<li>.*?</li>\n?)+", lambda m: "<ul>\n" + m.group(0) + "\n</ul>", joined)
    return joined


def _math_escaped(text: str, p: int) -> bool:
    bs = 0
    k = p - 1
    while k >= 0 and text[k] == "\\":
        bs += 1
        k -= 1
    return bs % 2 == 1


def _math_spans(text: str):
    n = len(text)
    mask = [False] * n
    off = 0
    in_code = False
    for ln in text.split("\n"):
        if ln.lstrip().startswith("```"):
            in_code = not in_code
            for q in range(off, off + len(ln)):
                mask[q] = True
        elif in_code:
            for q in range(off, off + len(ln)):
                mask[q] = True
        off += len(ln) + 1
    opens = ["$$", "\\[", "\\(", "$"]
    close = {"$$": "$$", "\\[": "\\]", "\\(": "\\)", "$": "$"}
    spans = []
    i = 0
    while i < n:
        if mask[i]:
            i += 1
            continue
        od = None
        L = 0
        for d in opens:
            if text.startswith(d, i):
                od = d
                L = len(d)
                break
        if od is None:
            i += 1
            continue
        if od == "$":
            if _math_escaped(text, i) or (i + 1 < n and text[i + 1] == "$"):
                i += 1
                continue
        cl = close[od]
        s = i
        j = i + L
        found = None
        while j + len(cl) <= n:
            if mask[j]:
                j += 1
                continue
            if od == "$":
                if text[j] == "$" and (j + 1 >= n or text[j + 1] != "$") and not _math_escaped(text, j):
                    found = j
                    break
                j += 1
            else:
                if text.startswith(cl, j) and not _math_escaped(text, j):
                    found = j
                    break
                j += 1
        if found is None:
            i += L
            continue
        e = found + len(cl)
        if od == "$" and e - 2 > s and (text[s + 1].isspace() or text[e - 2].isspace()):
            i += 1
            continue
        spans.append((s, e))
        i = e
    return spans


def _protect_math_regions(text: str):
    text = str(text)
    store: dict = {}
    out: list = []
    last = 0
    for k, (s, e) in enumerate(_math_spans(text)):
        out.append(text[last:s])
        tok = "MJXMATH%dZ" % k
        store[tok] = text[s:e]
        out.append(tok)
        last = e
    out.append(text[last:])
    return "".join(out), store


def _restore_math_regions(frag: str, store: dict) -> str:
    if not store:
        return frag
    return re.sub(
        r"MJXMATH\d+Z",
        lambda m: html.escape(store[m.group(0)]) if m.group(0) in store else m.group(0),
        frag,
    )


def _normalize_atx_headings(text: str) -> str:
    lines = text.split("\n")
    out: list[str] = []
    fence: tuple[str, int] | None = None
    for ln in lines:
        m = _FENCE_RE.match(ln)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence = None
            out.append(ln)
            continue
        if m:
            fence = (m.group(1)[0], len(m.group(1)))
            out.append(ln)
            continue
        hm = re.match(r"^( {0,3})(#{1,6})(?!#)([^\n]*)$", ln)
        if hm:
            lead, hashes, rest = hm.group(1), hm.group(2), hm.group(3)
            stripped = rest.rstrip(" \t")
            tail = rest[len(stripped):]
            if not stripped:
                out.append(lead + hashes + " " + tail)
            elif stripped[0].isspace():
                out.append(ln)
            else:
                out.append(lead + hashes + " " + rest)
            continue
        out.append(ln)
    return "\n".join(out)


_QUOTE_OPEN_AFTER = "（(【[「『“‘"
_QUOTE_CLOSE_BEFORE = "，。、；：？！）)】]」』”’,.;:!?…—"
_BLOCK_END = re.compile(
    r"</(?:p|li|td|th|dd|dt|div|blockquote|figcaption|h[1-6]|tr|table|ul|ol|pre)\s*>", re.I
)


def _pair_quotes(text: str, opening: bool) -> tuple[str, bool]:
    """把一段文字里的 ASCII 直引号配成中文弯引号：前一个开、后一个关。"""
    chars = list(text)
    for i, ch in enumerate(chars):
        if ch != '"':
            continue
        prev = text[i - 1] if i else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if prev and prev in _QUOTE_OPEN_AFTER:
            is_open = True
        elif nxt and nxt in _QUOTE_CLOSE_BEFORE:
            is_open = False
        elif not prev or prev.isspace():
            is_open = True
        elif not nxt or nxt.isspace():
            is_open = False
        else:
            is_open = opening           # 中文里引号两边都是汉字，只能靠前后配对来判
        chars[i] = '<span class="cq">“</span>' if is_open else '<span class="cq">”</span>'
        opening = not is_open
    return "".join(chars), opening


def _smart_quotes(fragment: str) -> str:
    """中文弯引号：只改文本节点，代码块、行内代码、标签属性里的引号原样保留。

    配对状态跨行内标签（strong/em/a…）保持，遇到块级结束标签才重置，
    否则「这是一段**加粗**的话」后半截的收引号会被当成开引号。
    """
    parts = re.split(r"(<[^>]*>)", fragment)
    depth = 0
    opening = True
    for i, part in enumerate(parts):
        if part.startswith("<"):
            low = part.lower()
            if re.match(r"<(?:code|pre|kbd|samp|script|style)\b", low):
                depth += 1
            elif re.match(r"</(?:code|pre|kbd|samp|script|style)\s*>", low):
                depth = max(0, depth - 1)
            elif _BLOCK_END.match(part):
                opening = True
            continue
        if depth or '"' not in part and "'" not in part:
            continue
        parts[i], opening = _pair_quotes(part, opening)
        # Hong Kong's 这类英文所有格：夹在字母中间的单引号用右单引号
        parts[i] = re.sub(r"(?<=[A-Za-z])'(?=[A-Za-z])", "’", parts[i])
    return "".join(parts)


_CJK_RANGE = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_CHAR = re.compile(f"[{_CJK_RANGE}]")
_LATIN_CHAR = re.compile(r"[A-Za-z]")
_CJK_LATIN_GAP = "\u2009"          # 六分之一全角，正好是「小空隙」


def _add_cjk_latin_gap(fragment: str) -> str:
    """中文与英文之间补一个细空隙：「我是David」→「我是 David」。

    只在汉字与拉丁字母相邻处补：数字不算（「1997年」保持紧贴），
    已经隔了空格或标点的不补；代码块、行内代码原样保留。
    """
    parts = re.split(r"(<[^>]*>)", fragment)
    depth = 0
    prev = ""
    for i, part in enumerate(parts):
        if part.startswith("<"):
            low = part.lower()
            if re.match(r"<(?:code|pre|kbd|samp|script|style)\b", low):
                depth += 1
            elif re.match(r"</(?:code|pre|kbd|samp|script|style)\s*>", low):
                depth = max(0, depth - 1)
            elif _BLOCK_END.match(part) or re.match(
                r"<(?:p|li|td|th|h[1-6]|div|blockquote|figcaption)\b", low
            ):
                prev = ""                 # 换段落就不该跟上一段末尾凑在一起
            continue
        if depth or not part:
            continue
        out = []
        for ch in part:
            if prev and (
                (_CJK_CHAR.match(prev) and _LATIN_CHAR.match(ch))
                or (_LATIN_CHAR.match(prev) and _CJK_CHAR.match(ch))
            ):
                out.append(_CJK_LATIN_GAP)
            out.append(ch)
            prev = ch
        parts[i] = "".join(out)
    return "".join(parts)


def markdown_to_fragment(text: str) -> str:
    text = str(text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    toks, store = _protect_math_regions(text)
    toks = _normalize_atx_headings(toks)
    try:
        import markdown
        frag = markdown.markdown(
            toks, extensions=["extra", "fenced_code", "tables", "sane_lists"], output_format="html5"
        )
    except Exception:
        frag = _md_fallback(toks)
    frag = _smart_quotes(frag)
    frag = _add_cjk_latin_gap(frag)
    return _restore_math_regions(frag, store)


def _relativize(fragment: str, root: Path, file_rel: str) -> str:
    dir_pos = file_rel.rsplit("/", 1)[0] if "/" in file_rel else "."

    def repl(m) -> str:
        attr, url = m.group(1), m.group(2)
        if not url or url.startswith(("#", "//", "http://", "https://", "data:", "mailto:", "javascript:")):
            return m.group(0)
        if url.startswith(("/view?", "/edit?", "/file?")):
            return m.group(0)
        seg = url.split("#", 1)
        path, anchor = seg[0], ("#" + seg[1]) if len(seg) > 1 else ""
        if not path:
            return m.group(0)
        ppos = (dir_pos + "/" + path) if path[0] != "/" else path.lstrip("/")
        ppos = os.path.normpath(ppos).replace("\\", "/")
        if ppos.startswith(".."):
            return m.group(0)
        full = (root / ppos).resolve()
        try:
            rel = full.relative_to(root).as_posix()
        except ValueError:
            return m.group(0)
        low = path.lower()
        if attr == "src":
            route = "/file?path=" + urllib.parse.quote(rel)
        elif low.endswith((".md", ".markdown")):
            route = "/view?path=" + urllib.parse.quote(rel)
        else:
            route = "/file?path=" + urllib.parse.quote(rel)
        return f'{attr}="{route}{anchor}"'

    return re.sub(r'\b(src|href)="([^"]*)"', repl, fragment)


_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*(.*)$")

_GLOBAL_DEF_RE = re.compile(r"^[ \t]{0,3}(?:\[[^\]]+\]|\*\[[^\]]+\]):[ \t]", re.M)

_BLOCK_CACHE_MAX = 24000
_BLOCK_CACHE_CHARS = 64 * 1024 * 1024
_block_cache: "OrderedDict[tuple, str]" = OrderedDict()
_block_cache_chars = 0
_block_cache_lock = threading.Lock()


def _advance_math(open_delim, line: str):
    i, n = 0, len(line)
    while i < n:
        if open_delim is None:
            if line.startswith("$$", i) and not _math_escaped(line, i):
                open_delim, i = "$$", i + 2
                continue
            if line.startswith("\\[", i) and not _math_escaped(line, i):
                open_delim, i = "\\[", i + 2
                continue
        else:
            closer = "$$" if open_delim == "$$" else "\\]"
            if line.startswith(closer, i) and not _math_escaped(line, i):
                open_delim, i = None, i + 2
                continue
        i += 1
    return open_delim


_BLOCK_TAGS = {
    "div", "table", "section", "article", "aside", "header", "footer", "nav", "main",
    "figure", "figcaption", "blockquote", "details", "summary", "dl", "ol", "ul", "li",
    "p", "pre", "form", "fieldset", "iframe", "script", "style", "canvas", "video",
    "audio", "center", "address", "caption", "colgroup", "tbody", "thead", "tfoot",
    "tr", "td", "th", "dd", "dt", "noscript", "template", "picture", "svg",
    "h1", "h2", "h3", "h4", "h5", "h6",
}
_VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "area", "base",
              "col", "embed", "source", "track", "wbr"}
_HTML_OPEN_RE = re.compile(r"^[ \t]*<([a-zA-Z][a-zA-Z0-9]*)(?:\s[^>]*)?/?>")


def _next_state(state, ln: str):
    if state is not None:
        kind = state[0]
        if kind == "fence":
            m = _FENCE_RE.match(ln)
            if m and m.group(1)[0] == state[1] and len(m.group(1)) >= state[2] and not m.group(2).strip():
                return None
            return state
        if kind == "math":
            d = _advance_math(state[1], ln)
            return ("math", d) if d else None
        if kind == "html":
            return None if ("</" + state[1]) in ln.lower() else state
        return state

    m = _FENCE_RE.match(ln)
    if m:
        return ("fence", m.group(1)[0], len(m.group(1)))
    mo = _HTML_OPEN_RE.match(ln)
    if mo:
        tag = mo.group(1).lower()
        if tag in _BLOCK_TAGS and tag not in _VOID_TAGS and ("</" + tag) not in ln.lower():
            return ("html", tag)
    d = _advance_math(None, ln)
    return ("math", d) if d else None


def block_ranges(text: str) -> tuple:
    lines = str(text).split("\n")
    n = len(lines)
    ranges: list = []
    start = None
    state = None

    for i in range(n):
        ln = lines[i]
        blank = not ln.strip()
        if blank and state is None:
            if start is not None:
                ranges.append([start, i])
                start = None
            continue
        if start is None:
            start = i
        if not blank:
            state = _next_state(state, ln)
    if start is not None:
        ranges.append([start, n])

    merged: list = []
    for s, e in ranges:
        if merged and lines[s][:1] in (" ", "\t"):
            merged[-1][1] = e
        else:
            merged.append([s, e])
    return lines, merged


def split_md_blocks(text: str) -> list:
    lines, ranges = block_ranges(text)
    return ["\n".join(lines[s:e]) for s, e in ranges]


def block_key(file_rel: str, src: str) -> str:
    return hashlib.sha1((file_rel + "\x00" + src).encode("utf-8")).hexdigest()[:12]


def _cache_get(key: tuple) -> "str | None":
    with _block_cache_lock:
        val = _block_cache.get(key)
        if val is not None:
            _block_cache.move_to_end(key)
        return val


def _cache_over() -> bool:
    return len(_block_cache) > _BLOCK_CACHE_MAX or _block_cache_chars > _BLOCK_CACHE_CHARS


def _cache_put(key: tuple, val: str) -> None:
    global _block_cache_chars
    with _block_cache_lock:
        if not _block_cache:
            _block_cache_chars = 0
        old = _block_cache.get(key)
        if old is not None:
            _block_cache_chars -= len(old)
        _block_cache[key] = val
        _block_cache_chars += len(val)
        _block_cache.move_to_end(key)
        while _cache_over() and len(_block_cache) > 1:
            _, v = _block_cache.popitem(last=False)
            _block_cache_chars -= len(v)


def render_blocks_with_lines(text: str, root: Path, file_rel: str = "") -> list:
    text = str(text)
    if _GLOBAL_DEF_RE.search(text):
        frag = markdown_to_fragment(text)
        if file_rel:
            frag = _relativize(frag, root, file_rel)
        return [(block_key(file_rel, text), frag, 0)]

    lines, ranges = block_ranges(text)
    out = []
    for s, e in ranges:
        src = "\n".join(lines[s:e])
        key = block_key(file_rel, src)
        ck = (str(root), key)
        frag = _cache_get(ck)
        if frag is None:
            frag = markdown_to_fragment(src)
            if file_rel:
                frag = _relativize(frag, root, file_rel)
            _cache_put(ck, frag)
        out.append((key, frag, s))
    return out


def render_blocks(text: str, root: Path, file_rel: str = "") -> list:
    return [(k, h) for k, h, _ln in render_blocks_with_lines(text, root, file_rel)]


EXTRA_JS = r'''
const _sty=document.createElement('style');
_sty.textContent='.toolbar{position:relative}.savedbar{position:absolute;right:14px;top:calc(100% + 8px);padding:5px 12px;border-radius:8px;background:#2f9e5f;color:#fff;font-size:13px;opacity:0;transform:translateY(-4px);transition:opacity .16s,transform .16s;pointer-events:none;z-index:55}.savedbar.bad{background:#c0392b}.savedbar.on{opacity:1;transform:none}.jumpfl{outline:2px solid rgba(74,144,226,.9);outline-offset:3px;border-radius:4px}';
document.head.appendChild(_sty);
const _savedMsg=document.createElement('span');
_savedMsg.className='savedbar'; _savedMsg.setAttribute('aria-hidden','true'); document.body.appendChild(_savedMsg);
let _savedT=null;
function showSaved(txt,bad){ _savedMsg.textContent=txt; _savedMsg.classList.toggle('bad',!!bad); _savedMsg.classList.add('on'); clearTimeout(_savedT); _savedT=setTimeout(function(){ _savedMsg.classList.remove('on'); },1500); }
// 打字路径上只累加计数器，绝不做全文比对：大文档下「当前文本 === 已存文本」
// 是 O(n) 扫描，每敲一个字都跑一次，正是输入发黏的来源。
let _editSeq=0, _savedSeq=0;
const _dirSty=document.createElement('style');
_dirSty.textContent='.dirsav{display:inline-flex;align-items:center;gap:6px;font:12px/1.2 ui-sans-serif,system-ui,sans-serif;padding:4px 10px;border-radius:999px;background:rgba(127,127,127,.13);margin-right:4px;user-select:none}.dirsav::before{content:"";width:8px;height:8px;border-radius:50%;flex:none;transition:background .2s}.dirsav.clean{opacity:.75}.dirsav.clean::before{background:#2f9e5f}.dirsav.unsaved{opacity:1;font-weight:600}.dirsav.unsaved::before{background:#e6a700}';
document.head.appendChild(_dirSty);
const _dir=document.createElement('span');
_dir.className='dirsav clean'; _dir.textContent='已保存'; _dir.title='无改动';
pathEl.parentNode.insertBefore(_dir,pathEl);
let _dirtyNow=false;
function _setDirty(b){
  b=!!b;
  if(b===_dirtyNow) return;              // 状态没变就不碰 DOM，避免每次按键触发样式重算
  _dirtyNow=b;
  _dir.classList.toggle('unsaved',b); _dir.classList.toggle('clean',!b);
  _dir.textContent=b?'未保存':'已保存';
  _dir.title=b?'未保存 · Ctrl+S':'无改动';
}
source.addEventListener('input',function(){ _editSeq++; _setDirty(true); pdfRel=null; scheduleSave(); });
let _flashT=null;
function flash(el){ if(el&&el.classList){ el.classList.add('jumpfl'); clearTimeout(_flashT); _flashT=setTimeout(function(){ el.classList.remove('jumpfl'); },900); } }
// 给每个预览块贴上「源码起始行」：/render 返回的 lines 与 keys 一一对应，
// 而 preview.children 的顺序就是 keys 的顺序，按序贴即可（块增删也不用特殊处理）。
const _applyBlocksRaw=_applyBlocks;
_applyBlocks=function(d){
  const made=_applyBlocksRaw(d);
  const lines=(d&&d.lines)||[];
  const kids=preview.children;
  for(let i=0;i<kids.length;i++){
    const el=kids[i];
    if(!el.getAttribute) continue;
    const v=lines[i];
    if(v==null){ if(el.hasAttribute('data-l')) el.removeAttribute('data-l'); }
    else if(el.getAttribute('data-l')!==String(v)) el.setAttribute('data-l',String(v));
  }
  return made;
};
function caretLine(){ return srcLines(source.value.slice(0,source.selectionStart)).length-1; }
function scrollTopOf(el){ return preview.scrollTop + (el.getBoundingClientRect().top - preview.getBoundingClientRect().top); }
function jumpByRatio(dst,srcEl){ const maxS=Math.max(1,srcEl.scrollHeight-srcEl.clientHeight); const maxD=Math.max(1,dst.scrollHeight-dst.clientHeight); const r=(srcEl.scrollTop||0)/maxS; dst.scrollTop=r*maxD; }
// ---------- 源码行 ↔ 预览块 的双向定位 ----------
// 每个预览块都带 data-l（该块在源码里的起始行），来自 /render 的 lines[];
// 比「只按标题行对齐」精确得多：正文段落、代码块、列表都能对上。
function blockLine(el){
  if(!el||!el.getAttribute) return -1;
  const v=el.getAttribute('data-l');
  if(v==null) return -1;
  const n=parseInt(v,10);
  return isNaN(n)?-1:n;
}
function blockAtLine(line){
  const kids=preview.children; let hit=null;
  for(let i=0;i<kids.length;i++){
    const l=blockLine(kids[i]);
    if(l<0) continue;
    if(l<=line) hit=kids[i]; else break;     // 块按行号升序，越过就可以停
  }
  return hit;
}
function blockAtTop(){
  const kids=preview.children, probe=preview.scrollTop+4; let hit=null;
  for(let i=0;i<kids.length;i++){
    const l=blockLine(kids[i]);
    if(l<0) continue;
    if(scrollTopOf(kids[i])<=probe) hit=kids[i]; else break;
  }
  return hit;
}
function jumpToPrev(){
  const line=caretLine();
  clearView();
  const el=blockAtLine(line);
  if(!el){ jumpByRatio(preview,source); return; }
  preview.scrollTop=Math.max(0,scrollTopOf(el)-preview.clientHeight*0.10);
  flash(el);
}
function jumpToSrc(){
  // 先在预览还保持原尺寸时量出「顶部是哪个块」，再切视图（切了尺寸会变）
  const el=blockAtTop();
  const line=el?blockLine(el):0;
  clearView(); source.focus();
  const parts=srcLines(source.value);
  const g=Math.max(0,Math.min(line<0?0:line,parts.length-1));
  let off=0; for(let k=0;k<g;k++) off+=parts[k].length+1;
  try{ source.setSelectionRange(off,off); }catch(_){}
  // 用覆盖层实测的行偏移定位，折行之后也是准的（旧版按比例估算，一折行就漂）
  const top=(typeof mmLineOffset==='function')?mmLineOffset(g):-1;
  source.scrollTop = top>=0 ? Math.max(0,top+16-6)
                            : Math.max(0,(g/Math.max(1,parts.length))*(source.scrollHeight-source.clientHeight));
  if(el) flash(el);
}
let _decoGen=0, _dTimer=null;
function clearDeco(){ _decoGen++; if(_dTimer){clearTimeout(_dTimer);_dTimer=null;} }
function scheduleDecorate(){ _decoGen++; if(_dTimer){clearTimeout(_dTimer);}
  const d=(_pendingDeco&&_pendingDeco.length>40)?400:120;
  _dTimer=setTimeout(function(){ _chunkDeco(_decoGen); },d); }
function _mathBlocks(){
  const out=[], kids=preview.children;
  for(let i=0;i<kids.length;i++){
    const t=kids[i].textContent||'';
    if(t.indexOf('$')>=0||t.indexOf('\\(')>=0||t.indexOf('\\[')>=0) out.push(kids[i]);
  }
  return out;
}
function _yieldIdle(){ return new Promise(function(res){ if(window.requestIdleCallback){ requestIdleCallback(function(){ res(); },{timeout:150}); } else { setTimeout(res,1); } }); }
function _live(el){ return !!el && !!el.parentNode; }
function _decoRoots(exact){
  if(!exact) return _mathBlocks();
  const out=[];
  for(let i=0;i<_pendingDeco.length;i++){ if(_live(_pendingDeco[i])) out.push(_pendingDeco[i]); }
  return out;
}
async function _chunkDeco(gen){
  if(gen!==_decoGen) return;
  const exact=_decoExact;
  if(!exact&&!needsDeco()) return;
  if(!window.MathJax||!window.MathJax.typesetPromise){ if(gen===_decoGen) setTimeout(function(){ if(gen===_decoGen) _chunkDeco(gen); },300); return; }
  if(window.MathJax.startup&&window.MathJax.startup.promise){
    try{ await window.MathJax.startup.promise; }catch(_){}
    if(gen!==_decoGen) return;
  }
  const nodes=_decoRoots(exact);
  let i=0; let last=(typeof performance!=='undefined')?performance.now():Date.now();
  const BATCH=40;
  while(i<nodes.length){
    if(gen!==_decoGen) return;
    const batch=nodes.slice(i,i+BATCH);
    _decoTyping=true;
    try{ await window.MathJax.typesetPromise(batch); }catch(_){}
    finally{ _decoTyping=false; }
    if(exact){ for(let b=0;b<batch.length;b++){ const k=_pendingDeco.indexOf(batch[b]); if(k>=0) _pendingDeco.splice(k,1); } }
    i+=batch.length;
    const now=(typeof performance!=='undefined')?performance.now():Date.now();
    if(i<nodes.length&&now-last>12){ last=now; await _yieldIdle(); }
  }
  if(gen!==_decoGen) return;
  if(exact){
    _pendingDeco=_pendingDeco.filter(_live);
    if(!_pendingDeco.length) _decoExact=false;
  }
  _decoTail(gen, exact?nodes:null);
}
function _decoTail(gen, roots){
  if(gen!==_decoGen) return;
  if(!window.hljs) return;
  if(!roots){ try{ preview.querySelectorAll('pre code').forEach(function(e){ try{ hljs.highlightElement(e); }catch(_){ } }); }catch(_){ } return; }
  for(let i=0;i<roots.length;i++){
    const r=roots[i];
    try{
      if(r.tagName==='PRE'){ const c=r.querySelector('code'); if(c) hljs.highlightElement(c); }
      r.querySelectorAll('pre code').forEach(function(e){ try{ hljs.highlightElement(e); }catch(_){ } });
    }catch(_){ }
  }
}
function jumpTo(which){ try{ if(which==='src') jumpToSrc(); else jumpToPrev(); }catch(_){} }
const mdhl=document.getElementById('mdhl');
const mdhlCode=mdhl?mdhl.firstElementChild:null;
const hlBtn=document.getElementById('hlBtn');
const _hlSty=document.createElement('style');
_hlSty.textContent=[
'.srcwrap{position:relative;flex:0 0 var(--src,30%);min-width:70px;box-sizing:border-box;border-right:1px solid #9995;overflow:hidden}',
'#source{position:absolute;left:0;top:0;width:100%;height:100%;box-sizing:border-box;border:0;border-right:0;padding:16px 18px 16px 66px;font:14px/1.6 "Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace;white-space:pre;tab-size:8;outline:none;background:transparent;color:inherit;overflow:auto;z-index:1}',
// 覆盖层的宽高交给 CSS（inset:0 + 100%），绝不用 JS 快照 px —— 快照会在滚动条出现前取到偏大的宽度，
// 一开折行两侧断行就错位。右边距再加上 textarea 的滚动条宽度（--sbw），内容宽度才能真正相等。
'.mdhl{position:absolute;inset:0;margin:0;padding:16px 18px 16px 66px;padding-right:calc(18px + var(--sbw,0px));border:0;box-sizing:border-box;overflow:hidden;font:14px/1.6 "Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace;white-space:pre;tab-size:8;background:transparent;color:inherit;pointer-events:none;z-index:0}',
'.mdhl code{display:block;margin:0;padding:0;font:inherit;white-space:pre;tab-size:8;background:none;color:inherit;border:0;border-radius:0;counter-reset:mmln 0}',
// 逐行渲染：每行一个 .mml，行号走 CSS counter，插入/删除行时自动重编号，不用改任何属性
'.mdhl .mml{position:relative;min-height:var(--mmlh,22.4px);min-height:1lh;white-space:pre}',
'.mdhl .mml::before{counter-increment:mmln;content:counter(mmln);position:absolute;left:calc(-1 * var(--gutl,66px));box-sizing:border-box;width:var(--gutw,48px);text-align:right;padding-right:4px;border-right:1px solid rgba(127,127,127,.16);color:var(--gutfg,rgba(128,128,128,.78));font:inherit;line-height:inherit;pointer-events:none;user-select:none}',
// 软换行：textarea 与覆盖层必须用完全相同的断行规则，否则文字会和光标错位
'body.wrap #source{white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere}',
'body.wrap .mdhl,body.wrap .mdhl code,body.wrap .mdhl .mml{white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere}',
'body.src-max .srcwrap{flex:1 1 auto;border-right:0}',
'body.prev-max .srcwrap{display:none}',
'body:not(.srchl) .mdhl{color:transparent}',
'body.srchl #source{color:transparent;caret-color:#4a90e2}',
'body.srchl #source::selection{background:rgba(74,144,226,.28);color:#24292f}',
'@media (prefers-color-scheme:dark){body.srchl #source::selection{color:#e6edf3}}',
'body.srchl #source::placeholder{color:rgba(128,128,128,.62)}',
'body.srchl-cmp .mdhl{visibility:hidden}',
'body.srchl-cmp #source{color:inherit}',
'@media (prefers-color-scheme:dark){.mdhl .mml::before{color:rgba(160,160,160,.7);border-right-color:rgba(200,200,200,.14)}}',
'.tb.on{background:rgba(74,144,226,.18);color:#4a90e2}',
'.mdhl .mm-hh,.mdhl .mm-f,.mdhl .mm-fm,.mdhl .mm-hr,.mdhl .mm-q,.mdhl .mm-t,.mdhl .mm-p{color:#8b949e}',
'.mdhl .mm-h{color:#0550ae}',
'.mdhl .mm-c{color:#8250df;background:rgba(127,127,127,.13);border-radius:3px}',
'.mdhl .mm-b{color:#cf222e}',
'.mdhl .mm-i{color:#953800}',
'.mdhl .mm-a{color:#0969da;text-decoration:underline}',
'.mdhl .mm-m{color:#0a7f5a}',
'.mdhl .mm-l{color:#e36209}',
'@media (prefers-color-scheme:dark){',
' .mdhl .mm-h{color:#79c0ff}',
' .mdhl .mm-c{color:#d2a8ff}',
' .mdhl .mm-b{color:#ff7b72}',
' .mdhl .mm-i{color:#ffa657}',
' .mdhl .mm-a{color:#6cb6ff}',
' .mdhl .mm-m{color:#56d4ae}',
' .mdhl .mm-l{color:#ffa657}',
' .mdhl .hljs-keyword,.mdhl .hljs-selector-tag,.mdhl .hljs-literal,.mdhl .hljs-section,.mdhl .hljs-link,.mdhl .hljs-name{color:#ff7b72}',
' .mdhl .hljs-string,.mdhl .hljs-title,.mdhl .hljs-type,.mdhl .hljs-attribute,.mdhl .hljs-symbol,.mdhl .hljs-bullet,.mdhl .hljs-addition,.mdhl .hljs-variable,.mdhl .hljs-template-tag,.mdhl .hljs-template-variable,.mdhl .hljs-regexp{color:#a5d6ff}',
' .mdhl .hljs-comment,.mdhl .hljs-quote,.mdhl .hljs-deletion,.mdhl .hljs-meta{color:#8b949e}',
' .mdhl .hljs-number,.mdhl .hljs-built_in,.mdhl .hljs-builtin-name,.mdhl .hljs-doctag,.mdhl .hljs-attr,.mdhl .hljs-selector-attr,.mdhl .hljs-selector-pseudo{color:#79c0ff}',
'}'
].join('\n');
document.head.appendChild(_hlSty);

const MM_SMALL=400, MM_DELAY=90;
// 逐行渲染：MM_DIVS[i] 与 MM_LINES[i] 一一对应，MM_PREV 用来做行级 diff。
// 行号由 CSS counter 生成，行序变了自动重编号，不需要写任何属性。
let MM_ON=true, MM_LH=22.4, MM_LINES=[], MM_PREV=[], MM_ESC=[], MM_INFO=[], MM_CODE=new Map(),
    MM_DIVS=[], MM_GUTW=0, MM_SBW=-1, MM_TIMER=null, MM_RAFP=0;
function srcLines(v){ return String(v).replace(/^\ufeff/,'').split(/\r\n|\r|\n/); }
function mmEsc(s){ return (s.indexOf('&')>=0||s.indexOf('<')>=0||s.indexOf('>')>=0)?s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'):s; }
const MM_INLINE=/(`+[^`]*`+)|(\*\*[^*]+\*\*|__[^_]+__)|(\*[^*]+\*|(?<![0-9A-Za-z_])_[^_\n]+_(?![0-9A-Za-z_]))|(!?\[[^\]\n]*\]\([^)\n]*\))|(\\[\[\]()]|\$\$[^$\n]*\$\$|\$[^$\n]*\$|\\[A-Za-z]+)/g;
function mmInl(s){
  return s.replace(MM_INLINE,function(m,code,strong,em,link,math){
    if(code!==undefined)return '<span class="mm-c">'+code+'</span>';
    if(strong!==undefined)return '<span class="mm-b">'+strong+'</span>';
    if(em!==undefined)return '<span class="mm-i">'+em+'</span>';
    if(link!==undefined)return '<span class="mm-a">'+link+'</span>';
    if(math!==undefined)return '<span class="mm-m">'+math+'</span>';
    return m;
  });
}
function mmScan(lines){
  const n=lines.length, info=new Array(n);
  let fence=null, o=-1, fm=false;
  if(n&&/^---[ \t]*$/.test(lines[0]))fm=true;
  for(let i=0;i<n;i++){
    const raw=lines[i];
    if(fm){ info[i]={k:'fm'}; if(i>0&&/^(---|\.\.\.)[ \t]*$/.test(raw))fm=false; continue; }
    const s=raw.replace(/^[ \t]+/,'');
    const m=/^(`{3,}|~{3,})[ \t]*([^\s`~]*)/.exec(s);
    if(fence){
      if(m&&m[1].charAt(0)===fence.ch.charAt(0)&&m[1].length>=fence.ch.length){
        for(let j=o+1;j<i;j++)info[j].b1=i;
        info[i]={k:'fence'}; fence=null; o=-1;
      } else info[i]={k:'code',lang:fence.lang,b0:o,b1:-1};
    } else if(m){
      fence={ch:m[1],lang:(m[2]||'').toLowerCase()};
      o=i; info[i]={k:'fence',open:true,lang:fence.lang};
    } else info[i]={k:'text'};
  }
  if(fence){ for(let j=o+1;j<n;j++)info[j].b1=n; }
  return info;
}
function mmSplit(html){
  const out=[]; let cur='', i=0; const open=[];
  while(i<html.length){
    const c=html.charAt(i);
    if(c==='<'){
      const j=html.indexOf('>',i);
      if(j<0){ cur+=html.slice(i); break; }
      const tag=html.slice(i,j+1);
      if(tag.charAt(1)==='/')open.pop();
      else if(!/\/>$/.test(tag))open.push(tag);
      cur+=tag; i=j+1;
    } else if(c==='\n'){
      out.push(cur+(open.length?'</span>'.repeat(open.length):''));
      cur=open.join(''); i++;
    } else { cur+=c; i++; }
  }
  out.push(cur+(open.length?'</span>'.repeat(open.length):''));
  return out;
}
function mmCodeBlock(b0,b1,lang){
  const hit=MM_CODE.get(b0);
  if(hit)return hit;
  const src=MM_LINES.slice(b0+1,b1).join('\n');
  let html=null;
  if(lang&&window.hljs&&window.hljs.getLanguage&&window.hljs.getLanguage(lang)){
    try{ html=window.hljs.highlight(src,{language:lang,ignoreIllegals:true}).value; }catch(_){ html=null; }
  }
  if(html===null||html===undefined)html=mmEsc(src);
  const arr=mmSplit(html);
  MM_CODE.set(b0,arr);
  return arr;
}
function mmLineHtml(i){
  const it=MM_INFO[i], e=MM_ESC[i];
  if(!it)return e===undefined?'':e;
  if(it.k==='code'){
    const arr=mmCodeBlock(it.b0,it.b1,it.lang), v=arr[i-it.b0-1];
    return v===undefined?e:v;
  }
  if(it.k==='fm')return '<span class="mm-fm">'+e+'</span>';
  if(it.k==='fence'){
    const m=/^([ \t]*)(`{3,}|~{3,})([^]*)$/.exec(e);
    return m?(m[1]+'<span class="mm-f">'+m[2]+m[3]+'</span>'):('<span class="mm-f">'+e+'</span>');
  }
  if(/^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$/.test(e))return '<span class="mm-hr">'+e+'</span>';
  const hm=/^([ \t]{0,3})(#{1,6})([ \t]|$)/.exec(e);
  if(hm)return '<span class="mm-hh">'+hm[1]+hm[2]+'</span><span class="mm-h">'+mmInl(e.slice(hm[1].length+hm[2].length))+'</span>';
  const qm=/^([ \t]*)((?:&gt;[ \t]?)+)([^]*)$/.exec(e);
  if(qm)return '<span class="mm-q">'+qm[1]+qm[2]+'</span>'+mmInl(qm[3]);
  if(/^[ \t]*\|/.test(e))return '<span class="mm-t">'+e.replace(/\|/g,'<span class="mm-p">|</span>')+'</span>';
  const lm=/^([ \t]*)([-*+]|\d{1,9}[.)])([ \t])/.exec(e);
  if(lm)return lm[1]+'<span class="mm-l">'+lm[2]+'</span>'+mmInl(e.slice(lm[1].length+lm[2].length));
  return mmInl(e);
}
function mmLineH(){
  try{
    const cs=getComputedStyle(source), lh=parseFloat(cs.lineHeight);
    if(lh&&isFinite(lh)&&lh>0)return lh;
    return (parseFloat(cs.fontSize)||14)*1.6;
  }catch(_){ return 22.4; }
}
function mmGutter(n){
  // 行号列宽跟着位数走：99 行不用占 4 位的地方，10000 行也不会挤成一团。
  const digits=Math.max(2, String(Math.max(1,n)).length);
  const rw=Math.round(digits*8.6+14);
  if(rw===MM_GUTW) return;
  MM_GUTW=rw;
  const pad=(rw+18)+'px';
  mdhlCode.style.setProperty('--gutw', rw+'px');
  mdhlCode.style.setProperty('--gutl', pad);
  source.style.paddingLeft=pad;
  mdhl.style.paddingLeft=pad;
}
function mmLineOffset(i){
  // 第 i 行相对文本起点的纵向偏移，用于「跳到对应位置」时精确定位
  const d=MM_DIVS[i]; if(!d) return 0;
  return d.getBoundingClientRect().top - mdhlCode.getBoundingClientRect().top;
}
function mmSetLine(i){
  const d=MM_DIVS[i]; if(!d) return;
  const h=mmLineHtml(i);
  if(d.__h!==h){ d.__h=h; d.innerHTML=h; }
}
function mmPatch(){
  const lines=MM_LINES, n=lines.length, prev=MM_PREV, m=prev.length;
  // 行级 diff：先比公共前缀、再比公共后缀，中间才是真正变了的部分。
  // 于是「在中间敲一个字」只重写那 1 个节点，而不是把后面几千行全部重建 ——
  // 大文档下这是输入跟不跟手的关键。
  let p=0; while(p<n && p<m && lines[p]===prev[p]) p++;
  let s=0; while(s<n-p && s<m-p && lines[n-1-s]===prev[m-1-s]) s++;
  const midOld=m-p-s, midNew=n-p-s;
  if(midOld===midNew){
    for(let k=0;k<midNew;k++) mmSetLine(p+k);
    MM_PREV=lines.slice();
    return;
  }
  const box=mdhlCode, ref=MM_DIVS[p+midOld]||null;
  for(let k=0;k<midOld;k++){ const d=MM_DIVS[p+k]; if(d&&d.parentNode===box) box.removeChild(d); }
  if(midNew<=0){ MM_DIVS.splice(p,midOld); MM_PREV=lines.slice(); return; }

  const fresh=[], hs=new Array(midNew);
  for(let k=0;k<midNew;k++) hs[k]=mmLineHtml(p+k);

  // 逐个建节点，但先攒进 fragment 再一次插进活 DOM：避免每个节点都触发一次布局。
  // 不能用「拼一整串 HTML 再一次 innerHTML」——某行的高亮标签没闭合时，后面的 <div> 会被
  // 解析成它的子节点，行数与节点数就对不上了。
  const frag=document.createDocumentFragment();
  for(let k=0;k<midNew;k++){
    const d=document.createElement('div');
    d.className='mml';
    d.__h=hs[k];
    d.innerHTML=hs[k];
    fresh.push(d);
    frag.appendChild(d);
  }
  box.insertBefore(frag,ref);
  MM_DIVS.splice(p,midOld,...fresh);
  MM_PREV=lines.slice();
}
function mmSync(){
  if(!mdhl||!mdhlCode)return;
  // 宽高交给 CSS（inset:0），这里只管一件事：textarea 的竖滚动条会吃掉十几像素文本宽度，
  // 覆盖层自己不出滚动条，必须在右内边距上补回来，否则折行位置整体错开。
  // 按当次布局读，短文档没有滚动条时就不补，长文档出现滚动条时自动补上。
  const sb=Math.max(0,source.offsetWidth-source.clientWidth);
  if(sb!==MM_SBW){
    MM_SBW=sb;
    mdhl.style.setProperty('--sbw',sb+'px');
  }
  mdhl.scrollTop=source.scrollTop; mdhl.scrollLeft=source.scrollLeft;
}
function mmRefresh(){
  MM_LH=mmLineH();
  const lines=srcLines(source.value);
  const n=lines.length;
  MM_LINES=lines;
  MM_ESC=new Array(n);
  MM_CODE=new Map();
  MM_INFO=mmScan(lines);
  for(let i=0;i<n;i++) MM_ESC[i]=mmEsc(lines[i]);
  if(mdhlCode) mdhlCode.style.setProperty('--mmlh', MM_LH+'px');
  mmGutter(n);
  mmSync();      // 先把滚动条补偿算好，再建节点：否则第一帧会按偏大的宽度折行
  mmPatch();
  mmSync();      // 建完节点再同步一次滚动位置（内容变了，scrollTop 可能被夹住）
}

function mmSchedule(){
  if(MM_TIMER)clearTimeout(MM_TIMER);
  const n=MM_LINES.length;
  if(n<=MM_SMALL){ mmRefresh(); return; }   // 小文档输入即刻刷新，避免文字延迟出现
  MM_TIMER=setTimeout(function(){ MM_TIMER=null; mmRefresh(); },MM_DELAY);
}
function mmSet(on){
  MM_ON=!!on;
  body.classList.toggle('srchl',MM_ON);
  if(hlBtn){ hlBtn.classList.toggle('on',MM_ON); hlBtn.title=MM_ON?'源码高亮：开':'源码高亮：关'; }
  try{ localStorage.setItem('mdview.srchl',MM_ON?'1':'0'); }catch(_){}
}
let wrapBtn=null;
function mmWrap(on){
  on=!!on;
  body.classList.toggle('wrap',on);
  source.setAttribute('wrap',on?'soft':'off');
  if(wrapBtn){ wrapBtn.classList.toggle('on',on); wrapBtn.title=on?'自动换行：开':'自动换行：关'; }
  try{ localStorage.setItem('mdview.wrap',on?'1':'0'); }catch(_){}
  mmRefresh();          // 折行会改变每行高度，行号与覆盖层都要重算
}
if(mdhl&&mdhlCode&&hlBtn){
  // 自动换行开关：放在高亮按钮左边
  wrapBtn=document.createElement('button');
  wrapBtn.type='button'; wrapBtn.className='tb'; wrapBtn.id='wrapBtn';
  wrapBtn.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M3 12h13a3 3 0 0 1 0 6h-5"/><path d="M13 15l-2 3 2 3"/><path d="M3 18h4"/></svg>';
  hlBtn.parentNode.insertBefore(wrapBtn,hlBtn);
  wrapBtn.addEventListener('click',function(){ mmWrap(!body.classList.contains('wrap')); });

  hlBtn.addEventListener('click',function(){ mmSet(!MM_ON); });
  source.addEventListener('input',mmSchedule);
  source.addEventListener('scroll',function(){
    if(MM_RAFP)return;
    // 滚动只需要同步位移，不再重渲染：整层都是真实行节点，交给浏览器滚就行
    MM_RAFP=requestAnimationFrame(function(){ MM_RAFP=0; mmSync(); });
  });
  source.addEventListener('compositionstart',function(){ body.classList.add('srchl-cmp'); });
  source.addEventListener('compositionend',function(){ body.classList.remove('srchl-cmp'); mmSchedule(); });
  window.addEventListener('resize',function(){ mmRefresh(); });
  if(window.ResizeObserver){ try{ new ResizeObserver(function(){ mmRefresh(); }).observe(source); }catch(_){} }
  let _on=true;
  try{ _on=localStorage.getItem('mdview.srchl')!=='0'; }catch(_){}
  mmSet(_on);
  let _wr=true;
  try{ _wr=localStorage.getItem('mdview.wrap')!=='0'; }catch(_){}
  mmWrap(_wr);          // 顺带完成第一次渲染：行号、内容一次到位
  (function waitHljs(n){
    if(window.hljs){ mmRefresh(); return; }
    if(n<60)setTimeout(function(){ waitHljs(n+1); },120);
  })(0);
}

let PDFPT=FSDEF;                     // 默认跟后端一致（五号 10.5pt）
function ptLabel(v){
  const k=String(parseFloat(v));
  try{ if(typeof FSLABEL!=='undefined'&&FSLABEL[k]) return FSLABEL[k]; }catch(_){}
  return k+'pt';
}
// 图注自动比正文小一挡（跟后端 caption_pt 同一张梯级表）
function paperCap(pt){
  let cap=FSMIN;
  try{ for(let i=0;i<FSLADDER.length;i++){ const v=FSLADDER[i]; if(v<pt-1e-9)cap=v; } }catch(_){}
  return cap<pt?cap:pt;
}
// 预览用的是打印页那份排版规则，字号靠变量喂，改挡位不用重新渲染
function setPaperFs(pt){
  if(!preview)return;
  window.__wkFs=pt;                     // /render 要按这个字号算表格列宽
  preview.style.setProperty('--wk-fs',pt+'pt');
  preview.style.setProperty('--wk-fscap',paperCap(pt)+'pt');
}
(function(){
  const sel=document.getElementById('fsSel');
  const sty=document.createElement('style');
  sty.textContent='.fssel{appearance:none;background:transparent;border:0;color:inherit;font:12px/1 inherit;'
   +'padding:6px 4px;border-radius:7px;cursor:pointer;opacity:.85;transition:background .16s ease,opacity .16s ease}'
   +'.fssel:hover{background:rgba(127,127,127,.16);opacity:1}'
   +'.fssel option{color:#111;background:#fff}';
  document.head.appendChild(sty);
  // 只认挡位表里的值：老版本存过 8pt / 11pt 这种，直接回到新默认（五号），
  // 否则用户以为没改，导出来还是小的
  try{
    const v=parseFloat(localStorage.getItem('mdview.pdfpt'));
    if(v>=FSMIN&&v<=FSMAX&&FSLABEL[String(v)])PDFPT=v;
  }catch(_){}
  if(!sel)return;
  sel.value=String(PDFPT);
  if(sel.value!==String(PDFPT)){
    const o=document.createElement('option');
    o.value=String(PDFPT); o.textContent=ptLabel(PDFPT);
    sel.appendChild(o); sel.value=String(PDFPT);
  }
  sel.addEventListener('change',function(){
    PDFPT=parseFloat(sel.value)||FSDEF;
    try{ localStorage.setItem('mdview.pdfpt',String(PDFPT)); }catch(_){}
    setPaperFs(PDFPT);
    renderPreview(true);          // 表格列宽按字号算过，换挡位要重排一遍
    toast('字号 '+ptLabel(PDFPT));
    pdfRel=null;                 // 字号变了，旧 PDF 一律作废，否则点导出还是老样子
    if(body.classList.contains('show-pdf')){ exportPdf(); }
  });
  setPaperFs(PDFPT);
})();

// 预览按纸张宽度缩放：窗口放得下就 1:1，放不下就整体等比缩，不出横向滚动条
(function(){
  const pane=document.getElementById('previewPane');
  if(!pane||!preview)return;
  function fit(){
    try{
      const w=pane.clientWidth-32, page=794;      // 210mm @96dpi
      if(w<=0)return;
      let z=Math.min(1,w/page);
      z=Math.max(0.25,Math.round(z*100)/100);
      preview.style.zoom=z;
    }catch(_){}
  }
  // 打印时紧贴标题的 <hr> 会被后端吃掉；预览里也藏掉，免得两边对不上
  function tidyRules(){
    const kids=preview.children;
    function isHead(n){ return !!n&&/^H[1-6]$/.test((n.firstElementChild||{}).tagName||''); }
    for(let i=0;i<kids.length;i++){
      const el=kids[i].firstElementChild;
      if(!el||el.tagName!=='HR')continue;
      kids[i].style.display=(i===0||isHead(kids[i-1])||isHead(kids[i+1]))?'none':'';
    }
  }
  let pending=0;
  function soon(){
    if(pending)cancelAnimationFrame(pending);
    pending=requestAnimationFrame(function(){ pending=0; tidyRules(); });
  }
  window.addEventListener('resize',fit);
  const pv=document.getElementById('prevBtn');
  if(pv)pv.addEventListener('click',function(){ setTimeout(fit,30); });
  new MutationObserver(soon).observe(preview,{childList:true});
  setTimeout(function(){ fit(); tidyRules(); },0);
})();

(function(){
  const pg=document.createElement('div');
  pg.id='pgbar';
  pg.innerHTML='<div class="pgtop"><span class="pgtx">准备…</span><span class="pgnum">0%</span></div>'
    +'<div class="pgtrack"><i class="pgfill"></i></div>'
    ;
  document.body.appendChild(pg);
  const sty=document.createElement('style');
  sty.textContent='#pgbar{position:fixed;left:50%;bottom:18px;transform:translate(-50%,14px);width:min(420px,86vw);'
   +'padding:12px 16px 13px;border-radius:12px;background:#242424;color:#fff;box-shadow:0 8px 30px rgba(0,0,0,.35);'
   +'font-size:13px;opacity:0;pointer-events:none;transition:opacity .18s ease,transform .18s ease;z-index:70}'
   +'#pgbar.on{opacity:1;transform:translate(-50%,0)}'
   +'#pgbar .pgtop{display:flex;justify-content:space-between;gap:12px;margin-bottom:8px}'
   +'#pgbar .pgtx{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
   +'#pgbar .pgnum{flex:0 0 auto;opacity:.75;font-variant-numeric:tabular-nums}'
   +'#pgbar .pgtrack{height:6px;border-radius:3px;background:rgba(255,255,255,.18);overflow:hidden}'
   +'#pgbar .pgfill{display:block;height:100%;width:0;border-radius:3px;background:#4a90e2;transition:width .22s linear}'
   ;
  document.head.appendChild(sty);

  const tx=pg.querySelector('.pgtx'), num=pg.querySelector('.pgnum'), fill=pg.querySelector('.pgfill');
  let timer=null, pct=0, busy=false;
  function paint(text,p){
    if(text)tx.textContent=text;
    p=Math.max(0,Math.min(100,p));
    fill.style.width=p+'%';
    num.textContent=Math.round(p)+'%';
  }
  function stop(){ if(timer){clearInterval(timer);timer=null;} pg.classList.remove('on'); busy=false; }

  exportPdf=async function(){
    if(busy)return;
    clearTimeout(rT);
    try{ await saveNow(); }catch(_){}
    busy=true; pct=0;
    paint('准备…',0); pg.classList.add('on');
    let jid=null;
    try{
      const resp=await fetch('/export',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:REL,token:TOK,fs:PDFPT})});
      const data=await resp.json().catch(function(){return{};});
      jid=data&&data.job;
      if(!jid){ stop(); toast((data&&data.error)||'导出失败'); return; }
    }catch(_){ stop(); toast('导出失败'); return; }
    timer=setInterval(function(){ pct=pct+(92-pct)*0.045; paint(null,pct); },220);
    let out=null, err='';
    for(let i=0;i<1500;i++){
      await new Promise(function(z){ setTimeout(z,250); });
      let s=null;
      try{
        const rr=await fetch('/exportstatus?id='+encodeURIComponent(jid)+'&token='+encodeURIComponent(TOK));
        s=await rr.json();
      }catch(_){ continue; }
      if(!s)continue;
      if(s.stage)tx.textContent=s.stage;
      if(typeof s.progress==='number'&&s.progress>pct){ pct=s.progress; paint(null,pct); }
      if(s.state==='done'){ out=s.pdf||''; break; }
      if(s.state==='error'){ err=s.error||'导出失败'; break; }
    }
    if(timer){ clearInterval(timer); timer=null; }
    if(out){
      paint('完成',100);
      await new Promise(function(z){ setTimeout(z,300); });
      stop(); pdfRel=out; await showPdf(out);
    }else{
      stop(); toast(err||'导出超时');
    }
  };
})();

// ===================== 自动保存 / 断线自保 =====================
// 写盘频率要够低，不能和打字抢主线程；同时又要保证「真的丢不了」。
//   · 停手 2.5 秒后才落盘（打字过程中一次都不写）
//   · 连续不停地输入，最多 20 秒兜一次底
//   · Ctrl+S / 导出 PDF / 切到后台 / 窗口失焦 / 关页面 —— 立即落盘
//   · 输入法组合中（拼音未上屏）不写，等 compositionend
const _AS_IDLE = 2500, _AS_MAX = 20000;
let _asTimer = null, _asBusy = false, _asFirst = 0, _composing = false;

function _postSave(text, bye){
  return fetch('/save', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({path:REL, text:text, token:TOK, c:CID, bye:!!bye})})
    .then(function(r){ return !!r.ok; })
    .catch(function(){ return false; });
}

async function flushSave(){
  if(_asTimer){ clearTimeout(_asTimer); _asTimer = null; }
  _asFirst = 0;
  if(_editSeq === _savedSeq){ _setDirty(false); _clearOffline(); return true; }
  if(_asBusy) return false;
  if(_composing) return false;           // 拼音还没上屏，等 compositionend 再写，免得打断输入
  const seq = _editSeq, snapshot = source.value;
  _asBusy = true;
  let ok = false;
  try{
    ok = await _postSave(snapshot, false);
    if(!ok){ await new Promise(function(z){ setTimeout(z, 250); }); ok = await _postSave(snapshot, false); }
    if(ok){
      if(seq > _savedSeq) _savedSeq = seq;
      _setDirty(_editSeq !== _savedSeq);   // 保存期间又打字了，就还是未保存
      _clearOffline();
    }else{
      _setDirty(true);
      _showOffline();                      // 断开时不在这里疯狂重试，交给心跳恢复后再补
    }
  }finally{
    _asBusy = false;
    // 保存期间又敲了字才需要追赶；写失败就等心跳恢复，别每两秒撞一次空
    if(ok && _editSeq !== _savedSeq) scheduleSave();
  }
  return ok;
}

function scheduleSave(){
  if(_editSeq === _savedSeq) return;
  if(!_asFirst) _asFirst = Date.now();
  if(Date.now() - _asFirst >= _AS_MAX){ flushSave(); return; }
  if(_asTimer) clearTimeout(_asTimer);
  _asTimer = setTimeout(flushSave, _AS_IDLE);
}

async function manualSave(){             // Ctrl+S：写盘并给一次明确反馈
  // 正好有一次保存在飞的时候别直接报「失败」，等它落地再判
  for(let i=0; i<20 && _asBusy; i++) await new Promise(function(z){ setTimeout(z, 50); });
  const ok = await flushSave();
  showSaved(ok ? '已保存' : '保存失败', !ok);
}

saveNow = flushSave;                     // 导出 PDF 前先落盘
source.addEventListener('compositionstart', function(){ _composing = true; });
source.addEventListener('compositionend', function(){ _composing = false; scheduleSave(); });

let _offBar = null, _offTxt = null, _pingFails = 0;
function _ensureOffBar(){
  if(_offBar) return;
  const st = document.createElement('style');
  st.textContent = '.wkoff{position:fixed;left:0;right:0;top:44px;z-index:80;display:none;'
    + 'align-items:center;gap:12px;padding:9px 14px;background:#c0392b;color:#fff;'
    + 'font:13px/1.4 ui-sans-serif,system-ui,sans-serif;box-shadow:0 2px 10px rgba(0,0,0,.3)}'
    + '.wkoff.on{display:flex}'
    + '.wkoff span{flex:1 1 auto}'
    + '.wkoff button{appearance:none;border:0;border-radius:6px;padding:5px 11px;cursor:pointer;'
    + 'background:rgba(255,255,255,.22);color:#fff;font:12px/1.4 inherit;flex:none}'
    + '.wkoff button:hover{background:rgba(255,255,255,.36)}';
  document.head.appendChild(st);
  _offBar = document.createElement('div');
  _offBar.className = 'wkoff';
  _offTxt = document.createElement('span');
  const dl = document.createElement('button');
  dl.type = 'button';
  dl.textContent = '下载当前内容';
  dl.addEventListener('click', function(){
    const parts = String(ABS).split(/[\\\/]/);
    const name = parts[parts.length - 1] || 'untitled.md';
    const blob = new Blob([source.value], {type:'text/markdown;charset=utf-8'});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function(){ URL.revokeObjectURL(a.href); }, 4000);
  });
  _offBar.appendChild(_offTxt);
  _offBar.appendChild(dl);
  document.body.appendChild(_offBar);
}
function _showOffline(){
  _ensureOffBar();
  _offTxt.textContent = '⚠ 与本地编辑服务的连接已断开，改动没有写进磁盘。先点右侧存一份副本，再重新打开这个 .md';
  _offBar.classList.add('on');
}
function _clearOffline(){ if(_offBar) _offBar.classList.remove('on'); }

// 心跳兼健康检查：连不上就把话说明白，别让用户以为已经保存了。
// 注意这里不能在每次心跳都调用 scheduleSave —— 那会把「停手 2.5 秒落盘」的定时器
// 每 3 秒往后推一次，变成永远不落盘。只在「刚恢复连接」时补写一次。
window.__wkPing = async function(){
  try{
    const r = await fetch('/ping?c=' + encodeURIComponent(CID), {cache:'no-store'});
    if(!r.ok) throw new Error('ping');
    const back = _pingFails >= 2;
    _pingFails = 0;
    _clearOffline();
    if(back && _editSeq !== _savedSeq) flushSave();
  }catch(_){
    _pingFails++;
    if(_pingFails >= 2) _showOffline();
  }
};

// 离开页面：有未保存内容就「保存并退出」一次搞定，避免两个请求抢先后
window.__wkLeave = function(e){
  if(e && e.persisted) return;          // 进 bfcache 时不能关服务，否则回来就废了
  clearTimeout(_asTimer); _asTimer = null;
  if(_editSeq !== _savedSeq && navigator.sendBeacon){
    const body = JSON.stringify({path:REL, text:source.value, token:TOK, c:CID, bye:true});
    navigator.sendBeacon('/save', new Blob([body], {type:'application/json'}));
  }else{
    navigator.sendBeacon('/bye?c=' + encodeURIComponent(CID));
  }
};

// 切到后台 / 窗口失焦先落盘（不打断输入：这时候本来也没在打字）
document.addEventListener('visibilitychange', function(){
  if(document.hidden && _editSeq !== _savedSeq) flushSave();
});
window.addEventListener('blur', function(){ if(_editSeq !== _savedSeq) flushSave(); });

// 从 bfcache 回来（浏览器「后退」）时立刻报活：卸载时已经注销过自己，这里补回来，
// 别让服务以为页面都走光了。
window.addEventListener('pageshow', function(e){
  if(e && e.persisted && window.__wkPing) window.__wkPing();
});
if(window.__wkPing) window.__wkPing();
'''


EDITOR_TEMPLATE ='<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n<title>编辑 · __TITLE__</title>\n<style>__CSS__</style>\n<style>__PAPER_CSS__</style>\n<style>\nbody.editor{height:100%;overflow:hidden;}\n.toolbar{height:44px;display:flex;align-items:center;gap:6px;padding:0 8px;border-bottom:1px solid #9995;user-select:none;}\n.tb{appearance:none;background:transparent;border:0;color:inherit;cursor:pointer;padding:6px;border-radius:7px;line-height:0;display:inline-flex;align-items:center;gap:6px;transition:background .16s ease,color .16s ease,transform .1s ease;}\n.tb:hover{background:rgba(127,127,127,.16);}\n.tb:active{transform:scale(.9);}\n.tb svg{width:18px;height:18px;display:block;pointer-events:none;}\n.vsep{width:1px;height:20px;background:#9995;margin:0 4px;}\n.spacer{flex:1;}\n.path{font:12px/1.4 Consolas,"Cascadia Code",ui-monospace,monospace;opacity:.9;cursor:copy;padding:5px 8px;border-radius:7px;max-width:58vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;transition:background .16s ease,color .16s ease;}\n.path:hover{background:rgba(127,127,127,.14);}\n.path.copied{background:#4a90e2;color:#fff;}\n.grid{display:flex;height:calc(100vh - 44px);}\n#source{flex:0 0 var(--src,30%);min-width:70px;resize:none;box-sizing:border-box;border:0;border-right:1px solid #9995;padding:16px 18px;font:14px/1.6 "Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace;outline:none;background:transparent;color:inherit;white-space:pre;overflow:auto;}\n.splitter{flex:0 0 7px;cursor:col-resize;position:relative;}\n.splitter::after{content:\'\';position:absolute;top:0;bottom:0;left:2px;right:2px;border-radius:3px;background:#9993;transition:background .15s;}\n.splitter:hover::after,.splitter.active::after{background:#4a90e2;}\n.preview{flex:1 1 auto;min-width:0;overflow:auto;padding:14px 16px 36px;background:rgba(127,127,127,.13);}\n#preview{box-sizing:border-box;width:210mm;min-height:297mm;margin:0 auto;padding:20mm 18mm;background:#fff;color:#000;font-size:var(--wk-fs,10.5pt);line-height:1.8;box-shadow:0 1px 2px rgba(0,0,0,.10),0 10px 30px rgba(0,0,0,.14);}\n#preview .blk{margin:0;}\nbody.src-max .splitter,body.src-max .preview{display:none;}\nbody.prev-max .splitter{display:none;}\nbody.prev-max .preview{flex:1 1 auto;}\n#backBtn{display:none;}\nbody.src-max #backBtn,body.prev-max #backBtn,body.show-pdf #backBtn{display:inline-flex;}\nbody.show-pdf #srcBtn,body.show-pdf #prevBtn{display:none;}\n#pdfFrame{width:100%;height:calc(100vh - 44px);border:0;display:none;background:#fff;}\nbody.show-pdf .grid{display:none;}\nbody.show-pdf #pdfFrame{display:block;}\n.toast{position:fixed;right:16px;bottom:14px;padding:8px 14px;border-radius:8px;background:#202020;color:#fff;font-size:13px;opacity:0;transform:translateY(6px);transition:opacity .18s ease,transform .18s ease;pointer-events:none;z-index:60;max-width:70vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}\n.toast.on{opacity:.95;transform:none;}\n</style>\n__HIGHLIGHT____MATHJAX__</head>\n<body class="editor">\n<div class="toolbar">\n<button id="backBtn" class="tb" type="button" title="返回"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5"/><path d="M12 19l-7-7 7-7"/></svg></button>\n<button id="srcBtn" class="tb" type="button" title="编辑全屏"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><rect x="5" y="6" width="6.5" height="12" rx="1" fill="currentColor" stroke="none"/><path d="M14.5 9.5 17.5 12l-3 2.5"/></svg></button>\n<button id="prevBtn" class="tb" type="button" title="预览全屏"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><rect x="12.5" y="6" width="6.5" height="12" rx="1" fill="currentColor" stroke="none"/><path d="M9.5 9.5 6.5 12l3 2.5"/></svg></button>\n<select id="fsSel" class="fssel" title="PDF 正文字号">__FSOPTS__</select>\n<button id="printBtn" class="tb" type="button" title="导出 PDF · Ctrl+P"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9V3h12v6"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="7"/></svg></button>\n<button id="hlBtn" class="tb" type="button" title="源码高亮"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15.5 3.5 20.5 8.5 9 20H4v-5z"/><path d="M3 21h18"/></svg></button>\n<span class="vsep"></span><span class="spacer"></span>\n<span class="path" id="path" title="路径">__ABS_TEXT__</span>\n<button id="copyBtn" class="tb" type="button" title="复制路径"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button>\n<span id="toast" class="toast"></span>\n</div>\n<div class="grid">\n<div class="srcwrap" id="srcwrap"><pre class="mdhl" id="mdhl" aria-hidden="true"><code></code></pre><textarea id="source" spellcheck="false" wrap="off" placeholder="Markdown…"></textarea></div>\n<div class="splitter" id="splitter" title="拖动调整比例"></div>\n<div class="preview" id="previewPane"><article id="preview"></article></div>\n</div>\n<iframe id="pdfFrame" title="PDF"></iframe>\n<script>\nconst REL=__REL__; const TOK=__TOK__; const SRC=__SRC__; const ABS=__ABS_JS__; const CID=__CID__; const FSLABEL=__FSLABEL__; const FSDEF=__FSDEF__, FSMIN=__FSMIN__, FSMAX=__FSMAX__, FSLADDER=__FSLADDER__;\nconst body=document.body;\nconst grid=document.querySelector(\'.grid\');\nconst source=document.getElementById(\'source\');\nconst preview=document.getElementById(\'preview\');\nconst splitter=document.getElementById(\'splitter\');\nconst pathEl=document.getElementById(\'path\');\nconst backBtn=document.getElementById(\'backBtn\');\nconst srcBtn=document.getElementById(\'srcBtn\');\nconst prevBtn=document.getElementById(\'prevBtn\');\nconst printBtn=document.getElementById(\'printBtn\');\nconst pdfFrame=document.getElementById(\'pdfFrame\');\nconst toastEl=document.getElementById(\'toast\');\nconst copyBtn=document.getElementById(\'copyBtn\');\nsource.value=SRC;\n\nlet rT=null, saveNow=null;\nlet _pendingDeco=[], _decoExact=false, _decoSeq=0, _needHeal=false, _decoTyping=false;\nfunction needsDeco(){const t=source.value;return /\\$|\\\\\\(|\\\\\\[|\\$\\$/.test(t)||/```/.test(t);}\nasync function renderPreview(force){\n  const seq=++_decoSeq;\n  let have=[];\n  if(!force){for(let i=0;i<preview.children.length;i++){const k=preview.children[i].getAttribute(\'data-k\');if(k)have.push(k);}}\n  let d=null;\n  try{\n    const r=await fetch(\'/render\',{method:\'POST\',headers:{\'Content-Type\':\'application/json\'},body:JSON.stringify({text:source.value,path:REL,have:have,fs:(window.__wkFs||FSDEF)})});\n    d=await r.json();\n  }catch(_){ return; }\n  if(seq!==_decoSeq) return;\n  _decoGen++;\n  while(_decoTyping){ await new Promise(function(r){ setTimeout(r,10); }); }\n  if(d&&d.keys){ const made=_applyBlocks(d); for(let i=0;i<made.length;i++)_pendingDeco.push(made[i]); _decoExact=true; }\n  else return;\n  if(_needHeal){ _needHeal=false; preview.innerHTML=\'\'; return renderPreview(true); }\n  if(!_pendingDeco.length) _decoExact=false;\n  if(_pendingDeco.length) scheduleDecorate();\n  else if(needsDeco()) scheduleDecorate();\n  else clearDeco();\n}\nfunction _applyBlocks(d){\n  const keys=d.keys, blocks=d.blocks||{}, old=preview.children, n=old.length, m=keys.length;\n  let p=0;\n  while(p<n&&p<m&&old[p].getAttribute(\'data-k\')===keys[p])p++;\n  let s=0;\n  while(s<n-p&&s<m-p&&old[n-1-s].getAttribute(\'data-k\')===keys[m-1-s])s++;\n  const pool=new Map();\n  for(let i=p;i<n-s;i++){\n    const k=old[i].getAttribute(\'data-k\');\n    let a=pool.get(k); if(!a){a=[];pool.set(k,a);}\n    a.push(old[i]);\n  }\n  const made=[], tpl=document.createElement(\'div\');\n  let ref=preview.children[p]||null;\n  for(let j=p;j<m-s;j++){\n    const k=keys[j];\n    let node=null, a=pool.get(k);\n    if(a&&a.length)node=a.pop();\n    if(!node){\n      tpl.innerHTML=blocks[k]||\'\';\n      node=tpl.firstElementChild;\n      if(!node){node=document.createElement(\'div\');node.className=\'blk\';node.setAttribute(\'data-k\',k);_needHeal=true;}\n      made.push(node);\n    }\n    preview.insertBefore(node,ref);\n    ref=node.nextSibling;\n  }\n  pool.forEach(function(a){for(let i=0;i<a.length;i++){if(a[i].parentNode===preview)preview.removeChild(a[i]);}});\n  return made;\n}\nfunction onInput(){\n  if(rT)clearTimeout(rT); rT=setTimeout(renderPreview,90);\n}\nsource.addEventListener(\'input\',onInput);\ndocument.addEventListener(\'keydown\',function(e){\n  var m=(e.ctrlKey||e.metaKey);\n  if(m&&!e.altKey&&e.key===\'s\'){e.preventDefault(); manualSave();}\n  else if(m&&!e.altKey&&e.key===\'p\'){e.preventDefault(); togglePdf();}\n  else if(m&&e.altKey&&e.key===\'ArrowLeft\'){e.preventDefault(); jumpTo("src");}\n  else if(m&&e.altKey&&e.key===\'ArrowRight\'){e.preventDefault(); jumpTo("prev");}\n});\n\nlet dragging=false;\nsplitter.addEventListener(\'pointerdown\',function(e){dragging=true;splitter.classList.add(\'active\');try{splitter.setPointerCapture(e.pointerId);}catch(_){} e.preventDefault();});\nsplitter.addEventListener(\'pointermove\',function(e){\n  if(!dragging)return; const r=grid.getBoundingClientRect(); if(r.width<=0)return;\n  let pct=((e.clientX-r.left)/r.width)*100; pct=Math.min(90,Math.max(10,pct));\n  grid.style.setProperty(\'--src\',pct+\'%\');\n});\nfunction endDrag(){dragging=false;splitter.classList.remove(\'active\');}\nsplitter.addEventListener(\'pointerup\',endDrag);\nsplitter.addEventListener(\'pointercancel\',endDrag);\n\nfunction updateTitles(){\n  srcBtn.title=body.classList.contains(\'src-max\')?\'还原\':\'编辑全屏\';\n  prevBtn.title=body.classList.contains(\'prev-max\')?\'还原\':\'预览全屏\';\n}\nfunction clearView(){ body.classList.remove(\'src-max\',\'prev-max\',\'show-pdf\'); updateTitles(); }\nfunction toggleSrc(){ if(body.classList.contains(\'show-pdf\')){leavePdf();return;} const on=!body.classList.contains(\'src-max\'); clearView(); if(on)body.classList.add(\'src-max\'); updateTitles(); }\nfunction togglePrev(){ if(body.classList.contains(\'show-pdf\')){leavePdf();return;} const on=!body.classList.contains(\'prev-max\'); clearView(); if(on)body.classList.add(\'prev-max\'); updateTitles(); }\nsrcBtn.addEventListener(\'click\',toggleSrc);\nprevBtn.addEventListener(\'click\',togglePrev);\nbackBtn.addEventListener(\'click\',function(){ if(body.classList.contains(\'show-pdf\')){leavePdf();} else clearView(); });\n\nlet histPushed=false, pdfRel=null, exportPdf=null;\nasync function showPdf(relPdf){\n  clearView(); body.classList.add(\'show-pdf\');\n  pdfFrame.src=\'/file?path=\'+encodeURIComponent(relPdf)+\'#toolbar=1&navpanes=0&view=FitH\';\n  if(!histPushed){try{history.pushState({v:\'pdf\'},\'\');}catch(_){} histPushed=true;}\n  toast(relPdf.split(\'/\').pop());\n}\nfunction backToMd(){ body.classList.remove(\'show-pdf\'); histPushed=false; }\nfunction leavePdf(){ if(histPushed){ try{history.back();}catch(_){ backToMd(); } } else backToMd(); }\nwindow.addEventListener(\'popstate\',function(){ if(body.classList.contains(\'show-pdf\')) backToMd(); });\nasync function togglePdf(){ if(body.classList.contains(\'show-pdf\')){leavePdf();return;} if(pdfRel){showPdf(pdfRel);} else await exportPdf(); }\nprintBtn.addEventListener(\'click\',togglePdf);\n\nlet copyTimer=null;\nasync function copyPath(){\n  try{ await navigator.clipboard.writeText(ABS); }\n  catch(_){ const ta=document.createElement(\'textarea\'); ta.value=ABS; document.body.appendChild(ta); ta.select(); try{document.execCommand(\'copy\');}catch(__){} ta.remove(); }\n  pathEl.textContent=\'已复制 ✓\'; pathEl.classList.add(\'copied\');\n  clearTimeout(copyTimer); copyTimer=setTimeout(function(){ pathEl.textContent=ABS; pathEl.classList.remove(\'copied\'); },1500);\n}\npathEl.addEventListener(\'click\',copyPath);\ncopyBtn.addEventListener(\'click\',copyPath);\n\nlet toastTimer=null;\nfunction toast(msg){ toastEl.textContent=msg; toastEl.classList.add(\'on\'); clearTimeout(toastTimer); toastTimer=setTimeout(function(){toastEl.classList.remove(\'on\');},1800); }\n\nsetInterval(function(){ if(window.__wkPing){ window.__wkPing(); } else { fetch(`/ping?c=${encodeURIComponent(CID)}`).catch(function(){}); } },3000);\ndocument.addEventListener("visibilitychange",function(){ if(!document.hidden) fetch(`/ping?c=${encodeURIComponent(CID)}`).catch(function(){}); });\nwindow.addEventListener("pagehide",function(e){ if(window.__wkLeave){ window.__wkLeave(e); } else { navigator.sendBeacon(`/bye?c=${encodeURIComponent(CID)}`); } });\n\nupdateTitles(); clearView(); renderPreview();__EXTRA__\n</script></body></html>\n'

VIEW_TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title><style>__CSS__</style>__HIGHLIGHT____MATHJAX__</head>
<body class="view">
<a class="back" href="javascript:if(history.length>1){history.back()}else{window.close()}">✕ 关闭</a>
<article id="content"></article>
<script>
const REL=__REL__; const SRC=__SRC__;
const CID=__CID__;
function beat(){ fetch('/ping?c='+encodeURIComponent(CID), {cache:'no-store'}).catch(function(){}); }
(async()=>{
  const r=await fetch('/render',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:SRC,path:REL,c:CID})});
  const d=await r.json();
  const c=document.getElementById('content'); c.innerHTML=d.html;
  if(window.hljs)c.querySelectorAll('pre code').forEach(e=>hljs.highlightElement(e));
  if(window.MathJax&&MathJax.typesetPromise)MathJax.typesetPromise([c]).catch(()=>{});
})();
setInterval(beat, 3000);
beat();
window.addEventListener('pageshow',(e)=>{ if(e&&e.persisted) beat(); });
window.addEventListener('pagehide',(e)=>{ if(e&&e.persisted) return; navigator.sendBeacon('/bye?c='+encodeURIComponent(CID)); });
</script></body></html>"""


# 排版规则只写一份：打印页原样展开，编辑器预览加 #preview 前缀复用。
# 否则「预览里看到的」和「导出 PDF 的」两套样式各改各的，迟早对不上。
# 约定：一条规则写一行（值换行没关系），注释单独成行——预览的加前缀逻辑按行处理。
PAPER_RULES = r"""
/* 中文引号改为宋体的全角字形：Latin Modern 的 “ ” 是半角窄字形，
   夹在汉字中间几乎没有空隙，排出来像两个小竖点 */
span.cq{font-family:"SimSun","宋体",serif;font-style:normal;}

/* 正文：首行缩进两字（中文排版惯例），两端对齐，行距放到 1.8 倍 */
p{margin:.35em 0;text-indent:2em;text-align:justify;text-justify:inter-ideograph;
  orphans:2;widows:2;}
/* 列表、引文、表格单元格、图注这些位置不缩进，否则会缩出诡异的一格 */
li p,blockquote p,td p,th p,dd p,dt p,figcaption p{margin:.2em 0;text-indent:0;text-align:left;}
p.fig{text-indent:0;text-align:center;margin:.9em 0 .4em;}
/* 图表注：比正文小一挡，居中不缩进（figcaption 与「图1 …」段落两种写法都覆盖） */
figcaption,p.figcap{margin:.5em 0 1em;font-size:__FSCAP__;line-height:1.6;color:#333;
  text-indent:0;text-align:center;font-weight:400;font-style:normal;break-inside:avoid;}

/* 标题：一级居中；其余与上下段落的距离取同一个值，不让标题偏向上或下 */
h1,h2,h3,h4,h5,h6{margin:1.2em 0;line-height:1.35;text-indent:0;
  break-after:avoid;page-break-after:avoid;
  font-family:"Latin Modern Roman 10","Times New Roman","SimHei","黑体",sans-serif;}
h1{font-size:1.6em;margin:0 0 1em;text-align:center;}
h2{font-size:1.3em;}
h3{font-size:1.14em;margin:0.62em 0;}
h4,h5,h6{font-size:1em;margin:0.5em 0;}

ul,ol{margin:.45em 0;padding-left:2em;}
li{margin:.18em 0;line-height:1.75;}
ul ul,ol ol,ul ol,ol ul{margin:.15em 0;}

blockquote{margin:.7em 0;padding:.05em 0 .05em 1em;border-left:3px solid #c8c8c8;color:#333;}
blockquote p{text-indent:0;}

mjx-container[display="true"]{margin:.5em 0 !important;}

table{page-break-inside:auto;font-size:.94em;line-height:1.6;}
thead{display:table-header-group;}          /* 长表格跨页时表头重复 */
th,td{padding:.4em .6em;text-align:left;vertical-align:top;}
/* 列宽按内容算好后用 fixed 布局，短列就不会被挤成「维/度」两行 */
table.autofit{table-layout:fixed;}
table.autofit th,table.autofit td{overflow-wrap:break-word;}
th{font-weight:600;background:#f3f3f3;}
tr,img,h2,h3,h4{break-inside:avoid;}

pre{break-inside:avoid;background:#f6f8fa!important;padding:.55em .7em;border-radius:6px;
  font-size:.9em;line-height:1.6;}
pre,code{white-space:pre-wrap;word-wrap:break-word;-webkit-print-color-adjust:exact;print-color-adjust:exact;}
pre,code{font-family:Consolas,"Courier New","Microsoft YaHei UI","Microsoft YaHei",monospace;}

blockquote{page-break-inside:avoid;}
img{max-width:100%;height:auto;}
hr{border:0;border-top:1px solid #d0d0d0;margin:1.6em 0;}
a{color:#1a0dab;text-decoration:none;}
"""

_PAPER_LINE_SKIP = re.compile(r"^(?:@|/\*|\*|$)")


def scope_css(css: str, scope: str) -> str:
    """给每条规则的选择器套上作用域前缀；@ 规则、注释、续行原样保留。"""
    out = []
    for raw in css.splitlines():
        line = raw.strip()
        if _PAPER_LINE_SKIP.match(line) or "{" not in line:
            out.append(raw)
            continue
        sel, body = line.split("{", 1)
        sels = [s.strip() for s in sel.split(",") if s.strip()]
        if not sels:
            out.append(raw)
            continue
        out.append(scope + " " + ("," + scope + " ").join(sels) + "{" + body)
    return "\n".join(out)


def preview_css() -> str:
    """编辑器预览的排版 CSS：与打印页同一份规则，作用域收在 #preview 里。

    字号走 CSS 变量，改下拉框不用重新渲染页面就能跟着变；图注按梯级自动小一挡。
    """
    rules = PAPER_RULES.replace("__FSCAP__", "var(--wk-fscap,9pt)")
    return scope_css(rules, "#preview")


PRINT_TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>__TITLE__</title>
<style>__CSS__</style>
<style>
@page{size:210mm 297mm;margin:20mm 18mm;}
html,body{margin:0;padding:0;background:#fff;color:#000;height:auto;}
body{font-size:__FS__pt;line-height:1.8;
  font-family:"Latin Modern Roman 10","Latin Modern Roman","LM Roman 10","CMU Serif",
    "TeX Gyre Termes","Times New Roman","SimSun","宋体",serif;}
article.markdown-body{max-width:none;width:auto;margin:0;padding:0;word-wrap:break-word;}
__PAPER__
/* 章级标题（h2）另起一页；文档开头那个 h2 例外，否则第一页只剩一个书名 */
h2{break-before:page;page-break-before:always;}
article.markdown-body>h2:first-of-type{break-before:auto;page-break-before:auto;}
</style>
__HIGHLIGHT____MATHJAX__</head>
<body><article class="markdown-body">__CONTENT__</article>
<script>
window.addEventListener('load',function(){
  var h=function(){ if(window.hljs){document.querySelectorAll('pre code').forEach(function(e){try{hljs.highlightElement(e)}catch(_){}});} else setTimeout(h,150); };
  h();
});
</script>
</body></html>"""


PRINT_PT_DEFAULT = 10.5          # 五号，中文正文的默认字号
PRINT_PT_MIN = 9.0               # 小五：图注的地板，正文不再给这个挡
PRINT_PT_MAX = 24.0
# 完整字号梯级（Word 的中文字号表）。图注按它取正文的下一挡。
_PRINT_PT_LADDER = (
    (9.0, "小五"),
    (10.5, "五号"),
    (12.0, "小四"),
    (14.0, "四号"),
    (15.0, "小三"),
    (16.0, "三号"),
    (18.0, "小二"),
)
# 正文可选挡位：小五拿来排正文太小（比脚注还小），只留给图表注，不进下拉框
_PRINT_PT_PRESETS = tuple((pt, name) for pt, name in _PRINT_PT_LADDER if pt > PRINT_PT_MIN)


def print_pt_labels() -> dict[str, str]:
    return {f"{pt:g}": f"{name} {pt:g}pt" for pt, name in _PRINT_PT_PRESETS}


def print_pt_options() -> str:
    return "".join(
        f'<option value="{pt:g}">{name} {pt:g}pt</option>' for pt, name in _PRINT_PT_PRESETS
    )


def caption_pt(value) -> float:
    """图注字号：比正文小一挡（正文五号 → 图注小五）。正文已是最小挡时不再往下掉。"""
    body = clamp_pt(value)
    smaller = [pt for pt, _name in _PRINT_PT_LADDER if pt < body - 1e-9]
    return smaller[-1] if smaller else body


def clamp_pt(value) -> float:
    try:
        pt = float(value)
    except (TypeError, ValueError):
        return PRINT_PT_DEFAULT
    if pt != pt or pt <= 0:
        return PRINT_PT_DEFAULT
    return round(max(PRINT_PT_MIN, min(PRINT_PT_MAX, pt)), 2)


_WIDE_CHAR_RE = re.compile(
    "[\u1100-\u115f\u2e80-\u303e\u3041-\u33ff\u3400-\u4dbf\u4e00-\u9fff"
    "\ua000-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]"
)
_TABLE_RE = re.compile(r"<table>(.*?)</table>", re.S | re.I)
_TABLE_ROW_RE = re.compile(r"<tr>(.*?)</tr>", re.S | re.I)
_TABLE_CELL_RE = re.compile(r"<t([hd])([^>]*)>(.*?)</t\1>", re.S | re.I)
_PAGE_TEXT_PT = 493.2          # A4 去掉左右各 18mm 后的正文宽度
_TABLE_PAD_EM = 1.2             # 单元格左右各 .6em，合起来按 1.2em 算
_TABLE_MIN_CHARS = 6.0         # 长列被压缩时至少留下的宽度（约 6 个汉字）
_TABLE_SLACK_CHARS = 0.5       # 短列多留半个字，抵消取整后差一点点就折行的情况


def _cell_units(cell_html: str) -> int:
    """按半角宽度估算：汉字算 2，西文/数字算 1。"""
    text = html.unescape(re.sub(r"<[^>]+>", "", cell_html)).strip()
    return sum(2 if _WIDE_CHAR_RE.match(ch) else 1 for ch in text)


def _spread_widths(desired: list[float], capacity: float) -> list[float]:
    """内容短于「平均份额」的列整块占满（不折行），其余列按需要量瓜分剩下的宽度。"""
    n = len(desired)
    if not n:
        return []
    fair = capacity / n
    keep = [i for i in range(n) if desired[i] + _TABLE_SLACK_CHARS <= fair]
    flex = [i for i in range(n) if i not in keep]
    widths = [0.0] * n
    for i in keep:
        widths[i] = desired[i] + _TABLE_SLACK_CHARS
    if not flex:
        total = sum(widths) or 1.0
        return [w * capacity / total for w in widths]
    used = sum(widths)
    remain = max(capacity - used, _TABLE_MIN_CHARS * len(flex))
    total = sum(desired[i] for i in flex) or 1.0
    for i in flex:
        widths[i] = remain * desired[i] / total
    return widths


def _balance_table_columns(fragment: str, pt: float = PRINT_PT_DEFAULT) -> str:
    """按各列内容量分配宽度：短列整块占满，长列才折行。合并单元格的表不猜，保持原样。"""
    char_pt = max(clamp_pt(pt) * 0.94, 6.0)
    pad_pt = _TABLE_PAD_EM * char_pt

    def fix(m):
        inner = m.group(1)
        rows = _TABLE_ROW_RE.findall(inner)
        if not rows:
            return m.group(0)
        cells = [_TABLE_CELL_RE.findall(r) for r in rows]
        if not cells or not cells[0]:
            return m.group(0)
        ncol = len(cells[0])
        if ncol < 2 or any(len(r) != ncol for r in cells):
            return m.group(0)
        if any(re.search(r"\b(?:col|row)span\s*=", attrs or "", re.I)
               for row in cells for _t, attrs, _c in row):
            return m.group(0)
        # 每列需要多少个汉字宽；至少留一个字，免得空列把比例算飞
        desired = [max(max(_cell_units(row[i][2]) for row in cells) / 2.0, 1.0)
                   for i in range(ncol)]
        capacity = max(_PAGE_TEXT_PT - ncol * pad_pt, _TABLE_MIN_CHARS * ncol) / char_pt
        widths = _spread_widths(desired, capacity)
        total = sum(w * char_pt + pad_pt for w in widths) or 1.0
        cols = "".join(
            f'<col style="width:{(w * char_pt + pad_pt) / total * 100:.1f}%">' for w in widths
        )
        return f'<table class="autofit"><colgroup>{cols}</colgroup>{inner}</table>'

    return _TABLE_RE.sub(fix, fragment)


_CAPTION_RE = re.compile(
    r"^(?:图|表|插图|Figure|Fig\.?|Table)\s*[0-9０-９一二三四五六七八九十]+"
    r"(?:\s*[-－.．—]\s*[0-9]+)?(?=\s|$|[:：、.．])",
    re.I,
)


def _decorate_figures(fragment: str) -> str:
    """给插图段落和图注打类名。放在服务端做，免得依赖页面脚本的执行时机。"""
    def add_class(tag: str, cls: str) -> str:
        if 'class="' in tag:
            return re.sub(r'class="([^"]*)"', lambda m: f'class="{m.group(1)} {cls}"', tag, count=1)
        return tag[:-1] + f' class="{cls}">'

    def repl(m):
        open_tag, inner = m.group(1), m.group(2)
        text = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        if not text and len(re.findall(r"<img\b", inner, re.I)) == 1:
            return add_class(open_tag, "fig") + inner + "</p>"
        if text and _CAPTION_RE.match(text):
            return add_class(open_tag, "figcap") + inner + "</p>"
        return m.group(0)

    return re.sub(r"(<p(?:\s[^>]*)?>)(.*?)</p>", repl, fragment, flags=re.S | re.I)


_HEADING_HR_BEFORE = re.compile(r"[ \t\r\n]*<hr\s*/?>[ \t\r\n]*(?=<h[1-6]\b)", re.I)
_HEADING_HR_AFTER = re.compile(r"(</h[1-6]>)[ \t\r\n]*<hr\s*/?>[ \t\r\n]*", re.I)
_LEADING_HR = re.compile(r"^\s*<hr\s*/?>\s*", re.I)


def _strip_heading_rules(fragment: str) -> str:
    """去掉紧挨标题的 <hr>。Markdown 里常用 --- 断章，打印出来像凭空多出一条分割线。"""
    frag = _HEADING_HR_BEFORE.sub("", fragment)
    frag = _HEADING_HR_AFTER.sub(r"\1", frag)
    return _LEADING_HR.sub("", frag)


def _print_html(path: Path, server: "MDViewServer", pt: float = PRINT_PT_DEFAULT) -> str:
    source = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    rel = server._relative(path)
    frag = _strip_heading_rules(_decorate_figures(markdown_to_fragment(source)))
    frag = _balance_table_columns(frag, pt)
    frag = _relativize(frag, server.root, rel)
    return (
        PRINT_TEMPLATE.replace("__TITLE__", html.escape(path.stem))
        .replace("__FS__", f"{clamp_pt(pt):g}")
        .replace("__PAPER__", PAPER_RULES.replace("__FSCAP__", f"{caption_pt(pt):g}pt"))
        .replace("__CSS__", BASE_CSS)
        .replace("__HIGHLIGHT__", highlight_block())
        .replace("__MATHJAX__", mathjax_block(svg=True))
        .replace("__CONTENT__", frag)
    )


def preview_block(frag: str, pt: float = PRINT_PT_DEFAULT) -> str:
    """编辑器预览块：跟打印页走同一套结构性后处理，插图/图注、表格列宽才对得上。

    引号和中英空隙在 markdown_to_fragment 里已经做过（按块做与按全文做等价，
    因为配对状态本来就只在块内有效），这里只补依赖标签结构的那些。
    """
    return _balance_table_columns(_decorate_figures(frag), pt)


_browser_cache: dict = {}

_MAC_APP_BINS = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "Chromium.app/Contents/MacOS/Chromium",
)
_LINUX_BINS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
               "microsoft-edge", "microsoft-edge-stable")


def _find_browser() -> str | None:
    if _browser_cache.get("path"):
        return _browser_cache["path"]
    cands: list[str] = []
    if os.environ.get("MDVIEW_BROWSER"):
        cands.append(os.environ["MDVIEW_BROWSER"])
    pf = os.environ.get("ProgramFiles", "C:\\Program Files")
    pfx = os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")
    for base in (pf, pfx):
        cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
        cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    for root in ("/Applications", os.path.expanduser("~/Applications")):
        for rel in _MAC_APP_BINS:
            cands.append(os.path.join(root, rel))
    for name in _LINUX_BINS:
        w = shutil.which(name)
        if w:
            cands.append(w)
    for c in cands:
        if Path(c).exists():
            _browser_cache["path"] = c
            return c
    return None


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_HTTP_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

CDP_LAUNCH_TIMEOUT = 10.0
CDP_READY_TIMEOUT = 20.0
CDP_PRINT_TIMEOUT = 60.0

_PRINT_READY_JS = """(function(){
 if(window.__mdviewReady) return 2;
 if(document.readyState!=='complete') return 0;
 if(!window.__mdviewReadyInit){ window.__mdviewReadyInit=1; window.__mdviewReady=0;
   var ps=[];
   if(window.MathJax&&MathJax.startup&&MathJax.startup.promise) ps.push(MathJax.startup.promise);
   if(document.fonts&&document.fonts.ready) ps.push(document.fonts.ready);
   (ps.length?Promise.all(ps):Promise.resolve()).then(
     function(){window.__mdviewReady=1}, function(){window.__mdviewReady=1});
   return 0; }
 return window.__mdviewReady; })()"""


class _WS:

    def __init__(self, url: str, timeout: float = 30.0):
        if not url.startswith("ws://"):
            raise RuntimeError("不是 ws:// 地址: " + url)
        hostport, _, path = url[5:].partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket 握手时连接被关闭")
            self.buf += chunk
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        lines = head.decode("utf-8", "replace").split("\r\n")
        if " 101 " not in lines[0]:
            raise RuntimeError("WebSocket 握手失败: " + lines[0])
        want = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        got = ""
        for line in lines[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "sec-websocket-accept":
                got = value.strip()
        if got != want:
            raise RuntimeError("WebSocket 握手校验失败（Sec-WebSocket-Accept 不匹配）")
        self._id = 0

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self.buf)))
            if not chunk:
                raise RuntimeError("WebSocket 连接在读取中关闭")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass

    def send(self, text: str) -> None:
        payload = text.encode("utf-8")
        head = bytearray([0x81])
        n = len(payload)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        head += mask
        self.sock.sendall(bytes(head) + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    def recv(self, timeout: float | None = None) -> str:
        if timeout is not None:
            self.sock.settimeout(timeout)
        data = b""
        while True:
            b1, b2 = self._read(2)
            fin, op = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if b2 & 0x80:
                self._read(4)
            chunk = self._read(n)
            if op == 0x9:
                self.sock.sendall(b"\x8a\x80" + os.urandom(4))
                continue
            if op == 0xA:
                continue
            if op == 0x8:
                raise RuntimeError("浏览器关闭了 WebSocket")
            if op in (0x1, 0x0):
                data += chunk
            if fin:
                return data.decode("utf-8", "replace")

    def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        self._id += 1
        mid = self._id
        msg = {"id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(json.dumps(msg))
        while True:
            reply = json.loads(self.recv(timeout))
            if reply.get("id") == mid:
                if "error" in reply:
                    raise RuntimeError(f"{method} 失败: {reply['error']}")
                return reply.get("result") or {}


def _print_url(server: "MDViewServer", path: Path, pt: float) -> str:
    return (
        f"{server.base_url}/print?path={urllib.parse.quote(server._relative(path))}"
        f"&fs={clamp_pt(pt):g}"
        f"&token={urllib.parse.quote(server.token)}"
    )


def _footer_template(pt: float) -> str:
    # 页码跟正文同字号，读起来是一体的（形如 1/10）；
    # 底部留 0.8em 空白，让页码离纸边远一点、别贴着页脚边缘
    size = f"{clamp_pt(pt):g}"
    return (
        '<div style="width:100%;margin:0;padding:0 0 0.8em 0;text-align:center;'
        "font-family:'Times New Roman',Times,serif;font-size:" + size + 'pt;color:#000">'
        '<span class="pageNumber"></span>/<span class="totalPages"></span></div>'
    )


def _cdp_print_params(pt: float) -> dict:
    return {
        "printBackground": True,
        "preferCSSPageSize": True,
        "displayHeaderFooter": True,
        "headerTemplate": "<span></span>",
        "footerTemplate": _footer_template(pt),
    }


def _atomic_write(out: Path, data: bytes) -> None:
    part = out.with_name(out.name + ".part")
    part.write_bytes(data)
    os.replace(part, out)


def _read_debug_port(userdata: Path, proc, deadline: float) -> int:
    portfile = userdata / "DevToolsActivePort"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("浏览器启动后立刻退出（远程调试端口可能被策略禁用）")
        if portfile.exists():
            try:
                first = portfile.read_text(encoding="utf-8").splitlines()[0].strip()
            except (OSError, IndexError):
                first = ""
            if first:
                return int(first)
        time.sleep(0.1)
    raise RuntimeError("等待浏览器的远程调试端口超时")


def _open_cdp_target(port: int) -> str:
    # 不带 URL 建目标：有些 Chrome 版本的 /json/new 会忽略 URL 参数，只留个 about:blank，
    # 打印出来就是一张只有页码的白纸。导航统一交给 Page.navigate。
    api = f"http://127.0.0.1:{port}/json/new"
    last = None
    for method in ("PUT", "GET"):
        try:
            req = urllib.request.Request(api, method=method)
            with _HTTP_OPENER.open(req, timeout=15) as resp:
                return json.loads(resp.read())["webSocketDebuggerUrl"]
        except Exception as exc:
            last = exc
    raise RuntimeError("无法在浏览器里开新标签页: " + repr(last))


def _kill_browser(proc) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=15)
            else:
                proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _cdp_pdf(browser: str, url: str, pt: float, note) -> bytes:
    userdata = Path(tempfile.mkdtemp(prefix="mdview-cdp-"))
    proc = None
    ws = None
    start = time.monotonic()
    try:
        note(15, "启动浏览器…")
        proc = subprocess.Popen(
            [browser, "--headless=new", "--disable-gpu", "--no-first-run",
             "--no-default-browser-check", "--remote-debugging-port=0",
             "--disable-background-timer-throttling",
             "--disable-backgrounding-occluded-windows",
             "--disable-renderer-backgrounding",
             "--user-data-dir=" + str(userdata), "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port = _read_debug_port(userdata, proc, start + CDP_LAUNCH_TIMEOUT)
        ws = _WS(_open_cdp_target(port))
        ws.call("Page.enable")
        ws.call("Runtime.enable")
        deadline = start + CDP_LAUNCH_TIMEOUT + CDP_READY_TIMEOUT
        ws.call("Page.navigate", {"url": url})
        while True:
            if time.monotonic() > deadline:
                raise RuntimeError("等待打印页打开超时")
            href = ws.call("Runtime.evaluate",
                           {"expression": "location.href", "returnByValue": True}
                           ).get("result", {}).get("value") or ""
            if "/print" in href:
                break
            time.sleep(0.2)
        note(25, "渲染公式…")
        while True:
            if time.monotonic() > deadline:
                raise RuntimeError("等待页面排版完成超时")
            got = ws.call("Runtime.evaluate",
                          {"expression": _PRINT_READY_JS, "returnByValue": True}
                          ).get("result", {}).get("value")
            if isinstance(got, int) and got > 0:
                break
            time.sleep(0.25)
        note(60, "生成 PDF…")
        res = ws.call("Page.printToPDF", _cdp_print_params(pt), timeout=CDP_PRINT_TIMEOUT)
        data = base64.b64decode(res.get("data") or "")
        if not data:
            raise RuntimeError("浏览器返回了空的 PDF")
        return data
    finally:
        if ws is not None:
            ws.close()
        _kill_browser(proc)
        shutil.rmtree(userdata, ignore_errors=True)


def _cli_pdf(browser: str, url: str, out: Path, note) -> None:
    userdata = tempfile.mkdtemp(prefix="mdview-pdf-")
    try:
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--print-to-pdf=" + str(out),
            "--no-pdf-header-footer",
            "--virtual-time-budget=15000",
            "--user-data-dir=" + userdata,
            url,
        ]
        note(30, "渲染公式…")
        res = subprocess.run(cmd, capture_output=True, timeout=90)
        if res.returncode != 0:
            note(40, "重试…")
            cmd[1] = "--headless"
            res = subprocess.run(cmd, capture_output=True, timeout=90)
        if res.returncode != 0:
            raise RuntimeError("浏览器渲染失败：" + (res.stderr.decode("utf-8", "replace") or "")[:300])
    finally:
        shutil.rmtree(userdata, ignore_errors=True)


def export_pdf(server: "MDViewServer", path: Path, progress=None,
               pt: float = PRINT_PT_DEFAULT, on_mode=None) -> str:
    reported = [0]

    def note(pct: int, text: str) -> None:
        pct = max(int(pct), reported[0])
        reported[0] = pct
        try:
            server._note()
        except Exception:
            pass
        if progress:
            try:
                progress(pct, text)
            except Exception:
                pass

    note(5, "准备…")
    browser = _find_browser()
    if not browser:
        raise RuntimeError("未找到 Edge/Chrome，无法生成 PDF（可用环境变量 MDVIEW_BROWSER 指定路径）")
    out = path.parent / (path.stem + ".pdf")
    rel = server._relative(out)
    url = _print_url(server, path, pt)
    data = None
    mode = "cli"
    if not os.environ.get("MDVIEW_NO_CDP"):
        try:
            data = _cdp_pdf(browser, url, pt, note)
            mode = "cdp"
        except Exception as exc:
            note(30, "改用命令行导出（无页码）：" + str(exc)[:120])
    if on_mode:
        try:
            on_mode(mode)
        except Exception:
            pass
    if data is not None:
        note(94, "写入…")
        _atomic_write(out, data)
    else:
        _cli_pdf(browser, url, out, note)
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError("未生成 PDF（无网络时公式/样式可能加载失败，请联网后重试）")
    note(100, "完成")
    return rel


class _QuietHTTPServer(ThreadingHTTPServer):

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


_CLIENT_TTL = 120.0   # 活页面租约。后台标签页的定时器会被浏览器压到分钟级，别设太短
_LEAVE_GRACE = 6.0    # 页面卸载后留给「后退 / 前进」回来的窗口，比心跳间隔(3s)长得多


class MDViewServer:

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.token = secrets.token_urlsafe(24)
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.last_activity = time.time()
        self.stop_requested = False
        self.exports: dict[str, dict] = {}
        self._export_lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._eol: dict[str, str] = {}
        self._ime = None
        self._clients: dict[str, float] = {}
        self._client_lock = threading.Lock()
        self._shutdown_at: float | None = None

    def new_client(self) -> str:
        """为一篇正在打开的文档发一个页面身份，并且立刻登记成「活页面」。

        文档一加载就登记，而不是等页面里的 JS 心跳：浏览器后退/前进重新取页面时
        也能一次就续上，中间没有任何「谁都还没说话」的空窗。
        """
        cid = secrets.token_urlsafe(9)
        now = time.time()
        with self._client_lock:
            self._clients[cid] = now
            self._expire_clients(now)
            self._shutdown_at = None
            self.stop_requested = False
        return cid

    def client_alive(self, cid: str = "") -> None:
        """页面发来任何请求（心跳、打开文档、保存…）都算「服务还得活着」。

        同一个服务会同时承载多篇文档：点开文档里的本地链接，是**同一个标签页换一篇
        文档**，旧页面卸载时发出的 /bye 绝不能直接关掉服务 —— 否则浏览器一后退，
        服务已经躺平，就成了「服务中断」。所以这里让任何新请求撤销待定的关闭。
        """
        now = time.time()
        with self._client_lock:
            if cid:
                self._clients[cid] = now
            self._shutdown_at = None
            self.stop_requested = False

    def client_gone(self, cid: str = "") -> None:
        """页面卸载：注销这一页；确认一个活页面都不剩，才安排关闭。"""
        now = time.time()
        with self._client_lock:
            if cid:
                self._clients.pop(cid, None)
            self._expire_clients(now)
            if self._clients:
                return
            self._shutdown_at = now + _LEAVE_GRACE
            self.stop_requested = True

    def _expire_clients(self, now: float) -> None:
        for key in [k for k, t in self._clients.items() if now - t > _CLIENT_TTL]:
            self._clients.pop(key, None)

    def should_stop(self, idle: float = 3600.0) -> bool:
        """关不关服务，看「还有没有活页面」，而不是看某一页说了什么。"""
        now = time.time()
        with self._client_lock:
            self._expire_clients(now)
            if self._clients:
                return False
            deadline = self._shutdown_at
        if deadline is not None:
            return now >= deadline
        return now - self.last_activity > idle

    def export_job(self, job: str) -> dict | None:
        with self._export_lock:
            j = self.exports.get(job)
            return dict(j) if j else None

    def export_update(self, job: str, **kw) -> None:
        with self._export_lock:
            j = self.exports.get(job)
            if j:
                j.update(kw)

    def export_start(self, job: str) -> None:
        with self._export_lock:
            self.exports[job] = {"state": "running", "progress": 0, "stage": "准备…",
                                 "pdf": None, "error": None, "mode": None, "t": time.time()}
            for k in sorted(self.exports, key=lambda k: self.exports[k]["t"])[:-8]:
                self.exports.pop(k, None)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2] if self.httpd else ("", 0)
        return f"http://{host}:{port}"

    def start(self) -> "MDViewServer":
        if self.httpd:
            return self
        handler = self._make_handler()
        self.httpd = _QuietHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="workknacks-markdown")
        self.thread.start()
        threading.Thread(target=_ensure_assets, daemon=True, name="workknacks-markdown-assets").start()
        return self

    def stop(self) -> None:
        if self._ime is not None:
            try:
                self._ime.stop()
            except Exception:
                pass
            self._ime = None
        if self.httpd:
            try:
                self.httpd.shutdown()
            finally:
                self.httpd.server_close()
        self.httpd = None

    def remember_eol(self, rel: str, raw: bytes) -> None:
        self._eol[rel] = "\r\n" if b"\r\n" in raw else "\n"

    def save_document(self, path: Path, text: str) -> None:
        rel = self._relative(path)
        eol = self._eol.get(rel)
        if eol is None:
            try:
                eol = "\r\n" if b"\r\n" in path.read_bytes() else "\n"
            except OSError:
                eol = "\n"
            self._eol[rel] = eol
        if eol != "\n":
            text = text.replace("\r\n", "\n").replace("\n", eol)
        with self._save_lock:
            _atomic_write(path, text.encode("utf-8"))

    def ensure_ime_guard(self) -> None:
        if self._ime is not None:
            return
        try:
            from src.core.ime import ImeGuard
        except Exception:
            return
        try:
            self._ime = ImeGuard().start()
        except Exception:
            self._ime = None

    def view_url(self, path: str | Path) -> str:
        self.start()
        rel = self._relative(Path(path).expanduser().resolve())
        return f"{self.base_url}/view?path={urllib.parse.quote(rel)}"

    def edit_url(self, path: str | Path) -> str:
        self.start()
        rel = self._relative(Path(path).expanduser().resolve())
        return (
            f"{self.base_url}/edit?path={urllib.parse.quote(rel)}"
            f"&token={urllib.parse.quote(self.token)}"
        )

    def open_view(self, path: str | Path) -> str:
        url = self.view_url(path)
        webbrowser.open(url)
        return url

    def open_edit(self, path: str | Path) -> str:
        url = self.edit_url(path)
        webbrowser.open(url)
        return url

    def _relative(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            raise PermissionError("文件必须位于根目录内")

    def _resolve(self, raw: str, md_only: bool = True) -> Path:
        cand = (self.root / raw).resolve()
        try:
            cand.relative_to(self.root)
        except ValueError:
            raise PermissionError("路径越界")
        if md_only and cand.suffix.lower() not in {".md", ".markdown"}:
            raise PermissionError("只允许处理 Markdown 文件")
        return cand

    def _note(self) -> None:
        self.last_activity = time.time()

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "WorkKnacksMarkdown/1.0"
            protocol_version = "HTTP/1.1"
            timeout = 65

            def log_message(self, *a) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                server.client_alive((q.get("c") or [""])[0])
                try:
                    if parsed.path == "/ping":
                        server._note()
                        self.send_response(HTTPStatus.NO_CONTENT)
                        self.end_headers()
                        return
                    if parsed.path == "/favicon.ico":
                        self.send_response(HTTPStatus.NO_CONTENT)
                        self.end_headers()
                        return
                    if parsed.path.startswith("/asset/"):
                        self._asset(parsed.path[len("/asset/"):])
                        return
                    if parsed.path == "/file":
                        p = server._resolve((q.get("path") or [""])[0], md_only=False)
                        self._file(p)
                        server._note()
                        return
                    if parsed.path == "/exportstatus":
                        token = (q.get("token") or [""])[0]
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        job = server.export_job((q.get("id") or [""])[0])
                        if job is None:
                            self._json({"state": "error", "stage": "任务不存在", "error": "任务不存在或已过期"})
                        else:
                            self._json(job)
                        server._note()
                        return
                    if parsed.path == "/print":
                        token = (q.get("token") or [""])[0]
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        p = server._resolve((q.get("path") or [""])[0])
                        self._html(_print_html(p, server, (q.get("fs") or [""])[0]))
                        server._note()
                        return
                    if parsed.path in ("/edit", "/view"):
                        p = server._resolve((q.get("path") or [""])[0])
                        self._doc(parsed.path == "/edit", p, q)
                        server._note()
                        return
                    self.send_error(HTTPStatus.NOT_FOUND)
                except (PermissionError, FileNotFoundError) as exc:
                    self.send_error(HTTPStatus.FORBIDDEN if isinstance(exc, PermissionError) else HTTPStatus.NOT_FOUND)
                except Exception as exc:
                    self._fail(exc)

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                if parsed.path == "/bye":
                    server.client_gone((q.get("c") or [""])[0])
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self.end_headers()
                    return
                try:
                    length = min(int(self.headers.get("Content-Length") or 0), 20_000_000)
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                server._note()
                server.client_alive(str(payload.get("c") or ""))
                try:
                    if parsed.path == "/render":
                        text = str(payload.get("text") or "").lstrip("\ufeff")
                        rel = str(payload.get("path") or "")
                        pt = clamp_pt(payload.get("fs"))
                        pairs = render_blocks_with_lines(text, server.root, rel)
                        have = payload.get("have")
                        if isinstance(have, list):
                            left = Counter(str(x) for x in have)
                            keys: list = []
                            lines: list = []
                            blocks: dict = {}
                            for k, h, ln in pairs:
                                keys.append(k)
                                lines.append(ln)
                                if left.get(k, 0) > 0:
                                    left[k] -= 1
                                else:
                                    blocks[k] = '<div class="blk" data-k="%s">%s</div>' % (
                                        k, preview_block(h, pt))
                            self._json({"keys": keys, "lines": lines, "blocks": blocks})
                        else:
                            self._json({"html": "\n".join(
                                preview_block(h, pt) for _k, h, _l in pairs)})
                        return
                    if parsed.path == "/save":
                        token = str(payload.get("token") or "")
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        p = server._resolve(str(payload.get("path") or ""))
                        server.save_document(p, str(payload.get("text") or ""))
                        cid = str(payload.get("c") or "")
                        if payload.get("bye"):
                            server.client_gone(cid)
                            self.send_response(HTTPStatus.NO_CONTENT)
                            self.end_headers()
                            return
                        server.client_alive(cid)
                        self._json({"ok": True})
                        return
                    if parsed.path == "/export":
                        token = str(payload.get("token") or "")
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        p = server._resolve(str(payload.get("path") or ""))
                        pt = clamp_pt(payload.get("fs"))
                        job = secrets.token_urlsafe(9)
                        server.export_start(job)

                        def run(job: str = job, p: Path = p, pt: float = pt) -> None:
                            def prog(pct: int, stage: str) -> None:
                                server.export_update(job, progress=pct, stage=stage)

                            def got_mode(mode: str) -> None:
                                server.export_update(job, mode=mode)

                            try:
                                rel = export_pdf(server, p, prog, pt, got_mode)
                                server.export_update(job, state="done", progress=100,
                                                     stage="完成", pdf=rel)
                            except Exception as exc:
                                server.export_update(job, state="error", stage="失败",
                                                     error=str(exc))

                        threading.Thread(target=run, daemon=True).start()
                        self._json({"ok": True, "job": job})
                        return
                    self.send_error(HTTPStatus.NOT_FOUND)
                except PermissionError:
                    self.send_error(HTTPStatus.FORBIDDEN)
                except Exception as exc:
                    self._fail(exc)

            def _doc(self, is_edit: bool, path: Path, q: dict) -> None:
                if is_edit:
                    token = (q.get("token") or [""])[0]
                    if not secrets.compare_digest(token, server.token):
                        self.send_error(HTTPStatus.FORBIDDEN)
                        return
                source = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
                rel = server._relative(path)
                title = html.escape(path.name)
                cid = server.new_client()
                if is_edit:
                    server.remember_eol(rel, path.read_bytes())
                    server.ensure_ime_guard()
                    body = (
                        EDITOR_TEMPLATE.replace("__TITLE__", title)
                        .replace("__CSS__", BASE_CSS)
                        .replace("__PAPER_CSS__", preview_css())
                        .replace("__HIGHLIGHT__", highlight_block())
                        .replace("__MATHJAX__", mathjax_block(typeset=False))
                        .replace("__REL__", json.dumps(rel))
                        .replace("__TOK__", json.dumps(server.token))
                        .replace("__CID__", json.dumps(cid))
                        .replace("__FSOPTS__", print_pt_options())
                        .replace("__FSLABEL__", json.dumps(print_pt_labels(), ensure_ascii=False))
                        .replace("__FSDEF__", f"{PRINT_PT_DEFAULT:g}")
                        .replace("__FSMIN__", f"{PRINT_PT_MIN:g}")
                        .replace("__FSMAX__", f"{PRINT_PT_MAX:g}")
                        .replace("__FSLADDER__", json.dumps([pt for pt, _n in _PRINT_PT_LADDER]))
                        .replace("__SRC__", json.dumps(source)).replace("__ABS_TEXT__", html.escape(str(path)))
                        .replace("__ABS_JS__", json.dumps(str(path)))
                        .replace("__EXTRA__", EXTRA_JS)
                    )
                else:
                    body = (
                        VIEW_TEMPLATE.replace("__TITLE__", title)
                        .replace("__CSS__", BASE_CSS)
                        .replace("__HIGHLIGHT__", highlight_block())
                        .replace("__MATHJAX__", mathjax_block())
                        .replace("__REL__", json.dumps(rel))
                        .replace("__CID__", json.dumps(cid))
                        .replace("__SRC__", json.dumps(source))
                    )
                self._html(body)

            def _asset(self, key: str) -> None:
                for k, name, _url, mime in _ASSETS:
                    if k == key:
                        p = assets_dir() / name
                        try:
                            data = p.read_bytes()
                        except OSError:
                            self.send_error(HTTPStatus.NOT_FOUND)
                            return
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", mime)
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                        self.end_headers()
                        self.wfile.write(data)
                        return
                self.send_error(HTTPStatus.NOT_FOUND)

            def _file(self, path: Path) -> None:
                try:
                    data = path.read_bytes()
                except OSError:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                ctype, _ = mimetypes.guess_type(path.name)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def _html(self, text: str) -> None:
                raw = text.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _json(self, data: dict, code: int = HTTPStatus.OK) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _fail(self, exc: Exception) -> None:
                try:
                    self._json({"error": str(exc)}, code=HTTPStatus.INTERNAL_SERVER_ERROR)
                except Exception:
                    try:
                        self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR)
                    except Exception:
                        pass

        return Handler


def _idle_watchdog(server: MDViewServer, idle: float) -> None:
    while True:
        time.sleep(1)
        try:
            if server.should_stop(idle):
                return
        except Exception:
            return


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="workknacks --markdown", description="WorkKnacks Markdown 实时预览编辑器")
    ap.add_argument("file", nargs="?", help="要打开的 .md 文件")
    ap.add_argument("--view", action="store_true", help="只读查看而非编辑")
    ap.add_argument("--stay", action="store_true", help="标签页关闭后进程仍挂起，Ctrl+C 退出")
    ap.add_argument("--no-open", action="store_true", help="启动服务但不弹浏览器（调试用）")
    ap.add_argument("--idle", type=float, default=3600.0,
                    help="无心跳多少秒后自动退出(默认 3600)。别调小：标签页被切到后台时"
                         "浏览器会把定时器降到每分钟一次，心跳跟不上就会误判成已关闭")
    ap.add_argument("--print-url", action="store_true", help="把打开地址打印到终端")
    ap.add_argument("--version", action="version", version=f"WorkKnacks Markdown {__version__}")
    a = ap.parse_args(argv)

    if not a.file:
        ap.print_help()
        return 2
    file_path = Path(a.file).expanduser().resolve()
    if not file_path.exists():
        print(f"[错误] 文件不存在: {file_path}", file=sys.stderr)
        return 1
    if file_path.suffix.lower() not in {".md", ".markdown"}:
        print(f"[错误] 只支持 .md / .markdown: {file_path}", file=sys.stderr)
        return 1

    server = MDViewServer(file_path.parent).start()
    url = server.view_url(file_path) if a.view else server.edit_url(file_path)
    if a.print_url or a.no_open:
        print(url)

    if a.no_open:
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    else:
        webbrowser.open(url)
        if a.stay:
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
        else:
            _idle_watchdog(server, a.idle)
    server.stop()
    return 0


def md_to_pdf(md_path: str | Path, output_path: str | Path | None = None) -> Path:
    source = Path(md_path).expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(str(source))
    target = Path(output_path).expanduser().resolve() if output_path else source.with_suffix('.pdf')
    target.parent.mkdir(parents=True, exist_ok=True)
    server = MDViewServer(source.parent).start()
    try:
        generated = source.parent / export_pdf(server, source)
    finally:
        server.stop()
    if generated != target:
        generated.replace(target)
    return target


if __name__ == "__main__":
    raise SystemExit(main())
