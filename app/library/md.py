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
import unicodedata
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter, OrderedDict
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.core.atomic_io import path_lock

__version__ = "1.0.0"
__all__ = ["main", "MDViewServer", "markdown_to_fragment", "export_pdf", "md_to_pdf", "prepare_assets", "__version__"]


HTML_ALIGN_CSS = r"""
p[align="left"],[align="left"]{text-align:left;text-indent:0;}
p[align="center"],[align="center"]{text-align:center;text-indent:0;}
p[align="right"],[align="right"]{text-align:right;text-indent:0;}
p[align="justify"],[align="justify"]{text-align:justify;text-indent:0;}
[align] p:not([align]),[align] h1:not([align]),center p:not([align]),center h1:not([align]){text-align:inherit;text-indent:0;}
"""

BASE_CSS = r""":root { color-scheme: light dark; }
html, body { max-width:none; margin:0; padding:0; }
body.editor { height:100%; overflow:hidden; }
body.view { height:100%; }
body.view article { max-width:980px; margin:0 auto; padding:42px 48px 80px; }
body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei UI",sans-serif; line-height:1.72; }


mjx-container { font-weight:400 !important; font-synthesis:none; }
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
""" + HTML_ALIGN_CSS

ASSETS_SUBDIR = "assets"

