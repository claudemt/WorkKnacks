from __future__ import annotations

import argparse
import html
import json
import mimetypes
import re
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

__version__ = "1.1.1"
__all__ = ["main", "PDFViewServer", "__version__"]

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
_CLIENT_TTL = 180.0
_LEAVE_GRACE = 6.0
_CID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_DOC_CSP = (
    "default-src 'self'; img-src 'self' data: blob:; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; "
    "object-src 'none'; base-uri 'none'; form-action 'none'"
)

VIEWER_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="/static/pdf-viewer.css">
<style>
html,body{height:100%;margin:0;overflow:hidden;background:#e6e8eb}
#viewer{width:100%;height:100vh}
@media(prefers-color-scheme:dark){html,body{background:#171a1e}}
</style></head>
<body>
<main id="viewer" class="pdf-body" aria-label="__TITLE__"></main>
<div id="pdf-toast" class="pdf-toast" role="status" aria-live="polite" hidden></div>
<script src="/static/pdf-viewer.js"></script>
<script>
const PDF_URL = __PDF_URL__;
const CID = __CID__;
const ABS_PATH = __ABS_PATH__;
window.WKPdfViewer.mount(document.getElementById('viewer'), PDF_URL, { standalone: true });
(function(){
  var toastTimer = 0;
  function toast(message){
    var node = document.getElementById('pdf-toast');
    if (!node) return;
    node.textContent = message;
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function(){ node.hidden = true; }, 1800);
  }
  async function copyAbsPath(){
    var ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(ABS_PATH);
        ok = true;
      }
    } catch (_) {}
    if (!ok) {
      var area = document.createElement('textarea');
      area.value = ABS_PATH;
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
      area.remove();
    }
    toast(ok ? '已复制 PDF 路径' : '复制失败：' + ABS_PATH);
  }
  document.addEventListener('keydown', function(event){
    if (event.ctrlKey || event.metaKey || !event.altKey || !event.shiftKey) return;
    if ((event.key || '').toLowerCase() !== 'c') return;
    event.preventDefault();
    copyAbsPath();
  });
  function ping(){
    fetch('/ping?c=' + encodeURIComponent(CID), {cache: 'no-store'}).catch(function(){});
  }
  function leave(){
    var url = '/leave?c=' + encodeURIComponent(CID);
    if (navigator.sendBeacon) {
      try { navigator.sendBeacon(url); return; } catch (_) {}
    }
    try { fetch(url, {method: 'POST', keepalive: true}).catch(function(){}); } catch (_) {}
  }
  setInterval(ping, 3000);
  ping();
  window.addEventListener('pagehide', leave);
  window.addEventListener('pageshow', function(e){ if (e && e.persisted) ping(); });
})();
</script>
</body></html>
"""


class _QuietHTTPServer(ThreadingHTTPServer):

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class PDFViewServer:

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.token = secrets.token_urlsafe(24)
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.last_activity = time.monotonic()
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
        return cid

    def client_alive(self, cid: str = "") -> None:
        if not cid or not _CID_RE.match(cid):
            return
        now = time.monotonic()
        with self._client_lock:
            self._clients[cid] = now
            self._expire_clients(now)
            self._shutdown_at = None

    def client_gone(self, cid: str = "") -> None:
        now = time.monotonic()
        with self._client_lock:
            if cid:
                self._clients.pop(cid, None)
            self._expire_clients(now)
            if not self._clients:
                self._shutdown_at = now + _LEAVE_GRACE

    def _expire_clients(self, now: float) -> None:
        stale = [key for key, stamp in self._clients.items() if now - stamp > _CLIENT_TTL]
        for key in stale:
            self._clients.pop(key, None)
        if stale and not self._clients and self._shutdown_at is None:
            self._shutdown_at = now + _LEAVE_GRACE

    def should_stop(self, idle: float = 3600.0) -> bool:
        now = time.monotonic()
        with self._client_lock:
            self._expire_clients(now)
            if self._clients:
                return False
            deadline = self._shutdown_at
        if deadline is not None:
            return now >= deadline
        return now - self.last_activity > idle

    def _note(self) -> None:
        self.last_activity = time.monotonic()

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2] if self.httpd else ("", 0)
        return f"http://{host}:{port}"

    def start(self) -> "PDFViewServer":
        if self.httpd:
            return self
        handler = self._make_handler()
        self.httpd = _QuietHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True, name="workknacks-pdf-viewer"
        )
        self.thread.start()
        return self

    def stop(self) -> None:
        if self.httpd:
            try:
                self.httpd.shutdown()
            finally:
                self.httpd.server_close()
        self.httpd = None

    def _relative(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            raise PermissionError("文件必须位于根目录内")

    def view_url(self, path: str | Path) -> str:
        self.start()
        target = Path(path).expanduser().resolve()
        rel = self._relative(target)
        if target.suffix.lower() != ".pdf":
            raise PermissionError("只支持 PDF 文件")
        return (
            f"{self.base_url}/view?path={urllib.parse.quote(rel)}"
            f"&token={urllib.parse.quote(self.token)}"
        )

    def _resolve_pdf(self, raw: str) -> Path:
        if not raw or "\x00" in raw:
            raise PermissionError("非法路径")
        cand = (self.root / raw).resolve()
        try:
            cand.relative_to(self.root)
        except ValueError:
            raise PermissionError("路径越界")
        if cand.suffix.lower() != ".pdf":
            raise PermissionError("只允许访问 PDF 文件")
        if not cand.is_file():
            raise FileNotFoundError(raw)
        return cand

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "WorkKnacksPDF/1.0"
            protocol_version = "HTTP/1.1"
            timeout = 65

            def log_message(self, *args) -> None:
                return

            def send_response(self, code, message=None) -> None:
                super().send_response(code, message)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")

            def _request_allowed(self) -> bool:
                port = int(server.httpd.server_address[1]) if server.httpd else 0
                names = ("127.0.0.1", "localhost", "::1")
                host = (self.headers.get("Host") or "").strip().lower()
                allowed_hosts = {f"{name}:{port}" for name in names} | set(names)
                if host not in allowed_hosts:
                    return False
                origin = (self.headers.get("Origin") or "").strip()
                if origin:
                    try:
                        parsed = urllib.parse.urlparse(origin)
                    except ValueError:
                        return False
                    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in names:
                        return False
                    if parsed.port is not None and parsed.port != port:
                        return False
                return True

            def _token_ok(self, token: str) -> bool:
                return bool(token) and secrets.compare_digest(token, server.token)

            def _html(self, body: str) -> None:
                raw = body.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", _DOC_CSP)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _empty(self, code: int) -> None:
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _static(self, rel: str) -> None:
                if rel == "pdf-viewer.js":
                    target = (WEB_DIR / "pdf-viewer.js").resolve()
                elif rel == "pdf-viewer.css":
                    target = (WEB_DIR / "pdf-viewer.css").resolve()
                elif rel.startswith("vendor/pdfjs/"):
                    base = (WEB_DIR / "vendor" / "pdfjs").resolve()
                    sub = urllib.parse.unquote(rel[len("vendor/pdfjs/"):])
                    target = (base / sub).resolve()
                    try:
                        target.relative_to(base)
                    except ValueError:
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                if not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                try:
                    data = target.read_bytes()
                except OSError:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                if target.suffix.lower() == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif target.suffix.lower() == ".css":
                    ctype = "text/css; charset=utf-8"
                own_asset = target.parent == WEB_DIR
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache" if own_asset else "public, max-age=86400")
                self.end_headers()
                self.wfile.write(data)

            def _pdf(self, target: Path, head_only: bool = False) -> None:
                try:
                    size = target.stat().st_size
                except OSError:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                start = 0
                end = size - 1
                status = HTTPStatus.OK
                partial = False
                header = (self.headers.get("Range") or "").strip()
                if header and size > 0:
                    match = _RANGE_RE.match(header)
                    if match:
                        first, last = match.groups()
                        if first == "" and last == "":
                            match = None
                        elif first == "":
                            count = int(last)
                            if count <= 0:
                                match = None
                            else:
                                start = max(0, size - count)
                                end = size - 1
                                partial = True
                        else:
                            start = int(first)
                            end = min(int(last), size - 1) if last else size - 1
                            if start >= size or end < start:
                                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                                self.send_header("Content-Range", f"bytes */{size}")
                                self.send_header("Content-Length", "0")
                                self.end_headers()
                                return
                            partial = True
                if size == 0:
                    start = 0
                    end = -1
                length = max(0, end - start + 1)
                if partial:
                    status = HTTPStatus.PARTIAL_CONTENT
                self.send_response(status)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Disposition",
                    f"inline; filename*=UTF-8''{urllib.parse.quote(target.name)}",
                )
                self.end_headers()
                if head_only or length == 0:
                    return
                remaining = length
                try:
                    with target.open("rb") as handle:
                        handle.seek(start)
                        while remaining > 0:
                            chunk = handle.read(min(65536, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return

            def do_HEAD(self) -> None:
                if not self._request_allowed():
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                try:
                    if parsed.path == "/file":
                        if not self._token_ok((q.get("token") or [""])[0]):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        target = server._resolve_pdf((q.get("path") or [""])[0])
                        self._pdf(target, head_only=True)
                        server._note()
                        return
                    self.send_error(HTTPStatus.NOT_FOUND)
                except PermissionError:
                    self.send_error(HTTPStatus.FORBIDDEN)
                except FileNotFoundError:
                    self.send_error(HTTPStatus.NOT_FOUND)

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
                        self._empty(HTTPStatus.NO_CONTENT)
                        return
                    if parsed.path == "/favicon.ico":
                        self._empty(HTTPStatus.NO_CONTENT)
                        return
                    if parsed.path == "/leave":
                        server.client_gone((q.get("c") or [""])[0])
                        self._empty(HTTPStatus.NO_CONTENT)
                        return
                    if parsed.path.startswith("/static/"):
                        self._static(parsed.path[len("/static/"):])
                        return
                    if parsed.path == "/file":
                        if not self._token_ok((q.get("token") or [""])[0]):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        target = server._resolve_pdf((q.get("path") or [""])[0])
                        self._pdf(target)
                        server._note()
                        return
                    if parsed.path in ("/", "/view"):
                        if not self._token_ok((q.get("token") or [""])[0]):
                            self.send_error(HTTPStatus.FORBIDDEN)
                            return
                        target = server._resolve_pdf((q.get("path") or [""])[0])
                        rel = server._relative(target)
                        cid = server.new_client()
                        pdf_url = (
                            f"/file?path={urllib.parse.quote(rel)}"
                            f"&token={urllib.parse.quote(server.token)}"
                        )
                        body = (
                            VIEWER_TEMPLATE
                            .replace("__TITLE__", html.escape(target.name))
                            .replace("__PDF_URL__", json.dumps(pdf_url, ensure_ascii=False).replace("</", "<\\/"))
                            .replace("__ABS_PATH__", json.dumps(str(target), ensure_ascii=False).replace("</", "<\\/"))
                            .replace("__CID__", json.dumps(cid))
                        )
                        self._html(body)
                        server._note()
                        return
                    self.send_error(HTTPStatus.NOT_FOUND)
                except PermissionError:
                    self.send_error(HTTPStatus.FORBIDDEN)
                except FileNotFoundError:
                    self.send_error(HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:
                if not self._request_allowed():
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                if parsed.path == "/leave":
                    server.client_gone((q.get("c") or [""])[0])
                    self._empty(HTTPStatus.NO_CONTENT)
                    return
                self.send_error(HTTPStatus.NOT_FOUND)

        return Handler


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="workknacks --pdf", description="WorkKnacks PDF 预览器"
    )
    ap.add_argument("file", nargs="?", help="要打开的 .pdf 文件")
    ap.add_argument("--stay", action="store_true", help="标签页关闭后进程仍挂起，Ctrl+C 退出")
    ap.add_argument("--no-open", action="store_true", help="启动服务但不弹浏览器（调试用）")
    ap.add_argument("--idle", type=float, default=3600.0, help="无心跳多少秒后自动退出(默认 3600)")
    ap.add_argument("--print-url", action="store_true", help="把打开地址打印到终端")
    ap.add_argument("--version", action="version", version=f"WorkKnacks PDF {__version__}")
    args = ap.parse_args(argv)

    if not args.file:
        ap.print_help()
        return 2
    file_path = Path(args.file).expanduser().resolve()
    if not file_path.exists():
        print(f"[错误] 文件不存在: {file_path}", file=sys.stderr)
        return 1
    if file_path.suffix.lower() != ".pdf":
        print(f"[错误] 只支持 .pdf: {file_path}", file=sys.stderr)
        return 1

    server = PDFViewServer(file_path.parent).start()
    try:
        url = server.view_url(file_path)
        if args.print_url or args.no_open:
            print(url, flush=True)
        if args.no_open:
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
        else:
            opened = False
            try:
                from app.desktop import open_blocking
                opened = open_blocking(url, title="WorkKnacks PDF", close_on_ctrl_w=True)
            except Exception:
                opened = False
            if not opened:
                webbrowser.open(url)
                if args.stay:
                    try:
                        while True:
                            time.sleep(3600)
                    except KeyboardInterrupt:
                        pass
                else:
                    while not server.should_stop(args.idle):
                        time.sleep(0.5)
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
