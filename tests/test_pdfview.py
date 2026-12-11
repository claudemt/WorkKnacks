from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from app.library import md as mdview
from app.library import pdfview


@pytest.fixture
def root(tmp_path):
    (tmp_path / "paper.pdf").write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")
    (tmp_path / "note.txt").write_text("hello\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def viewer(root):
    srv = pdfview.PDFViewServer(str(root)).start()
    try:
        yield srv
    finally:
        srv.stop()


def _get(url: str, headers: dict | None = None, expect: int = 200):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code != expect:
            raise
        return exc.code, dict(exc.headers), b""


def test_viewer_requires_token_and_serves_minimal_page(root, viewer):
    url = viewer.view_url(root / "paper.pdf")
    assert "/view?path=paper.pdf&token=" in url
    status, headers, body = _get(url)
    assert status == 200
    html = body.decode("utf-8")
    assert 'id="viewer"' in html
    assert "WKPdfViewer.mount" in html
    assert "/static/pdf-viewer.css" in html
    assert "standalone: true" in html
    assert "const ABS_PATH =" in html
    assert "pdf-toast" in html
    assert "__PDF_URL__" not in html and "__TITLE__" not in html and "__ABS_PATH__" not in html
    assert "paper.pdf" in html
    assert "Content-Security-Policy" in headers

    q = urllib.parse.quote(viewer.token)
    assert _get(f"{viewer.base_url}/view?path=paper.pdf", expect=403)[0] == 403
    assert _get(f"{viewer.base_url}/file?path=paper.pdf", expect=403)[0] == 403
    assert _get(f"{viewer.base_url}/view?path=note.txt&token={q}", expect=403)[0] == 403
    assert _get(f"{viewer.base_url}/file?path=..%2Fsecret.pdf&token={q}", expect=403)[0] == 403
    assert _get(f"{viewer.base_url}/view?path=missing.pdf&token={q}", expect=404)[0] == 404


def test_pdf_streaming_supports_ranges(root, viewer):
    data = (root / "paper.pdf").read_bytes()
    q = urllib.parse.quote(viewer.token)
    url = f"{viewer.base_url}/file?path=paper.pdf&token={q}"
    status, headers, body = _get(url)
    assert status == 200
    assert headers.get("Content-Type", "").startswith("application/pdf")
    assert headers.get("Accept-Ranges") == "bytes"
    assert body == data

    status, headers, body = _get(url, {"Range": "bytes=0-7"}, expect=206)
    assert status == 206
    assert body == data[:8]
    assert headers.get("Content-Range") == f"bytes 0-7/{len(data)}"

    status, headers, body = _get(url, {"Range": "bytes=9-"}, expect=206)
    assert body == data[9:]
    assert headers.get("Content-Range") == f"bytes 9-{len(data) - 1}/{len(data)}"

    status, headers, body = _get(url, {"Range": "bytes=99999-"}, expect=416)
    assert status == 416
    assert headers.get("Content-Range") == f"bytes */{len(data)}"

    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=20) as resp:
        assert resp.status == 200
        assert int(resp.headers["Content-Length"]) == len(data)
        assert resp.read() == b""


def test_static_assets_and_traversal(viewer):
    status, headers, body = _get(f"{viewer.base_url}/static/pdf-viewer.js")
    assert status == 200 and b"WKPdfViewer" in body
    assert headers.get("Cache-Control") == "no-cache"
    status, headers, body = _get(f"{viewer.base_url}/static/pdf-viewer.css")
    assert status == 200 and b".pdf-toolbar" in body
    assert headers.get("Content-Type", "").startswith("text/css")
    status, _headers, body = _get(f"{viewer.base_url}/static/vendor/pdfjs/pdf.min.js")
    assert status == 200 and len(body) > 10000
    status, _headers, _body = _get(
        f"{viewer.base_url}/static/vendor/pdfjs/%2e%2e/%2e%2e/%2e%2e/%2e%2e/app.js",
        expect=404,
    )
    assert status == 404


def test_viewer_url_rejects_non_pdf(root, viewer):
    with pytest.raises(PermissionError):
        viewer.view_url(root / "note.txt")


def test_client_leave_schedules_shutdown(root, viewer):
    status, _headers, body = _get(viewer.view_url(root / "paper.pdf"))
    assert status == 200
    import json
    import re
    match = re.search(r'const CID = (".*?");', body.decode("utf-8"))
    assert match
    cid = json.loads(match.group(1))
    assert cid in viewer._clients
    assert not viewer.should_stop(3600)
    status, _headers, _body = _get(f"{viewer.base_url}/leave?c={urllib.parse.quote(cid)}", expect=204)
    assert status == 204
    assert not viewer._clients
    assert viewer._shutdown_at is not None
    assert not viewer.should_stop(3600)
    with viewer._client_lock:
        viewer._shutdown_at = time.monotonic() - 1
    assert viewer.should_stop(3600)


@pytest.mark.skipif(mdview._find_browser() is None, reason="本机没有 Chrome/Edge")
def test_arrow_keys_turn_pages(root, viewer):
    browser_api = pytest.importorskip("playwright.sync_api")
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = root / "multi.pdf"
    doc = pymupdf.open()
    for index in range(3):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Page {index + 1}", fontsize=24)
    doc.save(str(pdf_path))
    doc.close()

    with browser_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=mdview._find_browser(), headless=True)
        page = browser.new_page(viewport={"width": 900, "height": 700})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(viewer.view_url(pdf_path))
        page.locator(".pdf-page-input:not([disabled])").wait_for(timeout=20000)
        page_input = page.locator(".pdf-page-input")
        prev_button = page.locator('.pdf-tb-btn[data-action="prev"]')
        next_button = page.locator('.pdf-tb-btn[data-action="next"]')

        assert page_input.input_value() == "1"
        assert prev_button.is_disabled() and not next_button.is_disabled()

        page.keyboard.press("ArrowRight")
        assert page_input.input_value() == "2"
        assert not prev_button.is_disabled() and not next_button.is_disabled()

        page.keyboard.press("ArrowRight")
        assert page_input.input_value() == "3"
        assert next_button.is_disabled()

        page.keyboard.press("ArrowRight")
        assert page_input.input_value() == "3"

        page.keyboard.press("ArrowLeft")
        assert page_input.input_value() == "2"

        page.keyboard.press("Home")
        assert page_input.input_value() == "1"
        page.keyboard.press("ArrowLeft")
        assert page_input.input_value() == "1"

        page.keyboard.press("End")
        assert page_input.input_value() == "3"
        page_input.focus()
        page.keyboard.press("ArrowLeft")
        assert page_input.input_value() == "3"
        assert not errors
        browser.close()