ACTIVE_DOWNLOAD_SUFFIXES = {
    ".html", ".htm", ".xhtml", ".xht", ".shtml", ".mhtml", ".mht", ".hta",
    ".js", ".mjs", ".cjs", ".css", ".xml", ".xsl", ".xslt", ".wasm", ".swf",
}
_TEXT_INLINE_SUFFIXES = {
    ".txt", ".log", ".csv", ".tsv", ".ini", ".cfg", ".conf", ".py", ".rb",
    ".sh", ".bat", ".ps1", ".c", ".h", ".cpp", ".hpp", ".java", ".go", ".rs",
    ".toml", ".yaml", ".yml", ".json", ".sql", ".tex", ".bib",
}
TEXT_EDIT_SUFFIXES = frozenset({
    ".txt", ".tex", ".srt", ".vtt", ".csv", ".json", ".bib", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".py", ".log", ".xml", ".rst",
})
_DOC_CSP = (
    "default-src 'self'; img-src 'self' data: https:; media-src 'self' https:; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "font-src 'self' data: https://cdn.jsdelivr.net; "
    "connect-src 'self' https://cdn.jsdelivr.net; frame-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'none'"
)
_MATHJAX_CDN_BASE = "https://cdn.jsdelivr.net/npm/mathjax@3/es5"
_ASSETS = (
    ("mathjax", "mathjax-tex-chtml-full.js", _MATHJAX_CDN_BASE + "/tex-chtml-full.js", "application/javascript"),
    ("mathjax_svg", "mathjax-tex-svg-full.js", _MATHJAX_CDN_BASE + "/tex-svg-full.js", "application/javascript"),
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
  tex: {
    packages: {'[+]': ['physics', 'boldsymbol']},
    macros: {bm: ['\\boldsymbol{#1}', 1]},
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


_RAW_HTML_RE = re.compile(
    r"""<!--[\s\S]*?(?:-->|$)|</?[A-Za-z][A-Za-z0-9:-]*(?=[\s/>])(?:[^<>"']|"[^"]*"|'[^']*')*>"""
)


def _protect_html_markup(text: str):
    prefix = "WKRAWTAG"
    while prefix in text:
        prefix += "X"
    stored = {}

    def stash(match):
        tokens = []
        for part in match.group().split("\n"):
            token = f"{prefix}{len(stored)}Z"
            stored[token] = part
            tokens.append(token)
        return "\n".join(tokens)

    protected = _RAW_HTML_RE.sub(stash, text)
    if not stored:
        return protected, str
    pattern = re.compile(prefix + r"\d+Z")
    return protected, lambda value: pattern.sub(lambda match: stored.get(match.group(), match.group()), value)


def _mask_code_regions(text: str) -> list:
    n = len(text)
    mask = [False] * n
    in_code = False
    fence_char, fence_len = "", 0
    off = 0
    for ln in text.split("\n"):
        end = off + len(ln)
        m = _FENCE_RE.match(ln)
        if in_code:
            for q in range(off, end):
                mask[q] = True
            if (m and m.group(1)[0] == fence_char and len(m.group(1)) >= fence_len
                    and not m.group(2).strip()):
                in_code = False
        elif m:
            in_code = True
            fence_char, fence_len = m.group(1)[0], len(m.group(1))
            for q in range(off, end):
                mask[q] = True
        off = end + 1
    i = 0
    while i < n:
        if mask[i] or text[i] != "`":
            i += 1
            continue
        j = i
        while j < n and text[j] == "`" and not mask[j]:
            j += 1
        run = j - i
        k = j
        close = -1
        while k < n:
            if mask[k] or text[k] != "`":
                k += 1
                continue
            e = k
            while e < n and text[e] == "`" and not mask[e]:
                e += 1
            if e - k == run:
                close = e
                break
            k = e
        if close < 0:
            i = j
            continue
        for q in range(i, close):
            mask[q] = True
        i = close
    return mask


def _math_spans(text: str):
    n = len(text)
    mask = _mask_code_regions(text)
    for tag in _RAW_HTML_RE.finditer(text):
        mask[tag.start():tag.end()] = [True] * len(tag.group())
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
                if text[j] == "\n":
                    break
                if text[j] == "$" and (j + 1 >= n or text[j + 1] != "$") and not _math_escaped(text, j):
                    if j + 1 < n and text[j + 1].isdigit():
                        j += 1
                        continue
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


def _needs_math(text: str) -> bool:
    return bool(_math_spans(str(text or "")))


def _protect_math_regions(text: str, original: str = ""):
    text = str(text)
    tag = "MJXMATH"
    bump = 0
    while re.search(re.escape(tag) + r"\d+Z", text + original):
        bump += 1
        tag = "MJXMATH%d" % bump
    store: dict = {}
    out: list = []
    last = 0
    for k, (s, e) in enumerate(_math_spans(text)):
        out.append(text[last:s])
        tok = "%s%dZ" % (tag, k)
        store[tok] = text[s:e]
        out.append(tok)
        last = e
    out.append(text[last:])
    return "".join(out), store, tag


def _restore_math_regions(frag: str, store: dict, tag: str = "MJXMATH") -> str:
    if not store:
        return frag
    return re.sub(
        re.escape(tag) + r"\d+Z",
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


_TABLE_HEAD_RE = re.compile(r"^[ \t]*\|?.*\|.*$")
_TABLE_SEP_RE = re.compile(r"^[ \t]*[\s:|-]*-[\s:|-]*$")


def _detach_adjacent_tables(text: str) -> str:
    lines = str(text).split("\n")
    out: list[str] = []
    fence: tuple[str, int] | None = None
    for i, ln in enumerate(lines):
        fm = _FENCE_RE.match(ln)
        if fence:
            if fm and fm.group(1)[0] == fence[0] and len(fm.group(1)) >= fence[1] and not fm.group(2).strip():
                fence = None
            out.append(ln)
            continue
        if fm:
            fence = (fm.group(1)[0], len(fm.group(1)))
            out.append(ln)
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if (
            out
            and out[-1].strip()
            and not out[-1].lstrip().startswith(("|", ">"))
            and _TABLE_HEAD_RE.match(ln)
            and "|" in nxt
            and _TABLE_SEP_RE.match(nxt)
        ):
            out.append("")
        out.append(ln)
    return "\n".join(out)


_STRIKE_RE = re.compile(r"~~(?=[^\s~])(.+?)(?<=[^\s~])~~")
_INLINE_CODE_SPLIT_RE = re.compile(r"(`+[^`\n]*`+)")


def _strikethrough(text: str) -> str:
    out: list[str] = []
    fence: tuple[str, int] | None = None
    for ln in str(text).split("\n"):
        fm = _FENCE_RE.match(ln)
        if fence:
            if fm and fm.group(1)[0] == fence[0] and len(fm.group(1)) >= fence[1] and not fm.group(2).strip():
                fence = None
            out.append(ln)
            continue
        if fm:
            fence = (fm.group(1)[0], len(fm.group(1)))
            out.append(ln)
            continue
        if re.match(r"^(?: {4}|\t)", ln):
            out.append(ln)
            continue
        parts = _INLINE_CODE_SPLIT_RE.split(ln)
        for i in range(0, len(parts), 2):
            parts[i] = _STRIKE_RE.sub(r"<del>\1</del>", parts[i])
        out.append("".join(parts))
    return "\n".join(out)


_GRID_SEP_RE = re.compile(r"^[ \t]*-{3,}(?:[ \t]+-{3,})+[ \t]*$")
_GRID_BORDER_RE = re.compile(r"^[ \t]*-{10,}[ \t]*$")
_GRID_COL_RE = re.compile(r"-{3,}")
_INLINE_MATH_SPLIT_RE = re.compile(r"(\$[^$\n]*\$)")

_DASH_RANGE_RE = re.compile(r"(?<=\d)-{2,3}(?=\d)")
_EM_DASH_RE = re.compile(r"(?<!-)-{3}(?!-)")
_EN_DASH_RE = re.compile(r"(?<!-)-{2}(?!-)")


def _smart_dashes(text: str) -> str:
    text = _DASH_RANGE_RE.sub("\u2013", text)
    text = _EM_DASH_RE.sub("\u2014", text)
    return _EN_DASH_RE.sub("\u2013", text)


def _dashes_outside_math(text: str) -> str:
    parts = _INLINE_MATH_SPLIT_RE.split(text)
    for i in range(0, len(parts), 2):
        parts[i] = _smart_dashes(parts[i])
    return "".join(parts)


def _char_cells(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def _slice_cells(row: str, spans) -> list[str]:
    cum = [0]
    for ch in row:
        cum.append(cum[-1] + _char_cells(ch))

    def cut(width: int) -> int:
        lo, hi = 0, len(row)
        while lo < hi:
            mid = (lo + hi) // 2
            if cum[mid] < width:
                lo = mid + 1
            else:
                hi = mid
        return lo

    return [row[cut(a):cut(b)].strip() for a, b in spans]


def _pipe_cell(cell: str) -> str:
    parts = _INLINE_MATH_SPLIT_RE.split(_dashes_outside_math(cell))
    for i in range(0, len(parts), 2):
        parts[i] = parts[i].replace("|", r"\|")
    return "".join(parts).strip()


def _pipe_table(rows: list[list[str]]) -> str:
    n = len(rows[0])
    body = []
    for r in rows:
        cells = [_pipe_cell(c) for c in (r + [""] * n)[:n]]
        body.append("| " + " | ".join(cells) + " |")
    rule = "|" + "|".join([" --- "] * n) + "|"
    return "\n".join([body[0], rule] + body[1:])


def _fence_mask(lines: list[str]) -> list[bool]:
    mask = [False] * len(lines)
    fence: tuple[str, int] | None = None
    for i, ln in enumerate(lines):
        m = _FENCE_RE.match(ln)
        if fence:
            mask[i] = True
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence = None
            continue
        if m:
            fence = (m.group(1)[0], len(m.group(1)))
            mask[i] = True
    return mask


def _grid_tables(text: str) -> str:
    lines = str(text).split("\n")
    fenced = _fence_mask(lines)
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if fenced[i] or not _GRID_SEP_RE.match(ln) or not out:
            out.append(ln)
            i += 1
            continue
        header = out[-1]
        spans = [(m.start(), m.end()) for m in _GRID_COL_RE.finditer(ln)]
        indent = len(header) - len(header.lstrip())
        if len(spans) < 2 or not header.strip() or not 0 < indent < 4:
            out.append(ln)
            i += 1
            continue
        bordered = len(out) >= 2 and bool(_GRID_BORDER_RE.match(out[-2].rstrip()))
        rows = [_slice_cells(header, spans)]
        j = i + 1
        while j < len(lines):
            cur = lines[j]
            if bordered and _GRID_BORDER_RE.match(cur.rstrip()):
                j += 1
                break
            if not bordered and (not cur.strip() or _GRID_BORDER_RE.match(cur.rstrip())):
                break
            if cur.strip():
                cells = _slice_cells(cur, spans)
                if not cells[0] and rows:
                    rows[-1] = [a or b for a, b in zip(rows[-1], cells)]
                else:
                    rows.append(cells)
            j += 1
        out.pop()
        if bordered and out and _GRID_BORDER_RE.match(out[-1].rstrip()):
            out.pop()
        out.extend(["", _pipe_table(rows), ""])
        i = j
    return "\n".join(out)


_TRAIL_BREAK_RE = re.compile(r"(?<!\\)\\[ \t]*$")


def _hard_breaks(text: str) -> str:
    lines = str(text).split("\n")
    fenced = _fence_mask(lines)
    out: list[str] = []
    for i, ln in enumerate(lines):
        if (not fenced[i] and not re.match(r"^(?: {4}|\t)", ln)
                and _TRAIL_BREAK_RE.search(ln)):
            ln = _TRAIL_BREAK_RE.sub("<br>", ln)
        out.append(ln)
    return "\n".join(out)


def _body_dashes(text: str) -> str:
    lines = str(text).split("\n")
    fenced = _fence_mask(lines)
    out = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if (fenced[i] or not s or set(s) == {"-"} or s.startswith("|")
                or re.match(r"^(?: {4}|\t)", ln)):
            out.append(ln)
            continue
        parts = _INLINE_CODE_SPLIT_RE.split(ln)
        for k in range(0, len(parts), 2):
            parts[k] = _dashes_outside_math(parts[k])
        out.append("".join(parts))
    return "\n".join(out)


_ESCAPED_DISPLAY_OPEN_RE = re.compile(r"^([ \t]*)\\\\\[")
_ESCAPED_DISPLAY_CLOSE_RE = re.compile(r"\\\\\]")
_ESCAPED_INLINE_MATH_RE = re.compile(r"\\\\\((.+?)\\\\\)")
_ESCAPED_STRONG_RE = re.compile(r"\\\*\\\*(?=\S)(.+?)(?<=\S)\\\*\\\*")

_MATH_UNESCAPE_CHARS = "_[]()*"


def _math_unescape(inner: str) -> str:
    out: list[str] = []
    i, n = 0, len(inner)
    while i < n:
        c = inner[i]
        if c == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt == "\\" or nxt in _MATH_UNESCAPE_CHARS:
                out.append(nxt)
                i += 2
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _one_line_inline(text: str, fn) -> str:
    parts = _INLINE_CODE_SPLIT_RE.split(text)
    for k in range(0, len(parts), 2):
        parts[k] = fn(parts[k])
    return "".join(parts)


def _escaped_math(text: str) -> str:
    lines = str(text).split("\n")
    fenced = _fence_mask(lines)
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if fenced[i]:
            out.append(ln)
            i += 1
            continue
        mo = _ESCAPED_DISPLAY_OPEN_RE.match(ln)
        if not mo:
            out.append(_one_line_inline(
                ln, lambda s: _ESCAPED_INLINE_MATH_RE.sub(
                    lambda m: "\\(" + _math_unescape(m.group(1)) + "\\)", s)))
            i += 1
            continue
        head = mo.group(1)
        body = [ln[mo.end():]]
        j = i
        while not _ESCAPED_DISPLAY_CLOSE_RE.search(body[-1]) and j + 1 < len(lines):
            j += 1
            body.append(lines[j])
        blob = "\n".join(body)
        mc = _ESCAPED_DISPLAY_CLOSE_RE.search(blob)
        if not mc:
            out.append(ln)
            i += 1
            continue
        inner = blob[:mc.start()].strip("\n")
        tail = blob[mc.end():].strip()
        out.append(head + "\\[\n" + _math_unescape(inner) + "\n" + head + "\\]"
                   + ((" " + tail) if tail else ""))
        i = j + 1
    return "\n".join(out)


def _escaped_emphasis(text: str) -> str:
    lines = str(text).split("\n")
    fenced = _fence_mask(lines)
    out: list[str] = []
    for i, ln in enumerate(lines):
        if fenced[i]:
            out.append(ln)
            continue
        out.append(_one_line_inline(ln, lambda s: _ESCAPED_STRONG_RE.sub(r"**\1**", s)))
    return "\n".join(out)


_FAVICON_REF_RE = re.compile(
    r"!?\[[^\]\n]{0,40}\]\(\s*<?https?://[^)\n]{0,300}?favicon[^)\n]{0,300}?>?\s*\)", re.I)


def _drop_favicons(text: str) -> str:
    lines = str(text).split("\n")
    fenced = _fence_mask(lines)
    out: list[str] = []
    for i, ln in enumerate(lines):
        if fenced[i] or "favicon" not in ln.lower():
            out.append(ln)
            continue
        new = _FAVICON_REF_RE.sub("", ln)
        out.append(new if new.strip() else "")
    return "\n".join(out)


_QUOTE_OPEN_AFTER = "（(【[「『“‘"
_QUOTE_CLOSE_BEFORE = "，。、；：？！）)】]」』”’,.;:!?…—"
_BLOCK_END = re.compile(
    r"</(?:p|li|td|th|dd|dt|div|blockquote|figcaption|h[1-6]|tr|table|ul|ol|pre)\s*>", re.I
)


_QUOTE_SKIP_TAG_RE = re.compile(r"<(?:code|pre|kbd|samp|script|style)\b", re.I)
_QUOTE_SKIP_END_RE = re.compile(r"</(?:code|pre|kbd|samp|script|style)\s*>", re.I)
_QUOTE_BREAK_RE = re.compile(r"<(?:br|hr)\b[^>]*>", re.I)


def _pair_quotes(text: str, opening: bool, prev_ctx: str = "",
                 next_ctx: str = "") -> tuple[str, bool]:
    chars = list(text)
    for i, ch in enumerate(chars):
        if ch != '"':
            continue
        prev = text[i - 1] if i else prev_ctx
        nxt = text[i + 1] if i + 1 < len(text) else next_ctx
        if prev and prev in _QUOTE_OPEN_AFTER:
            is_open = True
        elif nxt and nxt in _QUOTE_CLOSE_BEFORE:
            is_open = False
        elif not prev or prev.isspace():
            is_open = True
        elif not nxt or nxt.isspace():
            is_open = False
        else:
            is_open = opening
        chars[i] = '<span class="cq">“</span>' if is_open else '<span class="cq">”</span>'
        opening = not is_open
    return "".join(chars), opening


def _smart_quotes(fragment: str) -> str:
    parts = re.split(r"(<[^>]*>)", fragment)
    n = len(parts)
    kinds: list = []
    depth = 0
    for part in parts:
        if part.startswith("<"):
            low = part.lower()
            if _QUOTE_SKIP_TAG_RE.match(low):
                depth += 1
                kinds.append("skip")
            elif _QUOTE_SKIP_END_RE.match(low):
                depth = max(0, depth - 1)
                kinds.append("skip")
            elif _BLOCK_END.match(part) or _QUOTE_BREAK_RE.match(low):
                kinds.append("block")
            else:
                kinds.append("tag")
        else:
            kinds.append("skip" if depth else "text")
    prev_ctx: list = [""] * n
    cur = ""
    for i, kind in enumerate(kinds):
        prev_ctx[i] = cur
        if kind == "block":
            cur = ""
        elif kind == "text" and parts[i]:
            cur = parts[i][-1]
    next_ctx: list = [""] * n
    cur = ""
    for i in range(n - 1, -1, -1):
        next_ctx[i] = cur
        kind = kinds[i]
        if kind == "block":
            cur = ""
        elif kind == "text" and parts[i]:
            cur = parts[i][0]
    opening = True
    for i, part in enumerate(parts):
        kind = kinds[i]
        if kind == "block":
            opening = True
            continue
        if kind != "text" or ('"' not in part and "'" not in part):
            continue
        parts[i], opening = _pair_quotes(part, opening, prev_ctx[i], next_ctx[i])
        parts[i] = re.sub(r"(?<=[A-Za-z])'(?=[A-Za-z])", "’", parts[i])
    return "".join(parts)


_CJK_RANGE = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_CHAR = re.compile(f"[{_CJK_RANGE}]")
_LATIN_CHAR = re.compile(r"[A-Za-z]")
_CJK_LATIN_GAP = "\u2009"


_CJK_WIDE_RANGE = _CJK_RANGE + "\u3000-\u303f\uff00-\uffef\u2018\u2019\u201c\u201d"
_CJK_WIDE_CHAR = re.compile(f"[{_CJK_WIDE_RANGE}]")
_CJK_SOFT_BREAK_RE = re.compile(f"(?<=[{_CJK_WIDE_RANGE}])\\n(?=[{_CJK_WIDE_RANGE}])")
_INLINE_TAG_RE = re.compile(
    r"</?(?:strong|b|em|i|del|s|span|a|sub|sup|mark|small|u)\b[^>]*>", re.I)


def _cjk_soft_breaks(fragment: str) -> str:
    parts = re.split(r"(<[^>]*>)", fragment)
    depth = 0
    for i, part in enumerate(parts):
        if part.startswith("<"):
            low = part.lower()
            if re.match(r"<(?:code|pre|kbd|samp|script|style)\b", low):
                depth += 1
            elif re.match(r"</(?:code|pre|kbd|samp|script|style)\s*>", low):
                depth = max(0, depth - 1)
            continue
        if depth or not part:
            continue
        part = _CJK_SOFT_BREAK_RE.sub("", part)
        if part.endswith("\n") and len(part) > 1 and _CJK_WIDE_CHAR.match(part[-2]):
            for k in range(i + 1, len(parts)):
                nxt = parts[k]
                if not nxt:
                    continue
                if nxt.startswith("<"):
                    if _INLINE_TAG_RE.fullmatch(nxt):
                        continue
                    break
                if _CJK_WIDE_CHAR.match(nxt[0]):
                    part = part[:-1]
                break
        parts[i] = part
    return "".join(parts)


def _add_cjk_latin_gap(fragment: str) -> str:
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
                prev = ""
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


def _compat_block(text: str) -> str:
    text = _drop_favicons(text)
    text = _grid_tables(text)
    text = _escaped_math(text)
    return _escaped_emphasis(text)


def _compat_inline(text: str) -> str:
    return _strikethrough(_body_dashes(_hard_breaks(text)))


def markdown_to_fragment(text: str) -> str:
    text = str(text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    protected, restore_html = _protect_html_markup(text)
    toks, store, math_tag = _protect_math_regions(_compat_block(protected), text)
    toks = _normalize_atx_headings(toks)
    toks = _detach_adjacent_tables(toks)
    toks = restore_html(_compat_inline(toks))
    try:
        import markdown
        frag = markdown.markdown(
            toks, extensions=["extra", "fenced_code", "tables", "sane_lists"], output_format="html5"
        )
    except Exception:
        frag = _md_fallback(toks)
    frag = sanitize_html_fragment(frag)
    frag = _task_lists(frag)
    frag = _strip_heading_bold(frag)
    frag = _stat_headings(frag)
    frag = _smart_quotes(frag)
    frag = _cjk_soft_breaks(frag)
    frag = _add_cjk_latin_gap(frag)
    return _restore_math_regions(frag, {key: restore_html(value) for key, value in store.items()}, math_tag)


_HTML_ALLOWED_TAGS = {
    "a", "abbr", "article", "aside", "b", "big", "blockquote", "br", "caption", "center",
    "cite", "code", "col", "colgroup", "dd", "del", "details", "dfn", "div",
    "dl", "dt", "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5",
    "h6", "hr", "i", "img", "ins", "kbd", "li", "mark", "ol", "p", "pre",
    "q", "s", "samp", "section", "small", "span", "strong", "sub", "summary",
    "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "u", "ul",
    "var", "wbr",
}
_HTML_VOID_TAGS = {"area", "base", "br", "col", "embed", "frame", "hr", "img", "input",
                   "link", "meta", "param", "source", "track", "wbr"}
_HTML_DROP_CONTENT = {
    "applet", "audio", "base", "button", "canvas", "embed", "form", "frame",
    "frameset", "iframe", "input", "link", "math", "meta", "noscript",
    "object", "option", "plaintext", "script", "select", "style", "svg",
    "template", "textarea", "title", "video", "xmp",
}
_HTML_GLOBAL_ATTRS = {"class", "id", "title", "lang", "dir"}
_HTML_ALIGN_TAGS = {"caption", "div", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5", "h6", "p", "td", "th"}
_HTML_ALIGN_VALUES = {"left", "center", "right", "justify"}
_HTML_TAG_ATTRS = {
    "a": {"href", "name", "rel", "target"},
    "img": {"src", "alt", "width", "height"},
    "ol": {"start", "reversed", "type"},
    "col": {"span", "width"},
    "colgroup": {"span"},
    "td": {"colspan", "rowspan", "align", "valign"},
    "th": {"colspan", "rowspan", "align", "valign", "scope"},
    "table": {"summary"},
    "del": {"cite", "datetime"},
    "ins": {"cite", "datetime"},
}
_HTML_SAFE_SCHEMES = ("http", "https", "mailto", "tel")
_HTML_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.\-]*):")
_HTML_DATA_IMAGE_RE = re.compile(r"^data:image/(?:png|gif|jpe?g|webp|avif|bmp);", re.I)
_HTML_URL_STRIP_RE = re.compile(r"[\x00-\x20\x7f-\x9f]")


def _html_url_allowed(value: str, tag: str, attr: str) -> bool:
    compact = _HTML_URL_STRIP_RE.sub("", html.unescape(str(value or ""))).lower()
    m = _HTML_SCHEME_RE.match(compact)
    if not m:
        return True
    scheme = m.group(1)
    if scheme in _HTML_SAFE_SCHEMES:
        return True
    if scheme == "data" and tag == "img" and attr == "src":
        return bool(_HTML_DATA_IMAGE_RE.match(compact))
    return False


class _HTMLSanitizer(HTMLParser):

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._stack: list[str] = []
        self._skip: list[str] = []

    def _attrs_html(self, tag: str, attrs) -> str:
        allowed = _HTML_GLOBAL_ATTRS | _HTML_TAG_ATTRS.get(tag, set())
        if tag in _HTML_ALIGN_TAGS:
            allowed.add("align")
        seen: set[str] = set()
        parts: list[str] = []
        for name, value in attrs:
            name = str(name or "").lower()
            value = "" if value is None else str(value)
            if not name or name in seen or name not in allowed or name.startswith("on"):
                continue
            if name in ("href", "src") and not _html_url_allowed(value, tag, name):
                continue
            if name == "align":
                value = value.strip().lower()
                if value not in _HTML_ALIGN_VALUES:
                    continue
            if name in ("width", "height") and not re.fullmatch(r"\d{1,5}%?", value.strip()):
                continue
            seen.add(name)
            parts.append(f' {name}="{html.escape(value, quote=True)}"')
        return "".join(parts)

    def handle_starttag(self, tag, attrs):
        tag = str(tag or "").lower()
        if self._skip:
            if tag in _HTML_DROP_CONTENT and tag not in _HTML_VOID_TAGS:
                self._skip.append(tag)
            return
        if tag in _HTML_DROP_CONTENT:
            if tag not in _HTML_VOID_TAGS:
                self._skip.append(tag)
            return
        if tag not in _HTML_ALLOWED_TAGS:
            return
        self._out.append(f"<{tag}{self._attrs_html(tag, attrs)}>")
        if tag not in _HTML_VOID_TAGS:
            self._stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        tag = str(tag or "").lower()
        if tag in _HTML_DROP_CONTENT or tag not in _HTML_ALLOWED_TAGS:
            return
        self._out.append(f"<{tag}{self._attrs_html(tag, attrs)}>")
        if tag not in _HTML_VOID_TAGS:
            self._out.append(f"</{tag}>")

    def handle_endtag(self, tag):
        tag = str(tag or "").lower()
        if self._skip:
            if tag in self._skip:
                while self._skip:
                    if self._skip.pop() == tag:
                        break
            return
        if tag not in _HTML_ALLOWED_TAGS or tag in _HTML_VOID_TAGS or tag not in self._stack:
            return
        while self._stack:
            top = self._stack.pop()
            self._out.append(f"</{top}>")
            if top == tag:
                break

    def handle_data(self, data):
        if self._skip:
            return
        self._out.append(html.escape(data, quote=False))

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")

    def handle_comment(self, data):
        return

    def handle_decl(self, decl):
        return

    def handle_pi(self, data):
        return

    def unknown_decl(self, data):
        return

    def result(self) -> str:
        while self._stack:
            self._out.append(f"</{self._stack.pop()}>")
        return "".join(self._out)


def sanitize_html_fragment(fragment: str) -> str:
    parser = _HTMLSanitizer()
    raw = str(fragment or "")
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        return html.escape(raw)
    return parser.result()


_JS_CTX_ESCAPE = str.maketrans({
    "<": "\\u003c", ">": "\\u003e", "&": "\\u0026",
    "\u2028": "\\u2028", "\u2029": "\\u2029",
})


def _js_json(value) -> str:
    return json.dumps(value, ensure_ascii=False).translate(_JS_CTX_ESCAPE)


def _fill_template(template: str, **values: str) -> str:
    return re.sub(r"__([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*)__", lambda match: values.get(match[1], match[0]), template)


_ANCHOR_TAG_RE = re.compile(r"<a\b[^>]*>", re.I)
_TARGET_ATTR_RE = re.compile(r'\btarget="[^"]*"', re.I)
_REL_ATTR_RE = re.compile(r'\brel="([^"]*)"', re.I)


def _open_links_in_new_tab(fragment: str) -> str:
    def repl(match) -> str:
        tag = match.group(0)
        href = re.search(r'\bhref="([^"]*)"', tag, re.I)
        if not href:
            return tag
        url = href.group(1).strip()
        if not url or url.startswith("#"):
            return tag
        if url.lower().startswith(("mailto:", "tel:", "javascript:")):
            return tag
        extra = ""
        target = _TARGET_ATTR_RE.search(tag)
        if target and '_blank' not in target.group(0).lower():
            return tag
        if not target:
            extra += ' target="_blank"'
        rel = _REL_ATTR_RE.search(tag)
        if rel:
            if "noopener" not in rel.group(1).lower():
                tag = tag[:rel.start()] + f'rel="{rel.group(1)} noopener"' + tag[rel.end():]
        else:
            extra += ' rel="noopener"'
        if extra:
            tag = tag[:-1].rstrip() + extra + ">"
        return tag

    return _ANCHOR_TAG_RE.sub(repl, fragment)


def _relativize(fragment: str, root: Path, file_rel: str) -> str:
    dir_pos = file_rel.rsplit("/", 1)[0] if "/" in file_rel else "."

    def repl(m) -> str:
        attr, raw_url = m.group(1), m.group(2)
        if not raw_url:
            return m.group(0)
        url = html.unescape(raw_url)
        if url.startswith(("#", "//")):
            return m.group(0)
        compact = _HTML_URL_STRIP_RE.sub("", url).lower()
        scheme = _HTML_SCHEME_RE.match(compact)
        if scheme:
            name = scheme.group(1)
            safe = name in _HTML_SAFE_SCHEMES
            if name == "data" and attr == "src":
                safe = bool(_HTML_DATA_IMAGE_RE.match(compact))
            if not safe:
                return f'{attr}=""'
            return m.group(0)
        if url.startswith(("/view?", "/edit?", "/file?")):
            return m.group(0)
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return m.group(0)
        path = urllib.parse.unquote(parts.path)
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
            route = "/file?" + urllib.parse.urlencode({"path": rel})
        elif low.endswith((".md", ".markdown")):
            route = "/view?" + urllib.parse.urlencode({"path": rel})
        else:
            route = "/file?" + urllib.parse.urlencode({"path": rel})
        if parts.query:
            route += "&" + parts.query
        if parts.fragment:
            route += "#" + parts.fragment
        return f'{attr}="{route}"'

    return _open_links_in_new_tab(re.sub(r'\b(src|href)="([^"]*)"', repl, fragment))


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
_HTML_OPEN_RE = re.compile(r"^[ \t]*<([a-zA-Z][a-zA-Z0-9]*)(?=[ \t/>]|$)")
_HTML_TAG_NAME_RE = re.compile(r"<(/?)([a-z][a-z0-9:-]*)", re.I)
_MATH_ENVS = ("equation", "align", "alignat", "gather", "multline", "eqnarray",
              "flalign", "displaymath")
_ENV_OPEN_RE = re.compile(r"^[ \t]{0,3}\\begin\{(%s)(\*?)\}" % "|".join(_MATH_ENVS))
_DISPLAY_MATH_OPEN = re.compile(
    r"^[ \t]{0,3}(?:\$\$|\\\[|\\begin\{(?:%s)\*?\})" % "|".join(_MATH_ENVS))


def _is_math_state(state) -> bool:
    return state is not None and state[0] in ("math", "env")


def _html_depth(tag: str, line: str, depth: int) -> int:
    for token in _RAW_HTML_RE.finditer(line):
        name = _HTML_TAG_NAME_RE.match(token.group())
        if name is None or name.group(2).lower() != tag:
            continue
        if name.group(1):
            depth = max(0, depth - 1)
        elif not token.group().endswith("/>"):
            depth += 1
    return depth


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
        if kind == "env":
            return None if ("\\end{%s}" % state[1]) in ln else state
        if kind == "html":
            depth = _html_depth(state[1], ln, state[2])
            return ("html", state[1], depth) if depth else None
        if kind == "comment":
            return None if "-->" in ln else state
        return state

    m = _FENCE_RE.match(ln)
    if m:
        return ("fence", m.group(1)[0], len(m.group(1)))
    if ln.lstrip().startswith("<!--") and "-->" not in ln:
        return ("comment",)
    mo = _HTML_OPEN_RE.match(ln)
    if mo:
        tag = mo.group(1).lower()
        if tag in _BLOCK_TAGS:
            if _RAW_HTML_RE.match(ln, mo.start(1) - 1) is None:
                return ("html", tag, 1)
            depth = _html_depth(tag, ln, 0)
            return ("html", tag, depth) if depth else None
    mo = _ENV_OPEN_RE.match(ln)
    if mo and ("\\end{%s%s}" % (mo.group(1), mo.group(2))) not in ln:
        return ("env", mo.group(1) + mo.group(2))
    d = _advance_math(None, _RAW_HTML_RE.sub("", ln))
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
            before = state
            state = _next_state(state, ln)
            disp = _is_math_state(state)
            if before is None and disp and i > start and _DISPLAY_MATH_OPEN.match(ln):
                ranges.append([start, i])
                start = i
            elif _is_math_state(before) and not disp:
                ranges.append([start, i + 1])
                start = None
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


_P_OPEN_RE = re.compile(r"<p(\s[^>]*)?>")
_P_CLASS_RE = re.compile(r'class="([^"]*)"')


def block_is_continuation(lines: list, start: int) -> bool:
    return start > 0 and bool(lines[start - 1].strip())


def _add_block_class(frag: str, cls: str, last: bool = False) -> str:
    hits = list(_P_OPEN_RE.finditer(frag))
    if not hits:
        return frag
    m = hits[-1] if last else hits[0]
    attrs = m.group(1) or ""
    cm = _P_CLASS_RE.search(attrs)
    if cm:
        attrs = attrs[:cm.start()] + 'class="%s %s"' % (cm.group(1), cls) + attrs[cm.end():]
    else:
        attrs = ' class="%s"%s' % (cls, attrs)
    return frag[:m.start()] + "<p%s>" % attrs + frag[m.end():]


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


def _source_fragments(text: str, root: Path, rel: str) -> list:
    if not _GLOBAL_DEF_RE.search(text):
        return [[line, _decorate_figures(fragment)]
                for _key, fragment, line in render_blocks_with_lines(text, root, rel) if fragment]
    lines, ranges = block_ranges(text)
    definitions = "\n".join(line for line in lines if _GLOBAL_DEF_RE.match(line))
    blocks = []
    for start, end in ranges:
        if _GLOBAL_DEF_RE.match(lines[start]):
            continue
        source = "\n".join(lines[start:end]) + "\n\n" + definitions
        fragment = _decorate_figures(markdown_to_fragment(source))
        if fragment:
            blocks.append([start, _relativize(fragment, root, rel)])
    return blocks


_SOURCE_LOCATIONS_JS = r'''
function sourceLocations(article,source){
  const tpl=document.createElement('template');
  function signature(el){
    if(!el)return '';
    const walker=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);
    let text='', node;
    while(text.length<320&&(node=walker.nextNode())){
      if(!node.parentElement.closest('.footnote-ref'))text+=node.nodeValue;
    }
    text=text.normalize('NFKC').replace(/[\s\u200b]+/g,' ').trim().slice(0,160);
    if(text)return el.tagName+' '+text;
    const img=el.matches('img')?el:el.querySelector('img');
    return img?'IMG '+img.getAttribute('src'):'';
  }
  const nodes=Array.from(article.querySelectorAll('h1,h2,h3,h4,h5,h6,p,pre,ul,ol,dl,blockquote,table,figure,figcaption,img,div'));
  const matches=new Map();
  nodes.forEach(function(el,i){
    const key=signature(el);
    if(!key)return;
    if(!matches.has(key)) matches.set(key,{indices:[],offset:0});
    matches.get(key).indices.push(i);
  });
  const found=[];
  let cursor=0;
  for(const [line,block] of source){
    tpl.innerHTML=block;
    for(const el of tpl.content.children){
      const match=matches.get(signature(el));
      if(!match)continue;
      while(match.offset<match.indices.length&&match.indices[match.offset]<cursor)match.offset++;
      if(match.offset===match.indices.length)continue;
      const hit=match.indices[match.offset++];
      found.push([line,nodes[hit]]);
      cursor=hit+1;
      break;
    }
  }
  return found;
}
'''


EXTRA_JS = _SOURCE_LOCATIONS_JS + r'''const _sty=document.createElement('style');
_sty.textContent='.toolbar{position:relative}.savedbar{position:absolute;right:14px;top:calc(100% + 8px);padding:5px 12px;border-radius:8px;background:#2f9e5f;color:#fff;font-size:13px;opacity:0;transform:translateY(-4px);transition:opacity .16s,transform .16s;pointer-events:none;z-index:55}.savedbar.bad{background:#c0392b}.savedbar.on{opacity:1;transform:none}.jumpfl{outline:2px solid rgba(74,144,226,.9);outline-offset:3px;border-radius:4px}';
document.head.appendChild(_sty);
const _savedMsg=document.createElement('span');
_savedMsg.className='savedbar'; _savedMsg.setAttribute('aria-hidden','true'); document.body.appendChild(_savedMsg);
let _savedT=null;
function showSaved(txt,bad){ _savedMsg.textContent=txt; _savedMsg.classList.toggle('bad',!!bad); _savedMsg.classList.add('on'); clearTimeout(_savedT); _savedT=setTimeout(function(){ _savedMsg.classList.remove('on'); },1500); }


let _editSeq=0, _savedSeq=0;


let _baseRev=REV, _conflict=false, _conflictRev=null;
const _dirSty=document.createElement('style');
_dirSty.textContent='.dirsav{display:inline-flex;align-items:center;gap:6px;font:12px/1.2 ui-sans-serif,system-ui,sans-serif;padding:4px 10px;border-radius:999px;background:rgba(127,127,127,.13);margin-right:4px;user-select:none}.dirsav::before{content:"";width:8px;height:8px;border-radius:50%;flex:none;transition:background .2s}.dirsav.clean{opacity:.75}.dirsav.clean::before{background:#2f9e5f}.dirsav.unsaved{opacity:1;font-weight:600}.dirsav.unsaved::before{background:#e6a700}';
document.head.appendChild(_dirSty);
const _dir=document.createElement('span');
_dir.className='dirsav clean'; _dir.textContent='已保存'; _dir.title='无改动';
pathEl.parentNode.insertBefore(_dir,pathEl);
let _dirtyNow=false;
function _warnUnsaved(event){ event.preventDefault(); event.returnValue=''; }
function _setDirty(b){
  b=!!b;
  if(b===_dirtyNow) return;
  _dirtyNow=b;
  _dir.classList.toggle('unsaved',b); _dir.classList.toggle('clean',!b);
  _dir.textContent=b?'未保存':'已保存';
  _dir.title=b?'未保存 · Ctrl+S':'无改动';
  if(b)window.addEventListener('beforeunload',_warnUnsaved);
  else window.removeEventListener('beforeunload',_warnUnsaved);
}
source.addEventListener('input',function(){
  _editSeq++; _setDirty(true); pdfRel=null; pdfMeta=null;
  if(inPdfView()) leavePdf();
  scheduleSave();
});
const previewPane=document.getElementById('previewPane');
const pdfPages=document.getElementById('pdfPages');
const pdfPosition=document.createElement('i');
pdfPosition.className='pdf-position';
pdfPosition.setAttribute('aria-hidden','true');
let _flashT=null, _flashed=null, _previewTarget=null, _previewLocations=[];
let _pdfJob=null, _pdfTarget=null, _pdfAnchors=[];
previewPane.tabIndex=0;


previewPane.addEventListener('click',function(e){
  const a=e.target&&e.target.closest?e.target.closest('a[href]'):null;
  if(!a) return;
  const href=a.getAttribute('href')||'';
  if(!href||href.charAt(0)==='#') return;
  if(a.target!=='_blank') return;
  if(_editSeq===_savedSeq) return;
  e.preventDefault();
  const go=function(){ window.open(a.href,'_blank','noopener'); };
  (async function(){
    let ok=false;
    try{ ok=await flushSave(); }catch(_){ ok=false; }
    if(!ok){
      await new Promise(function(r){ setTimeout(r,400); });
      try{ await flushSave(); }catch(_){ }
    }
    go();
  })();
});
previewPane.addEventListener('pointerdown',function(e){
  _previewTarget=e.target.closest('[data-l]');
  const sheet=e.target.closest('.pdf-sheet');
  if(sheet){
    const rect=sheet.getBoundingClientRect();
    _pdfTarget={sheet:sheet, offset:(e.clientY-rect.top)/rect.height};
  }
});
function flash(el){
  if(_flashed) _flashed.classList.remove('jumpfl');
  clearTimeout(_flashT);
  _flashed=el;
  el.classList.add('jumpfl');
  _flashT=setTimeout(function(){ el.classList.remove('jumpfl'); _flashed=null; },900);
}


const _applyBlocksRaw=_applyBlocks;
_applyBlocks=function(d){
  const made=_applyBlocksRaw(d);
  for(const el of _previewLocations)el.removeAttribute('data-l');
  _previewLocations=[];
  const lines=(d&&d.lines)||[];
  const kids=preview.children;
  for(let i=0;i<kids.length;i++){
    const el=kids[i];
    if(!el.getAttribute) continue;
    const v=lines[i];
    if(v==null){ if(el.hasAttribute('data-l')) el.removeAttribute('data-l'); }
    else if(el.getAttribute('data-l')!==String(v)) el.setAttribute('data-l',String(v));
  }
  if(Array.isArray(d.locations)){
    for(const [line,el] of sourceLocations(preview,d.locations)){
      el.setAttribute('data-l',String(line));
      _previewLocations.push(el);
    }
  }
  return made;
};
function caretLine(){ return srcLines(source.value.slice(0,source.selectionStart)).length-1; }
function scrollToPreview(el){
  const top=el.getBoundingClientRect().top-previewPane.getBoundingClientRect().top;
  previewPane.scrollTop+=top-previewPane.clientHeight*0.10;
}
function showPdfPages(meta){
  if(_pdfJob===meta.job)return;
  _pdfJob=meta.job; _pdfTarget=null; _pdfAnchors=[];
  const fragment=document.createDocumentFragment();
  meta.pages.forEach(function(page,index){
    const sheet=document.createElement('div');
    sheet.className='pdf-sheet';
    sheet.style.aspectRatio=page.width+'/'+page.height;
    sheet.dataset.page=String(index);
    sheet.anchors=page.anchors.map(function(pair){
      return {sheet:sheet,offset:pair[0],line:pair[1]};
    });
    _pdfAnchors.push(...sheet.anchors);
    const img=document.createElement('img');
    img.alt='第 '+(index+1)+' 页';
    img.loading='lazy';
    img.draggable=false;
    img.src='/pdfpage?'+new URLSearchParams({id:meta.job,page:String(index),token:TOK});
    img.addEventListener('error',function(){ toast('PDF 页面无法读取，请重新导出'); });
    sheet.appendChild(img);
    fragment.appendChild(sheet);
  });
  pdfPages.replaceChildren(fragment);
  _pdfAnchors.sort(function(a,b){ return a.line-b.line; });
}
function highlightPdf(target,scroll){
  const rect=target.sheet.getBoundingClientRect();
  const offset=Math.max(0,Math.min(1,target.offset));
  pdfPosition.style.top=(offset*100)+'%';
  target.sheet.appendChild(pdfPosition);
  if(scroll){
    const top=rect.top+offset*rect.height-previewPane.getBoundingClientRect().top;
    previewPane.scrollTop+=top-previewPane.clientHeight*0.10;
    previewPane.focus({preventScroll:true});
  }
  flash(pdfPosition);
}
function pdfTarget(){
  const pane=previewPane.getBoundingClientRect();
  if(_pdfTarget&&_pdfTarget.sheet.parentNode===pdfPages){
    const rect=_pdfTarget.sheet.getBoundingClientRect();
    const y=rect.top+_pdfTarget.offset*rect.height;
    if(y>=pane.top&&y<=pane.bottom)return _pdfTarget;
  }
  for(const sheet of pdfPages.children){
    const rect=sheet.getBoundingClientRect();
    if(rect.bottom>pane.top&&rect.top<pane.bottom){
      return {sheet:sheet,offset:Math.max(0,(pane.top-rect.top)/rect.height)};
    }
  }
  return null;
}
function pdfAnchorAt(target){
  for(let sheet=target.sheet;sheet;sheet=sheet.previousElementSibling){
    const limit=sheet===target.sheet?target.offset:1;
    for(let i=sheet.anchors.length-1;i>=0;i--){
      if(sheet.anchors[i].offset<=limit)return sheet.anchors[i];
    }
  }
  return _pdfAnchors[0];
}


function blockLine(el){
  if(!el||!el.getAttribute) return -1;
  const v=el.getAttribute('data-l');
  if(v==null) return -1;
  const n=parseInt(v,10);
  return isNaN(n)?-1:n;
}
function blockAtLine(line){
  const kids=_previewLocations.length?_previewLocations:preview.children;
  let hit=null, first=null;
  for(let i=0;i<kids.length;i++){
    const l=blockLine(kids[i]);
    if(l<0||!kids[i].getClientRects().length) continue;
    if(!first) first=kids[i];
    if(l<=line) hit=kids[i]; else break;
  }
  return hit||first;
}
function previewTarget(){
  const pane=previewPane.getBoundingClientRect();
  if(_previewTarget&&preview.contains(_previewTarget)){
    const clicked=_previewTarget.getBoundingClientRect();
    if(clicked.height&&clicked.bottom>pane.top&&clicked.top<pane.bottom) return _previewTarget;
  }
  const blocks=_previewLocations.length?_previewLocations:preview.children;
  for(const el of blocks){
    const rect=el.getBoundingClientRect();
    if(blockLine(el)>=0&&rect.height&&rect.bottom>pane.top&&rect.top<pane.bottom) return el;
  }
  return null;
}
async function jumpToPrev(){
  if(body.classList.contains('show-pdf-pages')){
    const line=caretLine();
    let target=_pdfAnchors[0];
    for(const anchor of _pdfAnchors){
      if(anchor.line>line)break;
      if(anchor.line>target.line) target=anchor;
    }
    if(!target){ toast('这份 PDF 没有可定位的内容'); return; }
    showSplit();
    _pdfTarget=target;
    highlightPdf(target,true);
    return;
  }
  clearView();
  if(renderedSource!==source.value){ clearTimeout(rT); await renderPreview(); }
  if(renderedSource!==source.value){ toast('预览尚未更新，请稍后重试'); return; }
  const el=blockAtLine(caretLine());
  if(!el){ toast('没有可定位的预览内容'); return; }
  _previewTarget=el;
  scrollToPreview(el);
  previewPane.focus({preventScroll:true});
  flash(el);
}
function jumpToSrc(){
  if(body.classList.contains('show-pdf-pages')){
    const hit=pdfTarget();
    const target=hit&&pdfAnchorAt(hit);
    if(!target){ toast('这个 PDF 位置没有对应的源码'); return; }
    showSplit();
    jumpToSourceLine(target.line);
    highlightPdf(hit,false);
    return;
  }
  const el=previewTarget();
  if(!el){ toast('请先在预览中点击要定位的段落'); return; }
  clearView();
  jumpToSourceLine(blockLine(el));
  flash(el);
}
function jumpToSourceLine(line){
  source.focus({preventScroll:true});
  const parts=srcLines(source.value);
  const g=Math.max(0,Math.min(line<0?0:line,parts.length-1));
  let off=0; for(let k=0;k<g;k++) off+=parts[k].length+1;
  source.setSelectionRange(off,off);

  const top=(typeof mmLineOffset==='function')?mmLineOffset(g):-1;
  source.scrollTop = top>=0 ? Math.max(0,top+16-6)
                            : Math.max(0,(g/Math.max(1,parts.length))*(source.scrollHeight-source.clientHeight));
}
let _decoGen=0, _dTimer=null;
function clearDeco(){ _decoGen++; if(_dTimer){clearTimeout(_dTimer);_dTimer=null;} }
function scheduleDecorate(){ _decoGen++; if(_dTimer){clearTimeout(_dTimer);}


  const n=(_pendingDeco&&_pendingDeco.length)||0;
  const d=n>40?400:(_decoExact?0:120);
  _dTimer=setTimeout(function(){ _chunkDeco(_decoGen); },d); }
function _mathBlocks(){
  const out=[], kids=preview.children;
  for(let i=0;i<kids.length;i++){
    const t=kids[i].textContent||'';
    if(t.indexOf('$')>=0||t.indexOf('\\(')>=0||t.indexOf('\\[')>=0||t.indexOf('\\begin')>=0) out.push(kids[i]);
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
function jumpTo(which){
  if(which==='src') jumpToSrc();
  else jumpToPrev().catch(function(){ toast('定位失败，请重试'); });
}
const mdhl=document.getElementById('mdhl');
const mdhlCode=mdhl?mdhl.firstElementChild:null;
const hlBtn=document.getElementById('hlBtn');
const _hlSty=document.createElement('style');
_hlSty.textContent=[
'.srcwrap{position:relative;flex:0 0 var(--src,30%);min-width:70px;box-sizing:border-box;border-right:1px solid #9995;overflow:hidden}',
'#source{position:absolute;left:0;top:0;width:100%;height:100%;box-sizing:border-box;border:0;border-right:0;padding:16px 18px 16px 66px;font:14px/1.6 "Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace;white-space:pre;tab-size:8;outline:none;background:transparent;color:inherit;overflow:auto;z-index:1}',


'.mdhl{position:absolute;inset:0;margin:0;padding:16px 18px 16px 66px;padding-right:calc(18px + var(--sbw,0px));border:0;box-sizing:border-box;overflow:hidden;font:14px/1.6 "Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace;white-space:pre;tab-size:8;background:transparent;color:inherit;pointer-events:none;z-index:0}',
'.mdhl code{display:block;margin:0;padding:0;font:inherit;white-space:pre;tab-size:8;background:none;color:inherit;border:0;border-radius:0;counter-reset:mmln 0}',

'.mdhl .mml{position:relative;min-height:var(--mmlh,22.4px);min-height:1lh;white-space:pre}',
'.mdhl .mml::before{counter-increment:mmln;content:counter(mmln);position:absolute;left:calc(-1 * var(--gutl,66px));box-sizing:border-box;width:var(--gutw,48px);text-align:right;padding-right:4px;border-right:1px solid rgba(127,127,127,.16);color:var(--gutfg,rgba(128,128,128,.78));font:inherit;line-height:inherit;pointer-events:none;user-select:none}',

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
  mmSync();
  mmPatch();
  mmSync();
}

function mmSchedule(){
  if(MM_TIMER)clearTimeout(MM_TIMER);
  const n=MM_LINES.length;
  if(n<=MM_SMALL){ mmRefresh(); return; }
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
  mmRefresh();
}
if(mdhl&&mdhlCode&&hlBtn){

  wrapBtn=document.createElement('button');
  wrapBtn.type='button'; wrapBtn.className='tb'; wrapBtn.id='wrapBtn';
  wrapBtn.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M3 12h13a3 3 0 0 1 0 6h-5"/><path d="M13 15l-2 3 2 3"/><path d="M3 18h4"/></svg>';
  hlBtn.parentNode.insertBefore(wrapBtn,hlBtn);
  wrapBtn.addEventListener('click',function(){ mmWrap(!body.classList.contains('wrap')); });

  hlBtn.addEventListener('click',function(){ mmSet(!MM_ON); });
  source.addEventListener('input',mmSchedule);
  source.addEventListener('scroll',function(){
    if(MM_RAFP)return;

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
  mmWrap(_wr);
  (function waitHljs(n){
    if(window.hljs){ mmRefresh(); return; }
    if(n<60)setTimeout(function(){ waitHljs(n+1); },120);
  })(0);
}

let PDFPT=FSDEF;
function ptLabel(v){
  const k=String(parseFloat(v));
  try{ if(typeof FSLABEL!=='undefined'&&FSLABEL[k]) return FSLABEL[k]; }catch(_){}
  return k+'pt';
}

function paperCap(pt){
  let cap=FSMIN;
  try{ for(let i=0;i<FSLADDER.length;i++){ const v=FSLADDER[i]; if(v<pt-1e-9)cap=v; } }catch(_){}
  return cap<pt?cap:pt;
}

function setPaperFs(pt){
  if(!preview)return;
  window.__wkFs=pt;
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


  try{
    const v=parseFloat(localStorage.getItem('mdview.pdfpt'));
    if(v>=FSMIN&&v<=FSMAX&&FSLABEL[String(v)])PDFPT=v;
  }catch(_){}


  setPaperFs(PDFPT);
  if(PDFPT!==FSDEF) renderPreview(true);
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
    renderPreview(true);
    toast('字号 '+ptLabel(PDFPT));
    pdfRel=null;
    if(inPdfView()){ exportPdf(); }
  });
  setPaperFs(PDFPT);
})();


(function(){
  const pane=document.getElementById('previewPane');
  if(!pane||!preview)return;
  let lastZ=0, rafFit=0;
  function fit(){
    try{
      const w=pane.clientWidth-32, page=794;
      if(w<=0)return;
      const z=Math.max(0.25,Math.min(1,Math.round(w/page*100)/100));
      if(z===lastZ)return;
      lastZ=z;
      preview.style.zoom=z;
    }catch(_){}
  }

  function fitSoon(){
    if(rafFit)return;
    rafFit=requestAnimationFrame(function(){ rafFit=0; fit(); });
  }

  window.addEventListener('resize',fitSoon);
  const pv=document.getElementById('prevBtn');
  if(pv)pv.addEventListener('click',function(){ setTimeout(fit,30); });
  setTimeout(function(){ fit(); },0);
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

    busy=true; pct=0;
    paint('准备…',0); pg.classList.add('on');
    const startSeq=_editSeq;
    let rev0=_baseRev;
    try{
      let saved=false;
      try{ saved=await saveNow(); }catch(_){ saved=false; }
      if(!saved){
        stop();
        toast(_conflict ? '文件冲突，已取消导出' : '保存失败，已取消导出（PDF 必须基于已保存的版本）');
        return;
      }
      if(_editSeq!==startSeq){ stop(); toast('内容已变更，请重新导出'); return; }
      rev0=_baseRev;
      let jid=null;
      try{
        const resp=await fetch('/export',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({path:REL,token:TOK,fs:PDFPT,base:rev0,sync:true})});
        const data=await resp.json().catch(function(){return{};});
        if(resp.status===409){ stop(); toast('文件已被其他窗口修改，已取消导出'); return; }
        if(!resp.ok){ stop(); toast((data&&data.error)||'导出失败'); return; }
        jid=data&&data.job;
        if(!jid){ stop(); toast((data&&data.error)||'导出失败'); return; }
      }catch(_){ stop(); toast('导出失败'); return; }
      timer=setInterval(function(){ pct=pct+(92-pct)*0.045; paint(null,pct); },220);
      let out=null, err='', stale=false, pages=null;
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
        if(s.state==='done'){ out=s.pdf||''; stale=!!s.stale; pages=s.pages; break; }
        if(s.state==='error'){ err=s.error||'导出失败'; break; }
      }
      if(timer){ clearInterval(timer); timer=null; }
      if(out){

        if(stale || _editSeq!==startSeq || _baseRev!==rev0){
          stop(); pdfRel=null;
          toast('导出期间文档已变更，这份 PDF 已作废，请重新导出');
          return;
        }
        paint('完成',100);
        await new Promise(function(z){ setTimeout(z,300); });
        stop(); pdfRel=out; pdfMeta=Array.isArray(pages)?{job:jid,pages:pages}:null;
        await showPdf(out);
      }else{
        stop(); toast(err||'导出超时');
      }
    }catch(_){
      stop(); toast('导出失败');
    }
  };
})();


const _AS_IDLE = 2500, _AS_MAX = 20000;
let _asTimer = null, _asBusy = false, _asFirst = 0, _composing = false;

function _postSave(text, seq, base){
  return fetch('/save', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({path:REL, text:text, token:TOK, c:CID, base:base, seq:seq})})
    .then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(d){
        const rev=(d && typeof d.rev==='number')?d.rev:null;
        return {ok:!!r.ok, conflict:r.status===409, rev:rev, status:r.status};
      });
    })
    .catch(function(){ return {ok:false, conflict:false, rev:null, status:0}; });
}

async function flushSave(force){
  if(_asTimer){ clearTimeout(_asTimer); _asTimer = null; }
  _asFirst = 0;
  if(_editSeq === _savedSeq){ _setDirty(false); _clearOffline(); return true; }
  if(_asBusy) return false;
  if(_composing) return false;
  if(_conflict && !force) return false;
  const seq = _editSeq, snapshot = source.value;
  const base = force ? _conflictRev : _baseRev;
  if(base === null) return false;
  _asBusy = true;
  let ok = false;
  try{
    let res = await _postSave(snapshot, seq, base);

    if(!res.ok && !res.conflict && (res.status===0 || res.status>=500)){
      await new Promise(function(z){ setTimeout(z, 400); });
      res = await _postSave(snapshot, seq, base);
    }
    ok = res.ok && res.rev !== null;
    if(ok){
      _baseRev = res.rev;
      _conflictRev = null;
      if(seq > _savedSeq) _savedSeq = seq;
      _setDirty(_editSeq !== _savedSeq);
      _saveDown = false; _connDown = false; _conflict = false;
      _renderOffBar();
    }else if(res.conflict){
      _conflictRev = res.rev;
      _conflict = true;
      _setDirty(true);
      _showConflict();
    }else{
      _setDirty(true);
      _saveDown = true;
      if(res.status === 0) _connDown = true;
      _renderOffBar();
    }
  }finally{
    _asBusy = false;

    if(ok && _editSeq !== _savedSeq) scheduleSave();
  }
  return ok;
}

function scheduleSave(){
  if(_editSeq === _savedSeq) return;
  if(_conflict) return;
  if(!_asFirst) _asFirst = Date.now();
  if(Date.now() - _asFirst >= _AS_MAX){ flushSave(); return; }
  if(_asTimer) clearTimeout(_asTimer);
  _asTimer = setTimeout(flushSave, _AS_IDLE);
}

async function manualSave(){

  for(let i=0; i<20 && _asBusy; i++) await new Promise(function(z){ setTimeout(z, 50); });
  const force=_conflict;
  if(force && !window.confirm('文件已有更新。确定用当前编辑内容替换磁盘版本？')) return;
  const ok = await flushSave(force);
  showSaved(ok ? '已保存' : (_conflict ? '冲突：旧内容未覆盖' : '保存失败'), !ok);
}

saveNow = flushSave;
source.addEventListener('compositionstart', function(){ _composing = true; });
source.addEventListener('compositionend', function(){ _composing = false; scheduleSave(); });

let _offBar = null, _offTxt = null, _pingFails = 0;
let _connDown = false, _saveDown = false;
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
function _renderOffBar(){
  if(!_offBar && !_connDown && !_saveDown && !_conflict) return;
  _ensureOffBar();
  let msg = '';
  if(_conflict){
    msg = '⚠ 文件已有更新，当前编辑尚未保存。可先下载副本，或按 Ctrl+S 确认替换磁盘版本。';
  }else if(_saveDown){
    msg = '⚠ 保存失败：最近的改动没有写进磁盘。先点右侧存一份副本，稍后按 Ctrl+S 重试；这条提示只会在真正保存成功后消失。';
  }else if(_connDown){
    msg = '⚠ 与本地编辑服务的连接已断开，改动没有写进磁盘。先点右侧存一份副本，再重新打开这个 .md';
  }
  _offTxt.textContent = msg;
  if(msg) _offBar.classList.add('on'); else _offBar.classList.remove('on');
}
function _showOffline(){ _connDown = true; _renderOffBar(); }
function _showConflict(){ _conflict = true; _renderOffBar(); }
function _clearOffline(){ _connDown = false; _renderOffBar(); }


window.__wkPing = async function(){
  try{
    const r = await fetch('/ping?c=' + encodeURIComponent(CID), {cache:'no-store'});
    if(!r.ok) throw new Error('ping');
    const back = _pingFails >= 2;
    _pingFails = 0;
    _clearOffline();
    if(!_conflict && _editSeq !== _savedSeq && (back || _saveDown)) flushSave();
  }catch(_){
    _pingFails++;
    if(_pingFails >= 2) _showOffline();
  }
};


window.__wkLeave = function(e){
  if(e && e.persisted) return;
  clearTimeout(_asTimer); _asTimer = null;
  if(_editSeq !== _savedSeq && !_conflict && !_composing){
    const body = JSON.stringify({path:REL, text:source.value, token:TOK, c:CID, base:_baseRev, seq:_editSeq, bye:true});
    let sent = false;
    if(navigator.sendBeacon){
      try{ sent = navigator.sendBeacon('/save', new Blob([body], {type:'application/json'})); }catch(_){ sent = false; }
    }

    if(!sent){
      try{ fetch('/save', {method:'POST', headers:{'Content-Type':'application/json'}, body:body, keepalive:true}).catch(function(){}); }catch(_){}
    }
  }else if(navigator.sendBeacon){
    navigator.sendBeacon('/bye?c=' + encodeURIComponent(CID));
  }else{
    try{ fetch('/bye?c=' + encodeURIComponent(CID), {keepalive:true}).catch(function(){}); }catch(_){}
  }
};


document.addEventListener('visibilitychange', function(){
  if(document.hidden && _editSeq !== _savedSeq) flushSave();
});
window.addEventListener('blur', function(){ if(_editSeq !== _savedSeq) flushSave(); });


window.addEventListener('pageshow', function(e){
  if(e && e.persisted && window.__wkPing) window.__wkPing();
});
if(window.__wkPing) window.__wkPing();
'''


EDITOR_TEMPLATE = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>编辑 · __TITLE__</title>
<style>__CSS__</style>
<style>__PAPER_CSS__</style>
<style>
body.editor{height:100%;overflow:hidden;}
.toolbar{height:44px;display:flex;align-items:center;gap:6px;padding:0 8px;border-bottom:1px solid #9995;user-select:none;}
.tb{appearance:none;background:transparent;border:0;color:inherit;cursor:pointer;padding:6px;border-radius:7px;line-height:0;display:inline-flex;align-items:center;gap:6px;transition:background .16s ease,color .16s ease,transform .1s ease;}
.tb:hover{background:rgba(127,127,127,.16);}
.tb:active{transform:scale(.9);}
.tb svg{width:18px;height:18px;display:block;pointer-events:none;}
.vsep{width:1px;height:20px;background:#9995;margin:0 4px;}
.spacer{flex:1;}
.path{font:12px/1.4 Consolas,"Cascadia Code",ui-monospace,monospace;opacity:.9;cursor:copy;padding:5px 8px;border-radius:7px;max-width:58vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;transition:background .16s ease,color .16s ease;}
.path:hover{background:rgba(127,127,127,.14);}
.path.copied{background:#4a90e2;color:#fff;}
.grid{display:flex;height:calc(100vh - 44px);}
#source{flex:0 0 var(--src,30%);min-width:70px;resize:none;box-sizing:border-box;border:0;border-right:1px solid #9995;padding:16px 18px;font:14px/1.6 "Cascadia Code",Consolas,"Microsoft YaHei UI","Microsoft YaHei",monospace;outline:none;background:transparent;color:inherit;white-space:pre;overflow:auto;}
.splitter{flex:0 0 7px;cursor:col-resize;position:relative;}
.splitter::after{content:'';position:absolute;top:0;bottom:0;left:2px;right:2px;border-radius:3px;background:#9993;transition:background .15s;}
.splitter:hover::after,.splitter.active::after{background:#4a90e2;}
.preview{flex:1 1 auto;min-width:0;overflow:auto;padding:14px 16px 36px;background:rgba(127,127,127,.13);}
#preview{box-sizing:border-box;width:210mm;min-height:297mm;margin:0 auto;padding:20mm 18mm;background:#fff;color:#000;font-size:var(--wk-fs,10.5pt);line-height:1.8;box-shadow:0 1px 2px rgba(0,0,0,.10),0 10px 30px rgba(0,0,0,.14);}
#preview .blk{margin:0;}
body.src-max .splitter,body.src-max .preview{display:none;}
body.prev-max .splitter{display:none;}
body.prev-max .preview{flex:1 1 auto;}
#backBtn{display:none;}
body.src-max #backBtn,body.prev-max #backBtn,body.show-pdf #backBtn{display:inline-flex;}
body.show-pdf #srcBtn,body.show-pdf #prevBtn{display:none;}
#pdfFrame{width:100%;height:calc(100vh - 44px);border:0;display:none;background:#fff;}
body.show-pdf .grid{display:none;}
body.show-pdf #pdfFrame{display:block;}
body.show-pdf-pages #preview{display:none;}
body.show-pdf-pages #backBtn,body.show-pdf-pages #openPdf{display:inline-flex;}
#pdfPages,#openPdf{display:none;}
body.show-pdf-pages #pdfPages{display:block;}
#openPdf{align-items:center;color:inherit;text-decoration:none;font-size:13px;padding:0 8px;}
.pdf-sheet{position:relative;width:min(100%,794px);margin:0 auto 18px;background:white;box-shadow:0 8px 24px #0003;}
.pdf-sheet img{display:block;width:100%;height:100%;pointer-events:none;}
.pdf-position{display:none;position:absolute;left:7%;width:86%;height:14px;pointer-events:none;background:#4a90e22b;}
.pdf-position.jumpfl{display:block;}
.toast{position:fixed;right:16px;bottom:14px;padding:8px 14px;border-radius:8px;background:#202020;color:#fff;font-size:13px;opacity:0;transform:translateY(6px);transition:opacity .18s ease,transform .18s ease;pointer-events:none;z-index:60;max-width:70vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.toast.on{opacity:.95;transform:none;}
</style>
__HIGHLIGHT____MATHJAX__</head>
<body class="editor">
<div class="toolbar">
<button id="backBtn" class="tb" type="button" title="返回"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5"/><path d="M12 19l-7-7 7-7"/></svg></button>
<button id="srcBtn" class="tb" type="button" title="编辑全屏"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><rect x="5" y="6" width="6.5" height="12" rx="1" fill="currentColor" stroke="none"/><path d="M14.5 9.5 17.5 12l-3 2.5"/></svg></button>
<button id="prevBtn" class="tb" type="button" title="预览全屏"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><rect x="12.5" y="6" width="6.5" height="12" rx="1" fill="currentColor" stroke="none"/><path d="M9.5 9.5 6.5 12l3 2.5"/></svg></button>
<select id="fsSel" class="fssel" title="PDF 正文字号">__FSOPTS__</select>
<button id="printBtn" class="tb" type="button" title="导出 PDF · Ctrl+P"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9V3h12v6"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="7"/></svg></button>
<a id="openPdf" class="tb" target="_blank" rel="noopener" title="在浏览器中打开 PDF">打开 PDF</a>
<button id="hlBtn" class="tb" type="button" title="源码高亮"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15.5 3.5 20.5 8.5 9 20H4v-5z"/><path d="M3 21h18"/></svg></button>
<span class="vsep"></span><span class="spacer"></span>
<span class="path" id="path" title="路径">__ABS_TEXT__</span>
<button id="copyBtn" class="tb" type="button" title="复制路径"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button>
<span id="toast" class="toast"></span>
</div>
<div class="grid">
<div class="srcwrap" id="srcwrap"><pre class="mdhl" id="mdhl" aria-hidden="true"><code></code></pre><textarea id="source" spellcheck="false" wrap="off" placeholder="Markdown…"></textarea></div>
<div class="splitter" id="splitter" title="拖动调整比例"></div>
<div class="preview" id="previewPane"><article id="preview"></article><div id="pdfPages" aria-label="PDF"></div></div>
</div>
<iframe id="pdfFrame" title="PDF"></iframe>
<script>
const REL=__REL__; const TOK=__TOK__; const SRC=__SRC__; const ABS=__ABS_JS__; const CID=__CID__; const REV=__REV__; const FSLABEL=__FSLABEL__; const FSDEF=__FSDEF__, FSMIN=__FSMIN__, FSMAX=__FSMAX__, FSLADDER=__FSLADDER__;
const body=document.body;
const grid=document.querySelector('.grid');
const source=document.getElementById('source');
const preview=document.getElementById('preview');
const splitter=document.getElementById('splitter');
const pathEl=document.getElementById('path');
const backBtn=document.getElementById('backBtn');
const srcBtn=document.getElementById('srcBtn');
const prevBtn=document.getElementById('prevBtn');
const printBtn=document.getElementById('printBtn');
const pdfFrame=document.getElementById('pdfFrame');
const toastEl=document.getElementById('toast');
const copyBtn=document.getElementById('copyBtn');
source.value=SRC;

let rT=null, saveNow=null, renderedSource=null;
let _pendingDeco=[], _decoExact=false, _decoSeq=0, _needHeal=false, _decoTyping=false;
function needsDeco(){const t=source.value;return /\$|\\\(|\\\[|\$\$|\\begin/.test(t)||/```/.test(t);}
async function renderPreview(force){
  const seq=++_decoSeq, text=source.value;
  let have=[];
  if(!force){for(let i=0;i<preview.children.length;i++){const k=preview.children[i].getAttribute('data-k');if(k)have.push(k);}}
  let d=null;
  try{
    const r=await fetch('/render',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:text,path:REL,have:have,fs:(window.__wkFs||FSDEF)})});
    d=await r.json();
  }catch(_){ return; }
  if(seq!==_decoSeq) return;
  if(text!==source.value) return;
  _decoGen++;
  while(_decoTyping){ await new Promise(function(r){ setTimeout(r,10); }); }
  if(seq!==_decoSeq) return;
  if(text!==source.value) return;
  if(d&&d.keys){ const made=_applyBlocks(d); for(let i=0;i<made.length;i++)_pendingDeco.push(made[i]); _decoExact=true; }
  else return;
  if(_needHeal){ _needHeal=false; preview.innerHTML=''; return renderPreview(true); }
  renderedSource=text;
  if(!_pendingDeco.length) _decoExact=false;
  if(_pendingDeco.length) scheduleDecorate();
  else if(needsDeco()) scheduleDecorate();
  else clearDeco();
}
function _applyBlocks(d){
  const keys=d.keys, blocks=d.blocks||{}, old=preview.children, n=old.length, m=keys.length;
  let p=0;
  while(p<n&&p<m&&old[p].getAttribute('data-k')===keys[p])p++;
  let s=0;
  while(s<n-p&&s<m-p&&old[n-1-s].getAttribute('data-k')===keys[m-1-s])s++;
  const pool=new Map();
  for(let i=p;i<n-s;i++){
    const k=old[i].getAttribute('data-k');
    let a=pool.get(k); if(!a){a=[];pool.set(k,a);}
    a.push(old[i]);
  }
  const made=[], tpl=document.createElement('div');
  let ref=preview.children[p]||null;
  for(let j=p;j<m-s;j++){
    const k=keys[j];
    let node=null, a=pool.get(k);
    if(a&&a.length)node=a.pop();
    if(!node){
      tpl.innerHTML=blocks[k]||'';
      node=tpl.firstElementChild;
      if(!node){node=document.createElement('div');node.className='blk';node.setAttribute('data-k',k);_needHeal=true;}
      made.push(node);
    }
    preview.insertBefore(node,ref);
    ref=node.nextSibling;
  }
  pool.forEach(function(a){for(let i=0;i<a.length;i++){if(a[i].parentNode===preview)preview.removeChild(a[i]);}});
  return made;
}
function onInput(){
  if(rT)clearTimeout(rT); rT=setTimeout(renderPreview,90);
}
source.addEventListener('input',onInput);
document.addEventListener('keydown',function(e){
  var m=(e.ctrlKey||e.metaKey);
  if(m&&!e.altKey&&!e.shiftKey&&(e.key==='w'||e.key==='W')){
    if(window.parent&&window.parent!==window){
      e.preventDefault();
      try{window.parent.postMessage({type:'workknacks:close-pane'},'*');}catch(_){}
    }
    return;
  }
  if(m&&!e.altKey&&e.key==='s'){e.preventDefault(); manualSave();}
  else if(m&&!e.altKey&&e.key==='p'){e.preventDefault(); togglePdf();}
  else if(e.altKey&&(m||e.shiftKey)&&!e.isComposing&&(e.key==='ArrowLeft'||e.key==='ArrowRight')){
    e.preventDefault();
    if(!e.repeat) jumpTo(e.key==='ArrowLeft'?'src':'prev');
  }
});

let dragging=false;
splitter.addEventListener('pointerdown',function(e){dragging=true;splitter.classList.add('active');try{splitter.setPointerCapture(e.pointerId);}catch(_){} e.preventDefault();});
splitter.addEventListener('pointermove',function(e){
  if(!dragging)return; const r=grid.getBoundingClientRect(); if(r.width<=0)return;
  let pct=((e.clientX-r.left)/r.width)*100; pct=Math.min(90,Math.max(10,pct));
  grid.style.setProperty('--src',pct+'%');
});
function endDrag(){dragging=false;splitter.classList.remove('active');}
splitter.addEventListener('pointerup',endDrag);
splitter.addEventListener('pointercancel',endDrag);

function updateTitles(){
  srcBtn.title=body.classList.contains('src-max')?'还原':'编辑全屏 · Ctrl+Alt+← 定位源码';
  prevBtn.title=body.classList.contains('prev-max')?'还原':'预览全屏 · Ctrl+Alt+→ 定位预览';
}
function showSplit(){ body.classList.remove('src-max','prev-max'); updateTitles(); }
function inPdfView(){ return body.classList.contains('show-pdf-pages')||body.classList.contains('show-pdf'); }
function clearView(){ body.classList.remove('show-pdf','show-pdf-pages'); showSplit(); }
function toggleSrc(){ if(body.classList.contains('show-pdf')){leavePdf();return;} const on=!body.classList.contains('src-max'); showSplit(); if(on)body.classList.add('src-max'); updateTitles(); }
function togglePrev(){ if(body.classList.contains('show-pdf')){leavePdf();return;} const on=!body.classList.contains('prev-max'); showSplit(); if(on)body.classList.add('prev-max'); updateTitles(); }
srcBtn.addEventListener('click',toggleSrc);
prevBtn.addEventListener('click',togglePrev);
backBtn.addEventListener('click',function(){ if(inPdfView()){leavePdf();} else clearView(); });

let histPushed=false, pdfRel=null, exportPdf=null, pdfMeta=null;
async function showPdf(relPdf){
  clearView();
  const file='/file?path='+encodeURIComponent(relPdf);
  if(pdfMeta&&pdfMeta.pages.length){
    showPdfPages(pdfMeta);
    document.getElementById('openPdf').href=file;
    body.classList.add('show-pdf-pages');
  }else{
    body.classList.add('show-pdf');
    pdfFrame.src=file+'#toolbar=1&navpanes=0&view=FitH';
  }
  if(!histPushed){try{history.pushState({v:'pdf'},'');}catch(_){} histPushed=true;}
  toast(relPdf.split('/').pop());
}
function backToMd(){ body.classList.remove('show-pdf','show-pdf-pages'); histPushed=false; }
function leavePdf(){ if(histPushed){ try{history.back();}catch(_){ backToMd(); } } else backToMd(); }
window.addEventListener('popstate',function(){ if(inPdfView()) backToMd(); else histPushed=false; });
async function togglePdf(){ if(inPdfView()){leavePdf();return;} if(pdfRel){showPdf(pdfRel);} else await exportPdf(); }
printBtn.addEventListener('click',togglePdf);

let copyTimer=null;
async function copyPath(){
  try{ await navigator.clipboard.writeText(ABS); }
  catch(_){ const ta=document.createElement('textarea'); ta.value=ABS; document.body.appendChild(ta); ta.select(); try{document.execCommand('copy');}catch(__){} ta.remove(); }
  pathEl.textContent='已复制 ✓'; pathEl.classList.add('copied');
  clearTimeout(copyTimer); copyTimer=setTimeout(function(){ pathEl.textContent=ABS; pathEl.classList.remove('copied'); },1500);
}
pathEl.addEventListener('click',copyPath);
copyBtn.addEventListener('click',copyPath);

let toastTimer=null;
function toast(msg){ toastEl.textContent=msg; toastEl.classList.add('on'); clearTimeout(toastTimer); toastTimer=setTimeout(function(){toastEl.classList.remove('on');},1800); }

setInterval(function(){ if(window.__wkPing){ window.__wkPing(); } else { fetch(`/ping?c=${encodeURIComponent(CID)}`).catch(function(){}); } },3000);
document.addEventListener("visibilitychange",function(){ if(!document.hidden) fetch(`/ping?c=${encodeURIComponent(CID)}`).catch(function(){}); });
window.addEventListener("pagehide",function(e){ if(window.__wkLeave){ window.__wkLeave(e); } else { navigator.sendBeacon(`/bye?c=${encodeURIComponent(CID)}`); } });

updateTitles(); clearView(); body.classList.add('prev-max'); updateTitles(); renderPreview();__EXTRA__
</script></body></html>
'''

TEXT_EDITOR_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>编辑 · __TITLE__</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1f2733;--muted:#687585;--line:rgba(127,127,127,.28);--bar:rgba(127,127,127,.07);--ok:#0b7a3b;--warn:#9a6700;--err:#b42318;--accent:#07c160;--sel:rgba(47,156,245,.25)}
@media(prefers-color-scheme:dark){:root{--bg:#1b1f24;--fg:#e2e6ea;--muted:#a3aebb;--line:rgba(255,255,255,.16);--bar:rgba(255,255,255,.05);--ok:#7ee0a3;--warn:#e6c789;--err:#f2ae9f;--accent:#0bc868}}
*{box-sizing:border-box}
html,body{margin:0;height:100%;overflow:hidden;background:var(--bg);color:var(--fg)}
body{font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei UI",sans-serif;display:flex;flex-direction:column;min-height:0}
.toolbar{height:44px;flex:0 0 44px;display:flex;align-items:center;gap:8px;padding:0 10px;border-bottom:1px solid var(--line);background:var(--bar);user-select:none;min-width:0;position:relative}
.spacer{flex:1}
.tb{appearance:none;border:0;background:transparent;color:var(--fg);cursor:pointer;padding:6px 10px;border-radius:7px;display:inline-flex;align-items:center;gap:5px;font-family:inherit;font-size:12.5px;line-height:1.2;flex:none}
.tb:hover:not(:disabled){background:rgba(127,127,127,.14)}
.tb:disabled{opacity:.45;cursor:not-allowed}
.tb.primary{background:var(--accent);color:#fff;font-weight:600}
.tb.primary:hover:not(:disabled){background:#06ad56}
.tb svg{width:16px;height:16px;display:block;pointer-events:none}
.tb-sep{width:1px;height:18px;background:var(--line);flex:none;margin:0 2px}
.status{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:rgba(127,127,127,.13);color:var(--fg);font-size:12px;line-height:1.2;white-space:nowrap;flex:none;overflow:hidden;text-overflow:ellipsis;max-width:260px;user-select:none}
.status::before{content:"";width:8px;height:8px;border-radius:50%;flex:none;background:var(--muted);transition:background .2s}
.status.ok{opacity:.75}.status.ok::before{background:#2f9e5f}
.status.busy{opacity:1}.status.busy::before{background:#4a90e2}
.status.warn{opacity:1;font-weight:600}.status.warn::before{background:#e6a700}
.status.err{opacity:1;font-weight:600}.status.err::before{background:#c0392b}
.savedbar{position:absolute;right:14px;top:calc(100% + 8px);padding:5px 12px;border-radius:8px;background:#2f9e5f;color:#fff;font-size:13px;opacity:0;transform:translateY(-4px);transition:opacity .16s,transform .16s;pointer-events:none;z-index:55}
.savedbar.bad{background:#c0392b}
.savedbar.on{opacity:1;transform:none}
.meta{font-size:12px;color:var(--muted);white-space:nowrap;flex:none;font-variant-numeric:tabular-nums}
.srcwrap{position:relative;flex:1 1 auto;min-height:0;overflow:hidden;background:var(--bg)}
#source{position:absolute;inset:0;width:100%;height:100%;min-height:0;margin:0;resize:none;border:0;outline:none;padding:16px 18px 40px;background:transparent;color:var(--fg);font:13.5px/1.65 Consolas,"Cascadia Code","Microsoft YaHei UI","Microsoft YaHei",monospace;white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere;overflow:auto;tab-size:4;caret-color:var(--accent);z-index:1}
#source::selection{background:var(--sel)}
.txthl{position:absolute;inset:0;margin:0;padding:16px 18px 40px;padding-right:calc(18px + var(--sbw,0px));border:0;box-sizing:border-box;overflow:hidden;font:13.5px/1.65 Consolas,"Cascadia Code","Microsoft YaHei UI","Microsoft YaHei",monospace;white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere;tab-size:4;background:transparent;color:transparent;pointer-events:none;z-index:0}
.txthl code{display:block;margin:0;padding:0;border:0;font:inherit;white-space:inherit;word-break:inherit;overflow-wrap:inherit;tab-size:inherit;background:transparent;color:transparent;counter-reset:txln 0}
.txthl .txl{position:relative;min-height:1.65em;white-space:inherit;word-break:inherit;overflow-wrap:inherit}
.txthl .txl::before{counter-increment:txln;content:counter(txln);position:absolute;left:calc(-1 * var(--gutl,52px));top:0;bottom:0;width:var(--gutw,40px);box-sizing:border-box;padding-right:10px;text-align:right;border-right:1px solid var(--line);color:var(--muted);opacity:.72;font:inherit;line-height:inherit;font-variant-numeric:tabular-nums;pointer-events:none;user-select:none}
@media(max-width:600px){.toolbar{gap:4px;padding:0 6px}.tb{padding:6px 7px}.meta{display:none}}
</style></head>
<body>
<div class="toolbar">
<span class="status ok" id="status" title="已保存">已保存</span>
<span class="tb-sep"></span>
<span class="meta" id="pos">行 1，列 1</span>
<span class="spacer"></span>
<button class="tb primary" id="saveBtn" type="button" title="保存 · Ctrl+S"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2Z"/><path d="M7 3v6h9V3"/><path d="M7 21v-7h10v7"/></svg><span>保存</span></button>
<span class="savedbar" id="savedbar" aria-hidden="true"></span>
</div>
<div class="srcwrap" id="srcwrap"><pre class="txthl" id="txthl" aria-hidden="true"><code></code></pre><textarea id="source" spellcheck="false" wrap="soft" placeholder="开始输入…"></textarea></div>
<script>
const REL=__REL__,TOK=__TOK__,CID=__CID__,REV=__REV__,SRC=__SRC__;
const source=document.getElementById('source');
const statusEl=document.getElementById('status');
const posEl=document.getElementById('pos');
const saveBtn=document.getElementById('saveBtn');
const savedMsg=document.getElementById('savedbar');
const txhl=document.getElementById('txthl');
const txCode=txhl?txhl.firstElementChild:null;
const baseTitle=document.title;
source.value=SRC;
let baseRev=REV,savedText=SRC,busy=false,conflict=false,conflictRev=null;
let editSeq=0,savedSeq=0,timer=null,composing=false,lastFailed=false,connDown=false,dirtySince=0,pingFails=0;
let savedMsgTimer=null;
let txSbw=-1,txGutw=0,txRaf=0;
const AS_IDLE=2500,AS_MAX=20000;
function txGutter(n){
  const digits=Math.max(2,String(Math.max(1,n)).length);
  const rw=Math.round(digits*8.6+14);
  if(rw===txGutw)return;
  txGutw=rw;
  const pad=(rw+18)+'px';
  if(txCode){
    txCode.style.setProperty('--gutw',rw+'px');
    txCode.style.setProperty('--gutl',pad);
  }
  source.style.paddingLeft=pad;
  if(txhl)txhl.style.paddingLeft=pad;
}
function txSync(){
  if(!txhl)return;
  const sb=Math.max(0,source.offsetWidth-source.clientWidth);
  if(sb!==txSbw){txSbw=sb;txhl.style.setProperty('--sbw',sb+'px');}
  txhl.scrollTop=source.scrollTop;
  txhl.scrollLeft=source.scrollLeft;
}
function txRender(){
  if(!txhl||!txCode)return;
  const lines=String(source.value).replace(/^\uFEFF/,'').split(/\r\n|\r|\n/);
  txGutter(lines.length);
  const frag=document.createDocumentFragment();
  for(let i=0;i<lines.length;i++){
    const d=document.createElement('div');
    d.className='txl';
    if(lines[i])d.textContent=lines[i];
    frag.appendChild(d);
  }
  txCode.replaceChildren(frag);
  txSync();
}
function txSchedule(){
  if(txRaf)return;
  txRaf=requestAnimationFrame(function(){txRaf=0;txRender();});
}
function isDirty(){return source.value!==savedText;}
function setStatus(text,cls){statusEl.textContent=text;statusEl.className='status'+(cls?' '+cls:'');statusEl.title=text;}
function showSaved(text,bad){
  if(!savedMsg)return;
  savedMsg.textContent=text;
  savedMsg.classList.toggle('bad',!!bad);
  savedMsg.classList.add('on');
  clearTimeout(savedMsgTimer);
  savedMsgTimer=setTimeout(function(){savedMsg.classList.remove('on');},1500);
}
function updateUi(){
  const dirty=isDirty();
  if(busy)setStatus('正在保存…','busy');
  else if(conflict)setStatus('冲突：旧内容未覆盖','err');
  else if(lastFailed)setStatus(connDown?'连接断开，未保存':'保存失败，未保存','err');
  else if(dirty)setStatus('未保存','warn');
  else setStatus('已保存','ok');
  saveBtn.disabled=busy||!dirty;
  document.title=(dirty?'● ':'')+baseTitle;
  renderOffBar();
}
function updatePos(){
  const pos=source.selectionStart||0;
  const lines=source.value.slice(0,pos).split('\n');
  posEl.textContent='行 '+lines.length+'，列 '+(lines[lines.length-1].length+1);
}
function postSave(text,base,sequence,force){
  return fetch('/textsave',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({path:REL,text:text,token:TOK,c:CID,base:base,seq:sequence,force:!!force})})
    .then(function(r){
      return r.json().catch(function(){return {};}).then(function(d){
        return {ok:r.ok&&!!d&&d.ok!==false,conflict:r.status===409,
          rev:(d&&typeof d.rev==='number')?d.rev:null,status:r.status};
      });
    })
    .catch(function(){return {ok:false,conflict:false,rev:null,status:0};});
}
async function flushSave(force){
  if(timer){clearTimeout(timer);timer=null;}
  if(busy||composing)return false;
  if(conflict&&!force)return false;
  if(!isDirty()){dirtySince=0;updateUi();return true;}
  const seq=editSeq,snapshot=source.value;
  const base=force?(conflictRev!==null?conflictRev:baseRev):baseRev;
  if(base===null)return false;
  busy=true;lastFailed=false;updateUi();
  let res=await postSave(snapshot,base,seq,force);
  if(!res.ok&&!res.conflict&&(res.status===0||res.status>=500)){
    await new Promise(function(z){setTimeout(z,350);});
    res=await postSave(snapshot,base,seq,force);
  }
  busy=false;
  if(res.ok){
    if(res.rev!==null)baseRev=res.rev;
    conflict=false;conflictRev=null;lastFailed=false;connDown=false;dirtySince=0;
    if(seq>savedSeq)savedSeq=seq;
    savedText=snapshot;
    updateUi();
    if(isDirty())scheduleSave();
    return true;
  }
  if(res.conflict){
    conflict=true;conflictRev=res.rev;lastFailed=false;updateUi();
    return false;
  }
  lastFailed=true;connDown=res.status===0;updateUi();
  return false;
}
function scheduleSave(){
  if(timer){clearTimeout(timer);timer=null;}
  if(composing||conflict)return;
  if(!dirtySince)dirtySince=Date.now();
  if(Date.now()-dirtySince>=AS_MAX){flushSave(false);return;}
  timer=setTimeout(function(){timer=null;flushSave(false);},AS_IDLE);
}
async function manualSave(){
  for(let i=0;i<40&&busy;i++)await new Promise(function(z){setTimeout(z,25);});
  if(conflict&&!window.confirm('文件已有更新。确定用当前编辑内容替换磁盘版本？')){updateUi();return;}
  const ok=await flushSave(conflict);
  showSaved(ok?'已保存':(conflict?'冲突：旧内容未覆盖':'保存失败'),!ok);
  if(ok&&isDirty())scheduleSave();
}
source.addEventListener('input',function(){
  editSeq++;updateUi();updatePos();txSchedule();
  if(!composing)scheduleSave();
});
source.addEventListener('scroll',txSync,{passive:true});
window.addEventListener('resize',function(){if(!txRaf)txRender();});
source.addEventListener('compositionstart',function(){composing=true;});
source.addEventListener('compositionend',function(){composing=false;scheduleSave();});
['keyup','click','select'].forEach(function(name){source.addEventListener(name,updatePos);});
document.addEventListener('selectionchange',function(){if(document.activeElement===source)updatePos();});
document.addEventListener('keydown',function(e){
  const mod=e.ctrlKey||e.metaKey;
  if(mod&&!e.altKey&&!e.shiftKey&&(e.key==='w'||e.key==='W')){
    if(window.parent&&window.parent!==window){
      e.preventDefault();
      try{window.parent.postMessage({type:'workknacks:close-pane'},'*');}catch(_){}
    }
    return;
  }
  if(mod&&!e.altKey&&(e.key==='s'||e.key==='S')){e.preventDefault();manualSave();return;}
  if(e.key==='Tab'&&!mod&&!e.altKey&&!e.shiftKey&&!e.ctrlKey&&document.activeElement===source){
    e.preventDefault();
    const start=source.selectionStart,end=source.selectionEnd;
    source.setRangeText('\t',start,end,'end');
    source.dispatchEvent(new Event('input',{bubbles:true}));
  }
});
saveBtn.addEventListener('click',manualSave);
window.addEventListener('blur',function(){if(isDirty()&&!conflict&&!composing)flushSave(false);});
document.addEventListener('visibilitychange',function(){if(document.hidden&&isDirty()&&!conflict&&!composing)flushSave(false);});
window.addEventListener('pagehide',function(){
  if(!isDirty()||busy||composing||conflict)return;
  try{
    const body=JSON.stringify({path:REL,text:source.value,token:TOK,c:CID,base:baseRev,seq:editSeq});
    let sent=false;
    if(navigator.sendBeacon){
      try{sent=navigator.sendBeacon('/textsave',new Blob([body],{type:'application/json'}));}catch(_){sent=false;}
    }
    if(!sent)fetch('/textsave',{method:'POST',headers:{'Content-Type':'application/json'},body:body,keepalive:true}).catch(function(){});
  }catch(_){}
});
window.addEventListener('pageshow',function(e){if(e&&e.persisted&&isDirty()&&!conflict)flushSave(false);});
window.addEventListener('beforeunload',function(e){if(isDirty()){e.preventDefault();e.returnValue='';}});
let offBar=null,offTxt=null;
function ensureOffBar(){
  if(offBar)return;
  const st=document.createElement('style');
  st.textContent='.wkoff{position:fixed;left:0;right:0;top:44px;z-index:80;display:none;align-items:center;gap:12px;padding:9px 14px;background:#c0392b;color:#fff;font:13px/1.4 ui-sans-serif,system-ui,sans-serif;box-shadow:0 2px 10px rgba(0,0,0,.3)}'
    +'.wkoff.on{display:flex}.wkoff span{flex:1 1 auto}'
    +'.wkoff button{appearance:none;border:0;border-radius:6px;padding:5px 11px;cursor:pointer;background:rgba(255,255,255,.22);color:#fff;font:12px/1.4 inherit;flex:none}'
    +'.wkoff button:hover{background:rgba(255,255,255,.36)}';
  document.head.appendChild(st);
  offBar=document.createElement('div');
  offBar.className='wkoff';
  offTxt=document.createElement('span');
  const dl=document.createElement('button');
  dl.type='button';dl.textContent='下载当前内容';
  dl.addEventListener('click',function(){
    const parts=String(REL).split(/[\\\/]/);
    const name=parts[parts.length-1]||'untitled.txt';
    const blob=new Blob([source.value],{type:'text/plain;charset=utf-8'});
    const a=document.createElement('a');
    a.href=URL.createObjectURL(blob);a.download=name;
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(function(){URL.revokeObjectURL(a.href);},4000);
  });
  offBar.appendChild(offTxt);offBar.appendChild(dl);document.body.appendChild(offBar);
}
function renderOffBar(){
  if(!offBar&&!connDown&&!lastFailed&&!conflict)return;
  ensureOffBar();
  let msg='';
  if(conflict){
    msg='⚠ 文件已有更新，当前编辑尚未保存。可先下载副本，或按 Ctrl+S 确认替换磁盘版本。';
  }else if(connDown){
    msg='⚠ 与本地编辑服务的连接已断开，改动没有写进磁盘。先点右侧存一份副本，再重新打开这个文件';
  }else if(lastFailed){
    msg='⚠ 保存失败：最近的改动没有写进磁盘。先点右侧存一份副本，稍后按 Ctrl+S 重试；这条提示只会在真正保存成功后消失。';
  }
  offTxt.textContent=msg;
  if(msg)offBar.classList.add('on');else offBar.classList.remove('on');
}
function ping(){
  fetch('/ping?c='+encodeURIComponent(CID),{cache:'no-store'}).then(function(r){
    if(!r.ok)throw new Error('ping');
    const back=pingFails>=2;
    pingFails=0;
    if(isDirty()&&!conflict&&!composing&&(back||lastFailed||connDown))flushSave(false);
    else if(lastFailed&&!isDirty()){lastFailed=false;connDown=false;updateUi();}
  }).catch(function(){
    pingFails++;
    if(pingFails>=2&&isDirty()){connDown=true;lastFailed=true;updateUi();}
  });
}
ping();
setInterval(ping,3000);
txRender();updatePos();updateUi();
</script></body></html>
"""


VIEW_TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title><style>__CSS__</style><style>__PAPER_CSS__</style>__HIGHLIGHT____MATHJAX__</head>
<body class="view">
<a class="back" id="closeView" href="#" role="button">✕ 关闭</a>
<script>function closeViewPane(){
  if(window.parent&&window.parent!==window){
    try{ window.parent.postMessage({type:'workknacks:close-pane'},'*'); return true; }catch(_){}
  }
  return false;
}
document.getElementById('closeView').addEventListener('click',function(e){
  e.preventDefault();
  if(closeViewPane()) return;
  if(history.length>1){history.back();return;}
  window.close();
});
document.addEventListener('keydown',function(e){
  const mod=e.ctrlKey||e.metaKey;
  if(!mod||e.altKey||e.shiftKey||(e.key!=='w'&&e.key!=='W')) return;
  if(closeViewPane()) e.preventDefault();
});
document.addEventListener('error',function(e){var t=e.target;if(t&&t.tagName==='IMG'){t.style.display='none';}},true);
</script>
<article id="content"></article>
<script>const REL=__REL__; const SRC=__SRC__;
const CID=__CID__;
function beat(){ fetch('/ping?c='+encodeURIComponent(CID), {cache:'no-store'}).catch(function(){}); }
const SKEY='wk-scroll:'+REL;
function landing(){


  const raw=location.hash.slice(1);
  if(raw){
    let el=null;
    try{ const k=decodeURIComponent(raw); el=document.getElementById(k)||document.getElementsByName(k)[0]; }
    catch(_){ el=document.getElementById(raw); }
    if(el){ el.scrollIntoView({block:'start'}); return; }
  }


  const nav=performance.getEntriesByType('navigation')[0]||{};
  if(nav.type!=='back_forward') return;
  const y=parseInt(sessionStorage.getItem(SKEY)||'',10);
  if(isFinite(y)&&y>0) window.scrollTo(0,y);
}
(async()=>{
  const r=await fetch('/render',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:SRC,path:REL,c:CID})});
  const d=await r.json();
  const c=document.getElementById('content'); c.innerHTML=d.html;
  if(window.hljs)c.querySelectorAll('pre code').forEach(e=>hljs.highlightElement(e));
  try{ if(window.MathJax&&MathJax.typesetPromise) await MathJax.typesetPromise([c]); }catch(_){}
  landing();

  requestAnimationFrame(landing);
})();
setInterval(beat, 3000);
beat();
window.addEventListener('pageshow',(e)=>{ if(e&&e.persisted) beat(); });
window.addEventListener('pagehide',(e)=>{ if(e&&e.persisted) return;
  try{ sessionStorage.setItem(SKEY, String(Math.round(window.scrollY))); }catch(_){}
  navigator.sendBeacon('/bye?c='+encodeURIComponent(CID)); });
</script></body></html>"""


PAPER_FONT = ('"Latin Modern Roman 10","Latin Modern Roman","LM Roman 10","CMU Serif",'
              '"TeX Gyre Termes","Times New Roman","SimSun","宋体",serif')

PAPER_RULES = r"""span.cq{font-family:"SimSun","宋体",serif;font-style:normal;}


p{margin:.35em 0;text-indent:2em;text-align:justify;text-justify:inter-ideograph;
  orphans:2;widows:2;}

li p,blockquote p,td p,th p,dd p,dt p,figcaption p{margin:.2em 0;text-indent:0;text-align:left;}

p.cont{text-indent:0;margin-top:0;}
p.cont-before{margin-bottom:0;}
p.fig{text-indent:0;text-align:center;margin:1.1em 0 .4em;}

figcaption,p.figcap{margin:.4em 0 1.1em;font-size:__FSCAP__;line-height:1.6;color:#333;
  text-indent:0;text-align:center;font-weight:400;font-style:normal;break-inside:avoid;}


h1,h2,h3,h4,h5,h6{line-height:1.35;text-indent:0;font-weight:700;
  break-after:avoid;page-break-after:avoid;}
h1{font-size:1.6em;margin:calc(1.1em/1.6) 0;text-align:center;}
h2{font-size:1.3em;margin:calc(1.1em/1.3) 0;}
h3{font-size:1.14em;margin:calc(1.1em/1.14) 0;}
h4,h5,h6{font-size:1em;margin:1.1em 0;}

article>:first-child{margin-top:0;}


p.stat{text-align:center;text-indent:0;font-size:1.35em;line-height:1.45;font-weight:700;
  margin:calc(.55em/1.35) 0;}

ul,ol{margin:.45em 0;padding-left:2em;}
li{margin:.18em 0;line-height:1.75;}
ul ul,ol ol,ul ol,ol ul{margin:.15em 0;}


ul.tasks,ol.tasks{list-style:none;padding-left:1.4em;}

li.task{padding-left:1.21em;text-indent:-1.21em;}
li.task>p{margin-left:-1.21em;padding-left:1.21em;text-indent:-1.21em;}
li.task>.task-box,li.task>p>.task-box{display:inline-block;position:relative;
  width:.74em;height:.74em;margin:0 .45em 0 .02em;vertical-align:-.06em;
  border:1px solid #4a4a4a;border-radius:2px;background:#fff;
  -webkit-print-color-adjust:exact;print-color-adjust:exact;}
li.task.done>.task-box,li.task.done>p>.task-box{background:#4a4a4a;}
li.task.done>.task-box::after,li.task.done>p>.task-box::after{content:"";position:absolute;
  left:.18em;top:-.02em;width:.18em;height:.4em;
  border:solid #fff;border-width:0 .12em .12em 0;transform:rotate(45deg);}

blockquote{margin:1.1em 0;padding:.05em 0 .05em 1em;border-left:3px solid #c8c8c8;color:#333;}
blockquote p{text-indent:0;}


mjx-container[display="true"]{margin:1.1em 0 !important;text-indent:0 !important;}

table{margin:calc(1.1em/.94) 0;page-break-inside:auto;font-size:.94em;line-height:1.6;}
table.keep{break-inside:avoid;page-break-inside:avoid;}
thead{display:table-header-group;}
th,td{padding:.4em .6em;text-align:left;vertical-align:top;}

table.autofit{table-layout:fixed;}
table.autofit th,table.autofit td{overflow-wrap:break-word;}


th{font-weight:700;background:#f3f3f3;}
tr,img,h2,h3,h4{break-inside:avoid;}

figure{margin:1.1em 0;}
pre{break-inside:avoid;background:#f6f8fa!important;padding:.55em .7em;border-radius:6px;
  margin:calc(1.1em/.9) 0;font-size:.9em;line-height:1.6;}
pre,code{white-space:pre-wrap;word-wrap:break-word;-webkit-print-color-adjust:exact;print-color-adjust:exact;}
pre,code{font-family:Consolas,"Courier New","Microsoft YaHei UI","Microsoft YaHei",monospace;}

blockquote{page-break-inside:avoid;}
img{max-width:100%;height:auto;}
hr{border:0;border-top:1px solid #d0d0d0;margin:1.1em 0;}
a{color:#1a0dab;text-decoration:none;}
""" + HTML_ALIGN_CSS

_PAPER_LINE_SKIP = re.compile(r"^(?:@|/\*|\*|$)")


def scope_css(css: str, scope: str) -> str:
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


def paper_page_css(scope: str) -> str:
    cap = f"{caption_pt(PRINT_PT_DEFAULT):g}pt"
    rules = PAPER_RULES.replace("__FSCAP__", f"var(--wk-fscap,{cap})")
    return f"{scope}{{font-family:{PAPER_FONT};}}\n" + scope_css(rules, scope)


def preview_css() -> str:
    return paper_page_css("#preview")


def view_css() -> str:
    return paper_page_css("#content")


PRINT_TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>__TITLE__</title>
<style>__CSS__</style>
<style>
@page{size:210mm 297mm;margin:20mm 18mm;}
html,body{margin:0;padding:0;background:#fff;color:#000;height:auto;}
body{font-size:__FS__pt;line-height:1.8;font-family:__FONT__;}
article.markdown-body{max-width:none;width:auto;margin:0;padding:0;word-wrap:break-word;}
__PAPER__
</style>
__HIGHLIGHT____NEEDSMATH____MATHJAX__</head>
<body><script>document.addEventListener('error',function(e){var t=e.target;if(t&&t.tagName==='IMG'){t.style.display='none';}},true);
</script><article class="markdown-body">__CONTENT__</article>__SOURCE_MARKS__
<script>window.addEventListener('load',function(){
  var h=function(){ if(window.hljs){document.querySelectorAll('pre code').forEach(function(e){try{hljs.highlightElement(e)}catch(_){}});} else setTimeout(h,150); };
  h();
});
</script>
</body></html>"""


PRINT_PT_DEFAULT = 10.5
PRINT_PT_MIN = 9.0
PRINT_PT_MAX = 24.0
_PRINT_PT_LADDER = (
    (9.0, "小五"),
    (10.5, "五号"),
    (12.0, "小四"),
    (14.0, "四号"),
    (15.0, "小三"),
    (16.0, "三号"),
    (18.0, "小二"),
)
_PRINT_PT_PRESETS = tuple((pt, name) for pt, name in _PRINT_PT_LADDER if pt > PRINT_PT_MIN)


def print_pt_labels() -> dict[str, str]:
    return {f"{pt:g}": f"{name} {pt:g}pt" for pt, name in _PRINT_PT_PRESETS}


def print_pt_options() -> str:
    return "".join(
        f'<option value="{pt:g}">{name} {pt:g}pt</option>' for pt, name in _PRINT_PT_PRESETS
    )


def caption_pt(value) -> float:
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
_PAGE_TEXT_PT = 493.2
_TABLE_PAD_EM = 1.2
_TABLE_MIN_CHARS = 6.0
_TABLE_SLACK_CHARS = 0.5
_TABLE_KEEP_ROWS = 3


def _cell_units(cell_html: str) -> int:
    text = html.unescape(re.sub(r"<[^>]+>", "", cell_html)).strip()
    return sum(2 if _WIDE_CHAR_RE.match(ch) else 1 for ch in text)


def _spread_widths(desired: list[float], capacity: float) -> list[float]:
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
        desired = [max(max(_cell_units(row[i][2]) for row in cells) / 2.0, 1.0)
                   for i in range(ncol)]
        capacity = max(_PAGE_TEXT_PT - ncol * pad_pt, _TABLE_MIN_CHARS * ncol) / char_pt
        widths = _spread_widths(desired, capacity)
        total = sum(w * char_pt + pad_pt for w in widths) or 1.0
        cols = "".join(
            f'<col style="width:{(w * char_pt + pad_pt) / total * 100:.1f}%">' for w in widths
        )
        keep = " keep" if len(rows) <= _TABLE_KEEP_ROWS else ""
        return f'<table class="autofit{keep}"><colgroup>{cols}</colgroup>{inner}</table>'

    return _TABLE_RE.sub(fix, fragment)


_CAPTION_RE = re.compile(
    r"^(?:图|表|插图|Figure|Fig\.?|Table)\s*[0-9０-９一二三四五六七八九十]+"
    r"(?:\s*[-－.．—]\s*[0-9]+)?(?=\s|$|[:：、.．])",
    re.I,
)


def _decorate_figures(fragment: str) -> str:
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


_HEADING_BLOCK_RE = re.compile(r"(<h[1-6]\b[^>]*>)(.*?)(</h[1-6]>)", re.S)
_ANCHOR_ATTR_RE = re.compile(r'\s(?:id|name)="([^"]*)"')
_HEADING_ID_RE = re.compile(r'\sid="[^"]*"')


def _add_heading_ids(fragment: str, used: dict[str, int]) -> str:
    def repl(match):
        opening, content, closing = match.groups()
        if _HEADING_ID_RE.search(opening):
            return match.group()
        label = html.unescape(re.sub(r"<[^>]+>", "", content)).replace(_CJK_LATIN_GAP, "")
        label = unicodedata.normalize("NFC", label).strip().lower()
        slug = "".join("-" if ch.isspace() else ch for ch in label
                       if ch.isspace() or ch.isalnum() or ch in "-_")
        if not slug:
            return match.group()
        suffix = used.get(slug, 0)
        anchor = f"{slug}-{suffix}" if suffix else slug
        while anchor in used:
            suffix += 1
            anchor = f"{slug}-{suffix}"
        used[slug] = suffix + 1
        used.setdefault(anchor, 1)
        return f'{opening[:-1]} id="{html.escape(anchor, quote=True)}">{content}{closing}'

    return _HEADING_BLOCK_RE.sub(repl, fragment)
_STRONG_TAG_RE = re.compile(r"</?(?:strong|b)\b[^>]*>", re.I)


def _strip_heading_bold(fragment: str) -> str:
    return _HEADING_BLOCK_RE.sub(
        lambda m: m.group(1) + _STRONG_TAG_RE.sub("", m.group(2)) + m.group(3), fragment)


_STAT_VALUE_RE = re.compile(
    r"^[−–+±-]?\d[\d.,]*(?:\s*[×xX]\s*10[−–-]?\d+|[eE][−–+-]?\d+)?"
    r"\s*(?:[A-Za-z%‰/·×µμ°]{0,8})$")


def _stat_headings(fragment: str) -> str:
    def repl(m):
        inner = m.group(2)
        text = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        if text and _STAT_VALUE_RE.match(text):
            return '<p class="stat">' + inner.strip() + "</p>"
        return m.group(0)

    return _HEADING_BLOCK_RE.sub(repl, fragment)


_TASK_ITEM_RE = re.compile(r"<li([^>]*)>(\s*(?:<p[^>]*>)?[ \t]*)\[([ xX])\](?:[ \t]*)")
_TASK_LIST_RE = re.compile(r"<(ul|ol)([^>]*)>(\s*)(?=<li class=\"task)")


def _task_lists(fragment: str) -> str:
    def mark_item(m):
        attrs, lead, flag = m.group(1), m.group(2), m.group(3)
        cls = "task done" if flag.lower() == "x" else "task"
        if 'class="' in attrs:
            attrs = re.sub(r'class="([^"]*)"', lambda c: f'class="{c.group(1)} {cls}"',
                           attrs, count=1)
        else:
            attrs += f' class="{cls}"'
        return f'<li{attrs}>{lead}<span class="task-box"></span>'

    def mark_list(m):
        tag, attrs, space = m.group(1), m.group(2), m.group(3)
        if 'class="' in attrs:
            attrs = re.sub(r'class="([^"]*)"', lambda c: f'class="{c.group(1)} tasks"',
                           attrs, count=1)
        else:
            attrs += ' class="tasks"'
        return f"<{tag}{attrs}>{space}"

    return _TASK_LIST_RE.sub(mark_list, _TASK_ITEM_RE.sub(mark_item, fragment))


_PDF_MARKER_ROOT = "https://workknacks.invalid/source/"
_PRINT_SOURCE_MARKS = r"""
<script>
(function(){
  __SOURCE_LOCATIONS__
  const article=document.querySelector('article.markdown-body');
  const base=__BASE__;
  for(const [line,node] of sourceLocations(article,__BLOCKS__)){
    const target=node.querySelector('th,td,li,dd')||node;
    const anchor=document.createElement('a');
    anchor.href=base+line;
    anchor.setAttribute('aria-hidden','true');
    anchor.style.cssText='display:inline-block;position:absolute;width:1px;height:2px';
    if(target.matches('img')) target.before(anchor);
    else target.prepend(anchor);
  }
})();
</script>"""


def _print_source_marks(source: str, root: Path, rel: str, sync: str) -> str:
    blocks = _source_fragments(source, root, rel)
    return _fill_template(_PRINT_SOURCE_MARKS, SOURCE_LOCATIONS=_SOURCE_LOCATIONS_JS,
                          BLOCKS=_js_json(blocks), BASE=_js_json(_PDF_MARKER_ROOT + sync + "/"))


def _print_html(path: Path, server: "MDViewServer", pt: float = PRINT_PT_DEFAULT, sync: str = "") -> str:
    source = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    rel = server._relative(path)
    frag = _decorate_figures(markdown_to_fragment(source))
    frag = _add_heading_ids(frag, dict.fromkeys(map(html.unescape, _ANCHOR_ATTR_RE.findall(frag)), 1))
    frag = _balance_table_columns(frag, pt)
    frag = _relativize(frag, server.root, rel)
    need_math = "true" if _needs_math(source) else "false"
    return _fill_template(
        PRINT_TEMPLATE, TITLE=html.escape(path.stem), FS=f"{clamp_pt(pt):g}", FONT=PAPER_FONT,
        PAPER=PAPER_RULES.replace("__FSCAP__", f"{caption_pt(pt):g}pt"), CSS=BASE_CSS,
        HIGHLIGHT=highlight_block(), NEEDSMATH=f"<script>window.__mdviewNeedsMath={need_math};</script>",
        MATHJAX=mathjax_block(svg=True), CONTENT=frag,
        SOURCE_MARKS=_print_source_marks(source, server.root, rel, sync) if sync else "",
    )


def preview_block(frag: str, pt: float = PRINT_PT_DEFAULT) -> str:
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
 if(window.__mdviewReady) return window.__mdviewReady>0 ? 1 : -1;
 if(document.readyState!=='complete') return 0;
 if(!window.__mdviewReadyInit){
   window.__mdviewReadyInit=1; window.__mdviewReady=0;
   var fail=function(msg){ if(window.__mdviewReady===0){ window.__mdviewReadyErr=String(msg||'排版失败'); window.__mdviewReady=-1; } };
   var done=function(){ if(window.__mdviewReady===0) window.__mdviewReady=1; };
   try{
     var needMath=!!window.__mdviewNeedsMath;
     var ps=[];
     if(needMath){
       if(!(window.MathJax&&window.MathJax.startup&&window.MathJax.startup.promise)){
         fail('MathJax 未加载，公式无法渲染');
         return -1;
       }
       ps.push(window.MathJax.startup.promise);
     }else if(window.MathJax&&window.MathJax.startup&&window.MathJax.startup.promise){
       ps.push(window.MathJax.startup.promise);
     }
     if(document.fonts&&document.fonts.ready) ps.push(document.fonts.ready);
     for(var i=0;i<document.images.length;i++){
       (function(img){
         if(img.complete) return;
         ps.push(new Promise(function(res){
           img.addEventListener('load',res,{once:true});
           img.addEventListener('error',res,{once:true});
         }));
       })(document.images[i]);
     }
     Promise.all(ps).then(function(){
       try{
         if(!needMath){ done(); return; }
         if(!(window.MathJax&&window.MathJax.typesetPromise)){
           fail('MathJax 未就绪，公式无法渲染');
           return;
         }
         MathJax.typesetPromise().then(function(){
           try{
             var bad=document.querySelector('mjx-merror,[data-mjx-error]');
             if(bad){ fail('公式渲染出错: '+(bad.textContent||'').slice(0,120)); return; }
             done();
           }catch(e){ fail(e); }
         }, function(e){ fail('MathJax 排版失败: '+e); });
       }catch(e){ fail(e); }
     }, function(e){ fail('页面资源加载失败: '+e); });
   }catch(e){ fail(e); }
   return 0;
 }
 return window.__mdviewReady>0 ? 1 : (window.__mdviewReady<0 ? -1 : 0);
})()"""


def _await_page_ready(ws, deadline: float) -> None:
    while True:
        if time.monotonic() > deadline:
            raise RuntimeError("等待页面排版完成超时")
        got = ws.call("Runtime.evaluate",
                      {"expression": _PRINT_READY_JS, "returnByValue": True}
                      ).get("result", {}).get("value")
        if isinstance(got, int) and got > 0:
            return
        if isinstance(got, int) and got < 0:
            detail = ws.call(
                "Runtime.evaluate",
                {"expression": "String(window.__mdviewReadyErr||'')", "returnByValue": True}
            ).get("result", {}).get("value") or ""
            raise RuntimeError("打印页排版未就绪：" + str(detail or "MathJax/字体加载失败"))
        time.sleep(0.25)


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


def _print_url(server: "MDViewServer", path: Path, pt: float, sync: str = "") -> str:
    return (
        f"{server.base_url}/print?path={urllib.parse.quote(server._relative(path))}"
        f"&fs={clamp_pt(pt):g}"
        f"&token={urllib.parse.quote(server.token)}"
        + (f"&sync={urllib.parse.quote(sync)}" if sync else "")
    )


def _footer_template(pt: float) -> str:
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
    out = Path(out)
    fd, tmp = tempfile.mkstemp(prefix=out.name + ".", suffix=".part", dir=str(out.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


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
        _await_page_ready(ws, deadline)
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
        with tempfile.TemporaryFile() as browser_log:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=browser_log, timeout=90)
            if res.returncode != 0:
                note(40, "重试…")
                cmd[1] = "--headless"
                browser_log.seek(0)
                browser_log.truncate()
                res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=browser_log, timeout=90)
            if res.returncode != 0:
                browser_log.seek(0)
                detail = browser_log.read(1200).decode("utf-8", "replace")[:300]
                raise RuntimeError("浏览器渲染失败：" + detail)
    finally:
        shutil.rmtree(userdata, ignore_errors=True)


def _validate_pdf_target(target: Path, source: Path) -> None:
    if target == source:
        raise PermissionError("输出路径不能是 Markdown 源文件本身")
    if target.exists():
        if target.is_dir():
            raise IsADirectoryError(f"输出路径是目录: {target}")
        try:
            same = os.path.samefile(target, source)
        except OSError:
            same = False
        if same:
            raise PermissionError("输出路径与 Markdown 源文件是同一文件，拒绝覆盖源文件")
    if target.suffix.lower() != ".pdf":
        raise ValueError(f"输出文件必须以 .pdf 结尾: {target}")


def _verify_pdf(path: Path) -> None:
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
            try:
                fh.seek(-1024, os.SEEK_END)
            except OSError:
                fh.seek(0)
            tail = fh.read()
    except OSError as exc:
        raise RuntimeError("未生成 PDF：" + str(exc)) from exc
    if not head:
        raise RuntimeError("未生成 PDF（文件为空；无网络时公式/样式可能加载失败，请联网后重试）")
    if not head.startswith(b"%PDF-"):
        raise RuntimeError("浏览器输出不是有效 PDF（缺少 %PDF 文件头）")
    if b"%%EOF" not in tail:
        raise RuntimeError("浏览器输出的 PDF 不完整（缺少 %%EOF 结束标记）")


def _pdf_file_stamp(path: Path) -> tuple[int, int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ino


def _pdf_source_map(path: Path, sync: str) -> list[dict]:
    import pymupdf

    prefix = _PDF_MARKER_ROOT + sync + "/"
    pages = []
    cleaned = None
    with pymupdf.open(path) as document:
        marked = False
        for page in document:
            anchors = set()
            for link in page.get_links():
                uri = link.get("uri") or ""
                if not uri.startswith(prefix):
                    continue
                line = uri[len(prefix):]
                if line.isascii() and line.isdecimal():
                    offset = max(0.0, min(1.0, link["from"].y0 / page.rect.height))
                    anchors.add((round(offset, 6), int(line)))
                    page.delete_link(link)
                    marked = True
            pages.append({"width": page.rect.width, "height": page.rect.height, "anchors": sorted(anchors)})
        if marked:
            cleaned = document.tobytes(garbage=2, deflate=True)
    if cleaned is not None:
        path.write_bytes(cleaned)
    return pages


def _run_export_job(server: "MDViewServer", job: str, path: Path, pt: float,
                    base_rev: int | None = None, sync: bool = False) -> None:
    def prog(pct: int, stage: str) -> None:
        server.export_update(job, progress=pct, stage=stage)

    def got_mode(mode: str) -> None:
        server.export_update(job, mode=mode)

    guard = None
    if base_rev is not None:
        want = int(base_rev)

        def guard() -> bool:
            try:
                return server.document_revision(path) == want
            except Exception:
                return False

    try:
        preview = {}
        options = {"sync": job, "preview": preview} if sync else {}
        rel = export_pdf(server, path, prog, pt, got_mode, guard=guard, **options)
        stale = False
        if base_rev is not None:
            try:
                stale = server.document_revision(path) != int(base_rev)
            except Exception:
                stale = True
        server.export_update(job, state="done", progress=100, stage="完成",
                             pdf=rel, stale=stale, **preview)
    except Exception as exc:
        server.export_update(job, state="error", stage="失败", error=str(exc))


def export_pdf(server: "MDViewServer", path: Path, progress=None,
               pt: float = PRINT_PT_DEFAULT, on_mode=None, out=None,
               replace: bool = False, unique: bool | None = None,
               guard=None, sync: str = "", preview: dict | None = None) -> str:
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
    path = Path(path).expanduser().resolve()
    if out is None:
        base_target = path.parent / (path.stem + ".pdf")
        if unique is None:
            unique = True
    else:
        base_target = Path(out).expanduser().resolve()
        if unique is None:
            unique = False
    _validate_pdf_target(base_target, path)
    with server._pdf_lock:
        target, _need_backup = server._pdf_target(base_target, bool(unique), replace)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=".wk-pdf-", dir=str(target.parent)))
    staging = staging_dir / "out.pdf"
    final = target
    try:
        url = _print_url(server, path, pt, sync if preview is not None else "")
        data = None
        mode = "cli"
        if not os.environ.get("MDVIEW_NO_CDP"):
            try:
                data = _cdp_pdf(browser, url, pt, note)
                mode = "cdp"
            except Exception as exc:
                note(30, "改用命令行导出（未校验公式排版）：" + str(exc)[:120])
        if on_mode:
            try:
                on_mode(mode)
            except Exception:
                pass
        if data is not None:
            note(94, "写入…")
            staging.write_bytes(data)
        else:
            _cli_pdf(browser, url, staging, note)
        if preview is not None:
            preview["pages"] = _pdf_source_map(staging, sync)
        _verify_pdf(staging)
        with server._pdf_lock:
            if guard is not None and not guard():
                raise RuntimeError("导出期间文档已被修改，结果作废")
            final, need_backup = server._pdf_target(base_target, bool(unique), replace)
            if need_backup and final.exists():
                shutil.copy2(final, final.with_name(final.name + ".bak"))
            os.replace(staging, final)
            server._pdf_outputs.add(str(final))
            if preview is not None:
                preview["stamp"] = _pdf_file_stamp(final)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
    note(100, "完成")
    try:
        return server._relative(final)
    except PermissionError:
        return str(final)


class _QuietHTTPServer(ThreadingHTTPServer):

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


_CLIENT_TTL = 120.0
_LEAVE_GRACE = 6.0
_MAX_BODY_BYTES = 20_000_000
_MAX_RUNNING_EXPORTS = 4
_EXPORT_TTL = 900.0
_CID_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")


class DocumentConflict(RuntimeError):

    def __init__(self, rev: int):
        super().__init__("文档已被其他窗口或编辑器修改")
        self.rev = rev


class MDViewServer:

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.token = secrets.token_urlsafe(24)
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.last_activity = time.monotonic()
        self.stop_requested = False
        self.exports: dict[str, dict] = {}
        self._export_lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._pdf_lock = threading.Lock()
        self._pdf_outputs: set[str] = set()
        self._doc_state: dict[str, dict] = {}
        self._eol: dict[str, str] = {}
        self._ime = None
        self._clients: dict[str, float] = {}
        self._client_lock = threading.Lock()
        self._shutdown_at: float | None = None

    def new_client(self) -> str:
        cid = secrets.token_urlsafe(9)
        now = time.monotonic()
        with self._client_lock:
            self._clients[cid] = now
            self._expire_clients(now)
            self._shutdown_at = None
            self.stop_requested = False
        return cid

    def client_alive(self, cid: str = "") -> None:
        now = time.monotonic()
        with self._client_lock:
            if not cid or not _CID_RE.match(cid) or cid not in self._clients:
                return
            self._clients[cid] = now
            self._shutdown_at = None
            self.stop_requested = False

    def client_gone(self, cid: str = "") -> None:
        now = time.monotonic()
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
        now = time.monotonic()
        with self._client_lock:
            self._expire_clients(now)
            if self._clients:
                return False
            deadline = self._shutdown_at
        with self._export_lock:
            if any(j.get("state") == "running" for j in self.exports.values()):
                return False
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

    def export_start(self, job: str, key: tuple | None = None) -> str | None:
        now = time.monotonic()
        with self._export_lock:
            if key is not None:
                for k, j in self.exports.items():
                    if j.get("state") == "running" and j.get("key") == key:
                        return k
            running = sum(1 for j in self.exports.values() if j.get("state") == "running")
            if running >= _MAX_RUNNING_EXPORTS:
                return None
            self.exports[job] = {"state": "running", "progress": 0, "stage": "准备…",
                                 "pdf": None, "error": None, "mode": None,
                                 "key": key, "t": now}
            for k in [k for k, j in self.exports.items()
                      if k != job and j.get("state") != "running"
                      and now - j.get("t", now) > _EXPORT_TTL]:
                self.exports.pop(k, None)
            return job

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

    def _disk_hash(self, path: Path) -> str:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return ""

    def _sync_state_locked(self, rel: str, path: Path, disk_hash: str | None = None) -> dict:
        st = self._doc_state.get(rel)
        if disk_hash is None:
            disk_hash = self._disk_hash(path)
        if st is None:
            st = {"rev": 0, "hash": disk_hash}
            self._doc_state[rel] = st
        elif disk_hash != st["hash"]:
            st["rev"] += 1
            st["hash"] = disk_hash
            st.pop("writer", None)
        return st

    def document_revision(self, path: Path) -> int:
        rel = self._relative(path)
        with self._save_lock:
            return int(self._sync_state_locked(rel, path)["rev"])

    def document_snapshot(self, path: Path) -> tuple[str, int]:
        rel = self._relative(path)
        with path_lock(path), self._save_lock:
            raw = path.read_bytes()
            self.remember_eol(rel, raw)
            state = self._sync_state_locked(rel, path, hashlib.sha256(raw).hexdigest())
            source = raw.decode("utf-8", errors="replace").lstrip("\ufeff")
            return source.replace("\r\n", "\n").replace("\r", "\n"), int(state["rev"])

    def save_document(self, path: Path, text: str, base: int | None = None,
                      force: bool = False, *, client: str = "", sequence: int | None = None) -> int:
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
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        with path_lock(path), self._save_lock:
            st = self._sync_state_locked(rel, path)
            last_write = st.get("writer")
            sequenced = bool(client) and sequence is not None
            same_writer = sequenced and last_write is not None and last_write["client"] == client
            sequences = st.setdefault("sequences", {})
            seen = sequences.get(client, 0)
            if digest == st["hash"]:
                if sequenced:
                    sequences[client] = max(seen, sequence)
                return int(st["rev"])
            if sequenced and sequence <= seen:
                raise DocumentConflict(int(st["rev"]))
            follows_writer = same_writer and base is not None and last_write["base"] <= base < st["rev"]
            if base is not None and not force and int(base) != st["rev"] and not follows_writer:
                raise DocumentConflict(int(st["rev"]))
            _atomic_write(path, data)
            if sequenced:
                start = last_write["base"] if same_writer else st["rev"]
                st["writer"] = {"client": client, "base": start}
                sequences[client] = sequence
            else:
                st.pop("writer", None)
            st["hash"] = digest
            st["rev"] += 1
            return int(st["rev"])

    def ensure_ime_guard(self) -> None:
        if self._ime is not None:
            return
        try:
            from app.core.ime import ImeGuard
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

    def text_edit_url(self, path: str | Path) -> str:
        self.start()
        rel = self._relative(Path(path).expanduser().resolve())
        return (
            f"{self.base_url}/text?path={urllib.parse.quote(rel)}"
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
        if not raw or "\x00" in raw:
            raise PermissionError("非法路径")
        cand = (self.root / raw).resolve()
        try:
            cand.relative_to(self.root)
        except ValueError:
            raise PermissionError("路径越界")
        if md_only and cand.suffix.lower() not in {".md", ".markdown"}:
            raise PermissionError("只允许处理 Markdown 文件")
        return cand

    def _resolve_asset(self, raw: str) -> Path:
        cand = self._resolve(raw, md_only=False)
        rel_parts = cand.relative_to(self.root).parts
        if any(part.startswith(".") for part in rel_parts):
            raise PermissionError("拒绝访问隐藏文件")
        return cand

    def _resolve_text(self, raw: str) -> Path:
        cand = self._resolve(raw, md_only=False)
        rel_parts = cand.relative_to(self.root).parts
        if any(part.startswith(".") for part in rel_parts):
            raise PermissionError("拒绝访问隐藏文件")
        if cand.suffix.lower() not in TEXT_EDIT_SUFFIXES:
            raise PermissionError("该文件类型不支持文本编辑")
        return cand

    def _pdf_target(self, base: Path, unique: bool, replace: bool) -> tuple[Path, bool]:
        key = str(base)
        if not base.exists() or key in self._pdf_outputs:
            return base, False
        if replace:
            return base, True
        if unique:
            return base.with_name(base.stem + "-export" + base.suffix), False
        raise FileExistsError(f"目标文件已存在，拒绝覆盖：{base}")

    def _note(self) -> None:
        self.last_activity = time.monotonic()

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "WorkKnacksMarkdown/1.0"
            protocol_version = "HTTP/1.1"
            timeout = 65

            def log_message(self, *a) -> None:
                return

            def send_response(self, code, message=None) -> None:
                super().send_response(code, message)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")

            def _request_allowed(self) -> bool:
                port = int(server.httpd.server_address[1]) if server.httpd else 0
                names = ("127.0.0.1", "localhost", "::1")
                host = (self.headers.get("Host") or "").strip().lower()
                allowed_hosts = {f"{n}:{port}" for n in names} | set(names)
                if host not in allowed_hosts:
                    return False
                origin = (self.headers.get("Origin") or "").strip()
                if origin:
                    try:
                        u = urllib.parse.urlparse(origin)
                    except ValueError:
                        return False
                    if u.scheme != "http" or (u.hostname or "").lower() not in names:
                        return False
                    if u.port is not None and u.port != port:
                        return False
                return True

            def do_GET(self) -> None:
                if not self._request_allowed():
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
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
                        p = server._resolve_asset((q.get("path") or [""])[0])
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
                            job.pop("stamp", None)
                            self._json(job)
                        server._note()
                        return
                    if parsed.path == "/pdfpage":
                        token = (q.get("token") or [""])[0]
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        job = server.export_job((q.get("id") or [""])[0])
                        try:
                            number = int((q.get("page") or [""])[0])
                        except ValueError:
                            number = -1
                        if not job or job.get("state") != "done" or not 0 <= number < len(job.get("pages", [])):
                            self.send_error(HTTPStatus.NOT_FOUND)
                            return
                        with server._pdf_lock:
                            path = server._resolve_asset(job["pdf"])
                            if _pdf_file_stamp(path) != job.get("stamp"):
                                self.send_error(HTTPStatus.CONFLICT)
                                return
                            import pymupdf

                            with pymupdf.open(path) as pdf:
                                data = pdf[number].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Cache-Control", "private, max-age=3600")
                        self.end_headers()
                        self.wfile.write(data)
                        server._note()
                        return
                    if parsed.path == "/print":
                        token = (q.get("token") or [""])[0]
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        p = server._resolve((q.get("path") or [""])[0])
                        sync = (q.get("sync") or [""])[0]
                        if sync and not _CID_RE.fullmatch(sync):
                            self.send_error(HTTPStatus.BAD_REQUEST)
                            return
                        self._html(_print_html(p, server, (q.get("fs") or [""])[0], sync))
                        server._note()
                        return
                    if parsed.path == "/text":
                        token = (q.get("token") or [""])[0]
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        p = server._resolve_text((q.get("path") or [""])[0])
                        self._text(p)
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
                if not self._request_allowed():
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                if parsed.path == "/bye":
                    server.client_gone((q.get("c") or [""])[0])
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self.end_headers()
                    return
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype and ctype != "application/json":
                    self.close_connection = True
                    self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                    return
                raw_len = self.headers.get("Content-Length")
                try:
                    length = int(raw_len) if raw_len is not None else 0
                except (TypeError, ValueError):
                    length = -1
                if length < 0:
                    self.close_connection = True
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                if length > _MAX_BODY_BYTES:
                    self.close_connection = True
                    self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                    return
                try:
                    raw = self.rfile.read(length) if length else b""
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    self.close_connection = True
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                if not isinstance(payload, dict):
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
                        used_ids = {html.unescape(value): 1 for _key, fragment, _line in pairs
                                    for value in _ANCHOR_ATTR_RE.findall(fragment)}
                        for i, (key, fragment, line) in enumerate(pairs):
                            anchored = _add_heading_ids(fragment, used_ids)
                            if anchored != fragment:
                                pairs[i] = (block_key(key, anchored), anchored, line)
                        src_lines = text.split("\n")
                        cont = [block_is_continuation(src_lines, ln) for _k, _h, ln in pairs]
                        prev_cont = [bool(i + 1 < len(pairs) and cont[i + 1])
                                     for i in range(len(pairs))]

                        def block_html(h, i):
                            frag = preview_block(h, pt)
                            if cont[i]:
                                frag = _add_block_class(frag, "cont")
                            if prev_cont[i]:
                                frag = _add_block_class(frag, "cont-before", last=True)
                            return frag

                        have = payload.get("have")
                        if isinstance(have, list):
                            fs_tag = f"{pt:g}"
                            left = Counter(str(x) for x in have)
                            keys: list = []
                            lines: list = []
                            blocks: dict = {}
                            for i, (k, h, ln) in enumerate(pairs):
                                flag = ("c" if cont[i] else "") + ("b" if prev_cont[i] else "")
                                pk = "%s@%s%s" % (k, fs_tag, "-" + flag if flag else "")
                                keys.append(pk)
                                lines.append(ln)
                                if left.get(pk, 0) > 0:
                                    left[pk] -= 1
                                else:
                                    blocks[pk] = '<div class="blk" data-k="%s">%s</div>' % (
                                        pk, block_html(h, i))
                            response = {"keys": keys, "lines": lines, "blocks": blocks}
                            if _GLOBAL_DEF_RE.search(text):
                                response["locations"] = _source_fragments(text, server.root, rel)
                            self._json(response)
                        else:
                            self._json({"html": "\n".join(
                                block_html(h, i) for i, (_k, h, _l) in enumerate(pairs))})
                        return
                    if parsed.path in ("/save", "/textsave"):
                        token = str(payload.get("token") or "")
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        raw_path = str(payload.get("path") or "")
                        p = server._resolve_text(raw_path) if parsed.path == "/textsave" else server._resolve(raw_path)
                        base = payload.get("base")
                        base_rev = None
                        if base is not None:
                            try:
                                if isinstance(base, bool) or not isinstance(base, (int, str)):
                                    raise ValueError
                                base_rev = int(base)
                            except (TypeError, ValueError):
                                self.send_error(HTTPStatus.BAD_REQUEST)
                                return
                        cid = str(payload.get("c") or "")
                        sequence = payload.get("seq")
                        if sequence is not None and (type(sequence) is not int or sequence < 1 or
                                                     base_rev is None or base_rev < 0 or not _CID_RE.fullmatch(cid)):
                            self.send_error(HTTPStatus.BAD_REQUEST)
                            return
                        text = payload.get("text")
                        if not isinstance(text, str):
                            self.send_error(HTTPStatus.BAD_REQUEST)
                            return
                        try:
                            rev = server.save_document(
                                p, text, base=base_rev, force=payload.get("force") is True,
                                client=cid, sequence=sequence)
                        except DocumentConflict as exc:
                            if payload.get("bye"):
                                server.client_gone(cid)
                            self._json({"ok": False, "error": "conflict", "rev": exc.rev},
                                       code=HTTPStatus.CONFLICT)
                            return
                        if payload.get("bye"):
                            server.client_gone(cid)
                            self.send_response(HTTPStatus.NO_CONTENT)
                            self.end_headers()
                            return
                        server.client_alive(cid)
                        self._json({"ok": True, "rev": rev})
                        return
                    if parsed.path == "/export":
                        token = str(payload.get("token") or "")
                        if not secrets.compare_digest(token, server.token):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        p = server._resolve(str(payload.get("path") or ""))
                        pt = clamp_pt(payload.get("fs"))
                        base = payload.get("base")
                        base_rev = None
                        if base is not None and not isinstance(base, bool):
                            try:
                                base_rev = int(base)
                            except (TypeError, ValueError):
                                self.send_error(HTTPStatus.BAD_REQUEST)
                                return
                        if base_rev is not None:
                            try:
                                current = server.document_revision(p)
                            except OSError:
                                current = None
                            if current is not None and current != base_rev:
                                self._json({"ok": False, "error": "conflict",
                                            "rev": current}, code=HTTPStatus.CONFLICT)
                                return
                        job = secrets.token_urlsafe(9)
                        sync = payload.get("sync") is True
                        registered = server.export_start(
                            job, key=(str(p), f"{pt:g}", base_rev, sync))
                        if registered is None:
                            self._json({"ok": False, "error": "导出任务过多，请稍后再试"},
                                       code=HTTPStatus.TOO_MANY_REQUESTS)
                            return
                        if registered == job:
                            threading.Thread(
                                target=_run_export_job,
                                args=(server, job, p, pt, base_rev, sync),
                                daemon=True).start()
                        self._json({"ok": True, "job": registered})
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
                rel = server._relative(path)
                title = html.escape(path.name)
                cid = server.new_client()
                if is_edit:
                    source, rev = server.document_snapshot(path)
                    server.ensure_ime_guard()
                    body = _fill_template(
                        EDITOR_TEMPLATE, TITLE=title, CSS=BASE_CSS, PAPER_CSS=preview_css(),
                        HIGHLIGHT=highlight_block(), MATHJAX=mathjax_block(svg=True, typeset=False),
                        REL=_js_json(rel), TOK=_js_json(server.token), CID=_js_json(cid), REV=str(rev),
                        FSOPTS=print_pt_options(), FSLABEL=_js_json(print_pt_labels()),
                        FSDEF=f"{PRINT_PT_DEFAULT:g}", FSMIN=f"{PRINT_PT_MIN:g}", FSMAX=f"{PRINT_PT_MAX:g}",
                        FSLADDER=_js_json([pt for pt, _n in _PRINT_PT_LADDER]), SRC=_js_json(source),
                        ABS_TEXT=html.escape(str(path)), ABS_JS=_js_json(str(path)), EXTRA=EXTRA_JS,
                    )
                else:
                    source = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
                    body = _fill_template(
                        VIEW_TEMPLATE, TITLE=title, CSS=BASE_CSS, PAPER_CSS=view_css(),
                        HIGHLIGHT=highlight_block(), MATHJAX=mathjax_block(svg=True),
                        REL=_js_json(rel), CID=_js_json(cid), SRC=_js_json(source),
                    )
                self._html(body)

            def _text(self, path: Path) -> None:
                rel = server._relative(path)
                title = html.escape(path.name)
                cid = server.new_client()
                source, rev = server.document_snapshot(path)
                server.ensure_ime_guard()
                body = _fill_template(
                    TEXT_EDITOR_TEMPLATE, TITLE=title, REL=_js_json(rel), TOK=_js_json(server.token),
                    CID=_js_json(cid), REV=str(rev), SRC=_js_json(source),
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
                suffix = path.suffix.lower()
                ctype, _ = mimetypes.guess_type(path.name)
                extra: list[tuple[str, str]] = []
                if suffix in ACTIVE_DOWNLOAD_SUFFIXES:
                    ctype = "application/octet-stream"
                    extra.append(("Content-Disposition",
                                  f"attachment; filename*=UTF-8''{urllib.parse.quote(path.name)}"))
                elif suffix in (".svg", ".svgz"):
                    ctype = "image/svg+xml"
                    extra.append(("Content-Security-Policy", "sandbox"))
                elif suffix == ".pdf":
                    ctype = "application/pdf"
                elif suffix in _TEXT_INLINE_SUFFIXES:
                    ctype = "text/plain; charset=utf-8"
                else:
                    ctype = ctype or "application/octet-stream"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                for name, value in extra:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def _html(self, text: str) -> None:
                raw = text.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", _DOC_CSP)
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
        opened = False
        try:
            from app.desktop import open_blocking
            opened = open_blocking(url, title="WorkKnacks Markdown", close_on_ctrl_w=True)
        except Exception:
            opened = False
        if not opened:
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


def md_to_pdf(md_path: str | Path, output_path: str | Path | None = None,
              replace: bool = False) -> Path:
    source = Path(md_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(str(source))
    if source.suffix.lower() not in {".md", ".markdown"}:
        raise ValueError(f"只支持 .md / .markdown 源文件: {source}")
    target: Path | None = None
    if output_path is not None:
        target = Path(output_path).expanduser().resolve()
        _validate_pdf_target(target, source)
        if target.exists() and not replace:
            raise FileExistsError(
                f"目标文件已存在，拒绝静默覆盖（如确需覆盖请显式 replace=True）：{target}")
        target.parent.mkdir(parents=True, exist_ok=True)
    server = MDViewServer(source.parent).start()
    try:
        rel = export_pdf(server, source, out=target, replace=replace,
                         unique=target is None)
        final = Path(rel)
        if not final.is_absolute():
            final = (server.root / rel).resolve()
    finally:
        server.stop()
    return final


if __name__ == "__main__":
    raise SystemExit(main())
