from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
import uuid
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"
RUNTIME_DIR = Path(os.environ.get("WORKKNACKS_RUNTIME_DIR") or (BASE_DIR / "runtime"))
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
HOST = os.environ.get("WORKKNACKS_HOST", "127.0.0.1")
PORT = int(os.environ.get("WORKKNACKS_PORT", "8758") or 8758)
DOCS_ROOT = Path(__file__).resolve().parent / "docs"

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app import __version__
from app.agent.agent import ProjectAgent
from app.agent.chat_api import AIChatService, AiRun
from app.agent.skills import _frontmatter, _valid_skill_name, project_skills_dir
from app.core.config import config
from app.core.osutils import close_folder_picker, move_no_clobber, pick_folder, reveal_path, warm_folder_picker
from app.core.pipeline import estimate_job
from app.core.project_paths import ProjectPaths
from app.core.usage import UsageLedger
from app.core.workspace import ProjectWorkspace
from app.library.ai_note import generate_note
from app.library.archive import (
    archive_part_merge,
    archive_pdf,
    archive_supplement,
    rename_archived_entry,
)
from app.library.artifacts import ArtifactLayout, artifact_relpath, create_manual_note
from app.library.biblio import export_bibtex, write_citation_bundle
from app.library.entry import Creator, LibraryEntry, normalize_doi
from app.library.fetch import MetadataFetcher, extract_doi
from app.library.history import HistoryStore
from app.library.index import LibraryIndex
from app.library.md import (
    ACTIVE_DOWNLOAD_SUFFIXES,
    MDViewServer,
    TEXT_EDIT_SUFFIXES,
    md_to_pdf,
)
from app.library.operations import has_parsed_latex, parse_document, translate_document
from app.library.pdf_safety import iter_pdf_files, windows_path_units
from app.library.recovery import MetadataRecoveryService
from app.library.rename import validate_windows_file_name
from app.library.scan import scan_project
from app.providers import registry

logger = logging.getLogger("workknacks")

WEB_BUILD = __version__

LOCAL_SESSION_TOKEN = secrets.token_urlsafe(32)
SESSION_TOKEN_FILE = RUNTIME_DIR / "session.token"
LOCAL_SESSION_COOKIE = "wkn_session"
LOCAL_TOKEN_HEADER = "x-workknacks-token"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
OPEN_API_PATHS = frozenset({"/api/version"})


ITEM_TYPES = [
    "journalArticle", "preprint", "conferencePaper", "book", "bookSection",
    "thesis", "report", "document",
]
FORM_FIELDS = (
    "title", "item_type", "year", "publication", "publisher",
    "doi", "arxiv", "isbn", "edition", "place", "language", "tags",
)
FIELD_LABELS = {
    "title": "标题", "item_type": "类型", "year": "年份",
    "publication": "期刊/出处", "publisher": "出版社", "doi": "DOI",
    "arxiv": "arXiv", "isbn": "ISBN", "edition": "版本", "place": "出版地",
    "language": "语言", "tags": "Tags", "authors": "作者", "abstract": "摘要",
}
READING_STATUSES = ["unread", "read", "deep-read"]
TRANSLATION_PROVIDERS = [("deepl_oneshot", "DeepL")]
TRANSLATION_PROVIDER_NAMES = dict(TRANSLATION_PROVIDERS)
TARGET_LANGS = [("zh-Hans", "中文"), ("en", "English")]
ESTIMATE_CONFIRM_CHUNKS = 50
ENGINES = [("arxiv", "arXiv 源码"), ("mineru", "MinerU")]
GENERATED_PARTS = frozenset({"parsed", "translations", "notes", "read"})
MEDIA_EXTS = {".mp3", ".wav", ".m4a", ".mp4", ".mkv", ".mov", ".webm"}
TEXT_EXTS = TEXT_EDIT_SUFFIXES | {".md", ".markdown"}
EDIT_TEXT_EXTS = TEXT_EDIT_SUFFIXES
TRANSLATE_EXTS = frozenset({".pdf", ".md", ".markdown", ".txt", ".tex"})
TRANSLATE_TEXT_EXTS = frozenset({".txt", ".tex"})
MAX_TEXT_BYTES = 2 * 1024 * 1024


def _creator_line(creator: Creator) -> str:
    return f"{creator.family}, {creator.given}".strip(", ") if creator.given else creator.family


def _creator_key(creator: Creator) -> tuple[str, str, str]:
    return (
        creator.family.strip().casefold(),
        creator.given.strip().casefold(),
        creator.creator_type.strip().casefold(),
    )


def _form_values_from_entry(entry: LibraryEntry) -> dict[str, str]:
    return {
        "title": str(entry.title or ""),
        "item_type": str(entry.item_type or ""),
        "year": "" if entry.year in (None, "") else str(entry.year),
        "publication": str(entry.publication_title or ""),
        "publisher": str(entry.publisher or ""),
        "doi": str(entry.doi or ""),
        "arxiv": str(entry.arxiv_id or ""),
        "isbn": str(entry.isbn or ""),
        "edition": str(entry.edition or ""),
        "place": str(entry.place or ""),
        "language": str(entry.language or ""),
        "tags": ", ".join(entry.tags),
        "authors": "\n".join(_creator_line(c) for c in entry.authors),
        "abstract": str(entry.abstract or ""),
    }


def _collect_creators(base_creators: list[Creator], authors_text: str) -> list[Creator]:
    editors = {
        _creator_key(c): c for c in base_creators
        if c.creator_type not in {"author", "creator"}
    }
    creators: list[Creator] = []
    seen: set[tuple[str, str, str]] = set()
    for line in str(authors_text or "").splitlines():
        text = line.strip()
        if not text:
            continue
        creator = Creator.from_any(text)
        key = _creator_key(creator)
        if key in editors or key in seen:
            continue
        seen.add(key)
        creators.append(creator)
    for key, creator in editors.items():
        if key not in seen:
            creators.append(creator)
    return creators


def _entry_from_form(base_entry: LibraryEntry, form: dict[str, Any]) -> LibraryEntry:
    entry = LibraryEntry.from_dict(base_entry.to_dict())
    values = form or {}

    def text(key: str) -> str:
        return str(values.get(key, "") or "").strip()

    entry.title = text("title")
    entry.item_type = text("item_type") or "document"
    year = text("year")
    entry.year = int(year) if year.isdigit() and len(year) == 4 else (year or None)
    entry.publication_title = text("publication")
    entry.publisher = text("publisher")
    entry.place = text("place")
    entry.edition = text("edition")
    entry.isbn = text("isbn")
    entry.doi = text("doi")
    entry.arxiv_id = text("arxiv")
    entry.language = text("language")
    entry.tags = [
        tag.strip()
        for tag in text("tags").replace("，", ",").split(",")
        if tag.strip()
    ]
    entry.creators = _collect_creators(list(entry.creators), str(values.get("authors", "") or ""))
    entry.abstract = str(values.get("abstract", "") or "")
    entry.reading_status = text("reading_status") or entry.reading_status or "unread"
    return entry


_LOG_LOCK = threading.Lock()
_LOG_RING: deque[str] = deque(maxlen=400)
_LOG_FILE = RUNTIME_DIR / "workknacks.log"


def _log(message: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}"
    with _LOG_LOCK:
        _LOG_RING.append(line)
        try:
            with _LOG_FILE.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass


class _LogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _log(f"{record.name} · {record.getMessage()}")
        except Exception:
            pass


def install_log_handler() -> None:
    root = logging.getLogger()
    if not any(isinstance(handler, _LogHandler) for handler in root.handlers):
        handler = _LogHandler()
        handler.setFormatter(logging.Formatter("%(name)s · %(message)s"))
        root.addHandler(handler)


class Job:
    def __init__(self, kind: str, total: int = 0):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.total = total
        self.done = 0
        self.status = "running"
        self.message = "准备中…"
        self.log: deque[str] = deque(maxlen=200)
        self.result: Any = None
        self.error = ""
        self.cancel_event = threading.Event()
        self.created = time.time()
        self._lock = threading.RLock()

    def update(self, *, done: int | None = None, total: int | None = None, message: str | None = None) -> None:
        with self._lock:
            if done is not None:
                self.done = done
            if total is not None:
                self.total = total
            if message is not None:
                self.message = message

    def add_log(self, text: str) -> None:
        with self._lock:
            self.log.append(f"[{datetime.now():%H:%M:%S}] {text}")

    def finish(self, status: str, message: str = "", *, result: Any = None, error: str = "") -> None:
        with self._lock:
            self.status = status
            if message:
                self.message = message
                self.log.append(f"[{datetime.now():%H:%M:%S}] {message}")
            if result is not None:
                self.result = result
            if error:
                self.error = error

    def to_dict(self, after_log: int = 0) -> dict[str, Any]:
        with self._lock:
            logs = list(self.log)
            return {
                "id": self.id,
                "kind": self.kind,
                "status": self.status,
                "done": self.done,
                "total": self.total,
                "message": self.message,
                "log": logs[after_log:],
                "log_count": len(logs),
                "result": self.result,
                "error": self.error,
            }


_JOBS: dict[str, Job] = {}
_JOBS_LOCK = threading.RLock()


def _start_job(kind: str, target, *, total: int = 0) -> Job:
    job = Job(kind, total=total)
    with _JOBS_LOCK:
        finished = [key for key, value in _JOBS.items() if value.status != "running"]
        for key in finished[:-40]:
            _JOBS.pop(key, None)
        _JOBS[job.id] = job

    def runner() -> None:
        try:
            target(job)
        except Exception as exc:
            logger.exception("任务失败：%s", kind)
            job.add_log(str(exc))
            job.finish("error", str(exc), error=str(exc))
        else:
            if job.status == "running":
                job.finish("done", "任务已结束")

    threading.Thread(target=runner, daemon=True, name=f"wk-job-{kind}-{job.id}").start()
    return job


class AppState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.root: Path | None = None
        self.workspace: ProjectWorkspace | None = None
        self.index: LibraryIndex | None = None
        self.history: HistoryStore | None = None
        self.agent: ProjectAgent | None = None
        self.md_server: MDViewServer | None = None
        self.generation = 0
        self.info_fetch: dict[str, Any] = {}
        self.info_report: dict[str, Any] = {}
        self.ai_runs: dict[str, AiRun] = {}
        self.active_run: AiRun | None = None


state = AppState()
_PENDING_START_DIR: str | None = None
_INITIAL_CHECKED = False


def _project_summary() -> dict[str, Any] | None:
    with state.lock:
        if not state.root:
            return None
        can_undo = False
        undo_text = ""
        try:
            if state.history is not None and state.history.can_undo():
                can_undo = True
                undo_text = state.history.describe_top() or ""
        except Exception:
            pass
        return {
            "root": str(state.root),
            "name": state.root.name or str(state.root),
            "generation": state.generation,
            "can_undo": can_undo,
            "undo_text": undo_text,
        }


def _require_project():
    with state.lock:
        if state.root is None or state.workspace is None or state.index is None or state.history is None or state.agent is None:
            raise RuntimeError("请先打开项目。")
        return state.root, state.workspace, state.index, state.history, state.agent


def _initial_project_path() -> Path | None:
    candidates: list[str] = []
    if _PENDING_START_DIR:
        candidates.append(_PENDING_START_DIR)
    env_dir = os.environ.get("WORKKNACKS_PROJECT_DIR", "").strip()
    if env_dir:
        candidates.append(env_dir)
    remembered = config.get("LAST_PROJECT", "").strip()
    if remembered:
        candidates.append(remembered)
    for candidate in candidates:
        try:
            path = Path(candidate).expanduser().resolve()
        except OSError:
            continue
        if path.is_dir():
            return path
    return None


def _ensure_initial_project() -> None:
    global _INITIAL_CHECKED
    with state.lock:
        if _INITIAL_CHECKED:
            return
        _INITIAL_CHECKED = True
    target = _initial_project_path()
    if target is None:
        return
    try:
        _open_project(str(target))
    except Exception as exc:
        _log(f"自动打开上次项目失败：{exc}")


def _open_project(raw_path: str) -> dict[str, Any]:
    text = str(raw_path or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("请选择项目文件夹。")
    try:
        root = Path(text).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"无效的文件夹路径：{text}") from exc
    if not root.exists():
        raise ValueError(f"项目文件夹不存在：{root}")
    if not root.is_dir():
        raise ValueError(f"这不是文件夹：{root}")

    workspace = ProjectWorkspace(root).ensure()
    index = LibraryIndex(root)
    index.self_heal()

    with state.lock:
        old_md = state.md_server
        state.md_server = None
        old_run = state.active_run
    if old_run is not None and old_run.status == "running":
        try:
            old_run.agent.cancel()
        except Exception:
            pass
    if old_md is not None:
        try:
            old_md.stop()
        except Exception:
            pass

    history = HistoryStore(root)
    agent = ProjectAgent(root)
    with state.lock:
        state.root = root
        state.workspace = workspace
        state.index = index
        state.history = history
        state.agent = agent
        state.generation += 1
        state.info_fetch.clear()
        state.info_report.clear()
        state.ai_runs = {}
        state.active_run = None
    try:
        config.set("LAST_PROJECT", str(root))
    except Exception as exc:
        _log(f"保存 LAST_PROJECT 失败：{exc}")
    _log(f"打开项目：{root}")
    return _project_summary() or {}


def _rel_of(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _safe_path(root: Path, rel: str, *, allow_empty: bool = False) -> Path:
    text = str(rel or "").replace("\\", "/").strip()
    if text.startswith("/"):
        raise ValueError("路径必须使用项目内相对路径。")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ValueError("路径不能跳出项目目录。")
    if any(part.startswith(".") for part in parts):
        raise ValueError("不能访问隐藏目录或文件。")
    if not parts and not allow_empty:
        raise ValueError("缺少文件路径。")
    target = (root / "/".join(parts)).resolve() if parts else root.resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("路径不能跳出项目目录。") from exc
    return target


app = FastAPI(title="WorkKnacks")

_ai_chat = AIChatService(state=state, require_project=_require_project, log=_log)
app.include_router(_ai_chat.router)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    warm_folder_picker()
    try:
        yield
    finally:
        close_folder_picker()
        with state.lock:
            md = state.md_server
            state.md_server = None
            run = state.active_run
        if run is not None and run.status == "running":
            try:
                run.agent.cancel()
            except Exception:
                pass
        if md is not None:
            try:
                md.stop()
            except Exception:
                pass


app.router.lifespan_context = _lifespan


def _host_only(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return (urlsplit(raw if "://" in raw else f"//{raw}").hostname or "").lower()
    except ValueError:
        return ""


def _has_local_session(request: Request) -> bool:
    try:
        provided = (request.headers.get(LOCAL_TOKEN_HEADER)
                    or request.cookies.get(LOCAL_SESSION_COOKIE) or "")
        return secrets.compare_digest(provided.encode("utf-8"),
                                      LOCAL_SESSION_TOKEN.encode("utf-8"))
    except Exception:
        return False


def _error_response(status_code: int, message: str, *, headers=None, **details) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "message": message, "msg": message, **details},
        status_code=status_code,
        headers={"Cache-Control": "no-store", **(headers or {})},
    )


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    defaults = {"Not Found": "未找到此接口。", "Method Not Allowed": "接口不支持此请求方式。"}
    message = defaults.get(exc.detail, exc.detail) if isinstance(exc.detail, str) else "请求失败，请检查后重试。"
    return _error_response(exc.status_code, message, detail=exc.detail, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
    return _error_response(422, "请求参数有误，请检查后重试。", detail=errors)


@app.exception_handler(ValueError)
async def _value_error(request: Request, exc: ValueError) -> JSONResponse:
    return _error_response(400, str(exc) or "请求参数有误。")


@app.exception_handler(RuntimeError)
async def _runtime_error(request: Request, exc: RuntimeError) -> JSONResponse:
    return _error_response(400, str(exc) or "操作失败。")


@app.exception_handler(FileExistsError)
async def _exists_error(request: Request, exc: FileExistsError) -> JSONResponse:
    return _error_response(400, f"目标已存在：{exc}")


@app.exception_handler(PermissionError)
async def _permission_error(request: Request, exc: PermissionError) -> JSONResponse:
    return _error_response(403, str(exc) or "没有访问权限。")


@app.exception_handler(KeyError)
async def _key_error(request: Request, exc: KeyError) -> JSONResponse:
    message = str(exc.args[0]) if exc.args else "未找到请求的资源。"
    return _error_response(404, message)


@app.middleware("http")
async def local_guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/"):
        if _host_only(request.headers.get("host", "")) not in LOOPBACK_HOSTS:
            return _error_response(403, "仅允许通过本机地址访问")
        origin = request.headers.get("origin")
        if origin is not None and _host_only(origin) not in LOOPBACK_HOSTS:
            return _error_response(403, "拒绝跨站请求")
        if path not in OPEN_API_PATHS and not _has_local_session(request):
            return _error_response(401, "未授权的本地请求，请从本机页面重新打开")
    response = await call_next(request)
    if path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    elif path == "/":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    elif path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.middleware("http")
async def browser_errors(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception:
        logger.exception("请求失败：%s %s", request.method, request.url.path)
        return _error_response(500, "本地服务处理失败，请查看日志后重试。")


@app.get("/api/version")
async def api_version():
    return {"ok": True, "build": WEB_BUILD}


@app.get("/api/logs")
async def api_logs():
    with _LOG_LOCK:
        lines = list(_LOG_RING)[-200:]
    return {"ok": True, "file": str(_LOG_FILE), "lines": lines}


@app.post("/api/logs/open")
async def api_logs_open():
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not _LOG_FILE.exists():
            _LOG_FILE.touch()
        reveal_path(_LOG_FILE)
        return {"ok": True, "file": str(_LOG_FILE)}
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


def _settings_snapshot() -> dict[str, Any]:
    provider_id = config.get("DEFAULT_PROVIDER_TRANSLATE", "deepl_oneshot") or "deepl_oneshot"
    if provider_id not in TRANSLATION_PROVIDER_NAMES:
        provider_id = "deepl_oneshot"
    return {
        "mineru_token_set": bool(config.get("MINERU_TOKEN", "").strip()),
        "tex_bin_dir": config.get("TEX_BIN_DIR", ""),
        "translate_provider": provider_id,
        "translate_providers": [{"id": pid, "name": name} for pid, name in TRANSLATION_PROVIDERS],
    }


def _settings_status() -> dict[str, Any]:
    mineru: dict[str, Any] = {}
    try:
        provider = registry.get("mineru")
        ok, message = provider.validate_auth() if provider else (False, "MinerU provider 未加载")
        mineru = {"ok": bool(ok), "message": message}
    except Exception as exc:
        mineru = {"ok": False, "message": str(exc)}
    provider_id = config.get("DEFAULT_PROVIDER_TRANSLATE", "deepl_oneshot") or "deepl_oneshot"
    if provider_id not in TRANSLATION_PROVIDER_NAMES:
        provider_id = "deepl_oneshot"
    translate: dict[str, Any] = {}
    try:
        provider = registry.get(provider_id)
        ok, message = provider.validate_auth() if provider else (False, "翻译 provider 未加载")
        translate = {
            "ok": bool(ok), "message": message,
            "provider_id": provider_id,
            "provider_name": TRANSLATION_PROVIDER_NAMES.get(provider_id, provider_id),
        }
    except Exception as exc:
        translate = {
            "ok": False, "message": str(exc),
            "provider_id": provider_id,
            "provider_name": TRANSLATION_PROVIDER_NAMES.get(provider_id, provider_id),
        }
    return {"mineru": mineru, "translate": translate}


@app.get("/api/bootstrap")
def api_bootstrap():
    _ensure_initial_project()
    with state.lock:
        summary = _project_summary()
    return {
        "ok": True,
        "project": summary,
        "text_exts": sorted(TEXT_EXTS),
    }


@app.post("/api/project/open")
def api_project_open(payload: dict):
    summary = _open_project((payload or {}).get("path", ""))
    return {"ok": True, "project": summary}


@app.post("/api/project/pick")
def api_project_pick(payload: dict):
    raw = str((payload or {}).get("initial") or "").strip()
    initial = ""
    for candidate in (raw, config.get("LAST_PROJECT", "").strip()):
        if not candidate:
            continue
        try:
            if Path(candidate).expanduser().is_dir():
                initial = str(Path(candidate).expanduser().resolve())
                break
        except OSError:
            continue
    path = pick_folder(initial)
    return {"ok": True, "path": path}


PDF_ACTIONS = [("info", "信息"), ("translate", "翻译"), ("parse", "解析"), ("reproduce", "复现"), ("ai", "AI")]
MD_ACTIONS = [("md_edit", "编辑"), ("ai", "AI")]


def _actions_for(path: Path) -> list[tuple[str, str]]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return PDF_ACTIONS
    if suffix in {".md", ".markdown"}:
        return MD_ACTIONS
    if suffix in EDIT_TEXT_EXTS:
        actions = [("text_edit", "编辑")]
        if suffix in TRANSLATE_TEXT_EXTS:
            actions.append(("translate", "翻译"))
        actions.append(("ai", "AI"))
        return actions
    if suffix in MEDIA_EXTS:
        return [("ai", "AI")]
    return []


def _file_icon(path: Path) -> str:
    return {
        ".pdf": "📕", ".md": "📝", ".markdown": "📝", ".txt": "📄", ".tex": "📄",
    }.get(path.suffix.lower(), "📄")


def _context_for(item_path: Path, is_dir: bool, managed: bool) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if is_dir:
        items.append({"action": "enter", "label": "进入"})
        if managed:
            items.append({"action": "folder_edit", "label": "编辑/重新识别"})
            items.append({"action": "new_note", "label": "新建笔记"})
    else:
        suffix = item_path.suffix.lower()
        if suffix in {".md", ".markdown"}:
            items.append({"action": "md_edit", "label": "编辑"})
        elif suffix in EDIT_TEXT_EXTS:
            items.append({"action": "text_edit", "label": "编辑"})
        if suffix == ".pdf":
            items.append({"action": "info", "label": "信息"})
            items.append({"action": "translate", "label": "翻译"})
            items.append({"action": "parse", "label": "解析"})
            items.append({"action": "reproduce", "label": "全量复现"})
        if suffix in TRANSLATE_TEXT_EXTS:
            items.append({"action": "translate", "label": "翻译"})
        items.append({"action": "send_ai", "label": "发送给 AI"})
        if suffix == ".pdf":
            items.append({"action": "summarize", "label": "生成论文总结"})
        if suffix in {".md", ".markdown"}:
            items.append({"action": "md_export", "label": "导出 PDF"})
        if suffix in {".md", ".markdown", ".txt", ".tex"}:
            items.append({"action": "polish", "label": "润色"})
    items.append({"sep": True})
    items.append({"action": "rename", "label": "重命名"})
    items.append({"action": "copy_path", "label": "复制路径"})
    items.append({"action": "reveal", "label": "在资源管理器中显示"})
    items.append({"sep": True})
    items.append({"action": "delete", "label": "删除", "danger": True})
    return items


@app.post("/api/files/list")
def api_files_list(payload: dict):
    root, workspace, index, history, _agent = _require_project()
    rel = str((payload or {}).get("rel") or "")
    query = str((payload or {}).get("query") or "").strip()
    target = _safe_path(root, rel, allow_empty=True)
    if not target.is_dir():
        raise ValueError("目录不存在。")
    rel_norm = _rel_of(root, target) if target != root.resolve() else ""
    with state.lock:
        generation = state.generation
    workspace.state = workspace._load_state()
    index.reload()
    folders, docs = workspace.list_dir(rel_norm)
    lowered = query.casefold()
    if lowered:
        folders = [p for p in folders if lowered in p.name.casefold()]
        matched_ids = {entry.id for entry in index.search(query)}
        filtered = []
        for path in docs:
            if lowered in path.name.casefold():
                filtered.append(path)
                continue
            entry = index.entry_for_path(path)
            if entry and entry.id in matched_ids:
                filtered.append(path)
        docs = filtered

    managed_folders: dict[Path, LibraryEntry] = {}
    for entry in index.entries():
        if entry.folder:
            managed_folders[(index.root / entry.folder).resolve()] = entry

    folder_items = []
    for path in folders:
        parent_entry = managed_folders.get(path.resolve())
        managed = parent_entry is not None
        actions = [{"action": "enter", "label": "进入"}]
        if managed:
            actions.extend([
                {"action": "folder_edit", "label": "编辑"},
                {"action": "new_note", "label": "笔记"},
            ])
        folder_items.append({
            "name": path.name,
            "rel": _rel_of(root, path),
            "is_dir": True,
            "icon": "📁",
            "managed": managed,
            "entry_title": parent_entry.title if parent_entry else "",
            "actions": actions,
            "context": _context_for(path, True, managed),
        })

    doc_items = []
    for path in docs:
        entry = index.entry_for_path(path)
        suffix = path.suffix.lower()
        status = {}
        if suffix == ".pdf":
            try:
                status["parse"] = workspace.category_status(path, "parse")
            except Exception:
                status["parse"] = ""
        if suffix in {".pdf", ".md", ".markdown", ".txt", ".tex"}:
            try:
                status["translate"] = workspace.category_status(path, "translate")
            except Exception:
                status["translate"] = ""
        summary = None
        if entry is not None:
            summary = {
                "id": entry.id,
                "title": entry.title or "",
                "year": entry.year or "",
                "authors": [c.display() for c in entry.authors[:5]],
                "item_type": entry.item_type or "",
                "publication": entry.publication_title or "",
                "tags": list(entry.tags)[:8],
                "reading_status": entry.reading_status or "unread",
            }
        doc_items.append({
            "name": path.name,
            "rel": _rel_of(root, path),
            "is_dir": False,
            "icon": _file_icon(path),
            "suffix": suffix,
            "actions": [{"action": a, "label": label} for a, label in _actions_for(path)],
            "context": _context_for(path, False, False),
            "entry": summary,
            "status": status,
        })

    nav = "/" + rel_norm if rel_norm else "/"
    parent_rel = ""
    if rel_norm:
        parent = Path(rel_norm).parent.as_posix()
        parent_rel = "" if parent == "." else parent
    can_undo = False
    try:
        can_undo = bool(history.can_undo())
    except Exception:
        pass
    return {
        "ok": True,
        "rel": rel_norm,
        "nav": nav,
        "parent": parent_rel,
        "can_up": bool(rel_norm),
        "can_undo": can_undo,
        "query": query,
        "folders": folder_items,
        "docs": doc_items,
        "generation": generation,
        "network": "down",
    }


@app.get("/api/file/raw")
def api_file_raw(path: str, download: int = 0):
    root, *_ = _require_project()
    target = _safe_path(root, path)
    if not target.is_file():
        raise ValueError("文件不存在。")
    suffix = target.suffix.lower()
    headers = {"X-Content-Type-Options": "nosniff"}
    if suffix in ACTIVE_DOWNLOAD_SUFFIXES or download:
        return FileResponse(target, filename=target.name, headers=headers)
    if suffix == ".pdf":
        media_type = "application/pdf"
    elif suffix in TEXT_EXTS:
        media_type = "text/plain; charset=utf-8"
    else:
        media_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    if suffix in {".svg"}:
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return FileResponse(target, media_type=media_type, headers=headers)


@app.get("/api/file/tags")
def api_file_tags(path: str):
    root, _workspace, index, _history, _agent = _require_project()
    target = _safe_path(root, path)
    if not target.is_file():
        raise ValueError("文件不存在。")
    index.reload()
    entry = index.entry_for_path(target)
    return {
        "ok": True,
        "path": _rel_of(root, target),
        "title": (entry.title or target.stem) if entry else target.stem,
        "tags": list(entry.tags) if entry else [],
        "exists": entry is not None,
    }


@app.get("/api/file/text")
def api_file_text(path: str):
    root, *_ = _require_project()
    target = _safe_path(root, path)
    if not target.is_file():
        raise ValueError("文件不存在。")
    suffix = target.suffix.lower()
    if suffix not in TEXT_EXTS:
        raise ValueError("该文件类型不支持文本预览。")
    size = target.stat().st_size
    truncated = size > MAX_TEXT_BYTES
    with target.open("rb") as handle:
        raw = handle.read(MAX_TEXT_BYTES)
    content = raw.decode("utf-8", errors="replace")
    return {
        "ok": True,
        "name": target.name,
        "rel": _rel_of(root, target),
        "content": content,
        "size": size,
        "truncated": truncated,
    }


def _markdown_server() -> MDViewServer:
    root, *_ = _require_project()
    with state.lock:
        if state.root != root:
            raise RuntimeError("项目已切换，请重试。")
        if state.md_server is None:
            state.md_server = MDViewServer(root).start()
        return state.md_server


@app.post("/api/text/open")
def api_text_open(payload: dict):
    root, *_ = _require_project()
    rel = str((payload or {}).get("path") or "")
    target = _safe_path(root, rel)
    if not target.is_file():
        raise ValueError("文件不存在。")
    if target.suffix.lower() not in EDIT_TEXT_EXTS:
        raise ValueError("该文件类型不支持文本编辑。")
    server = _markdown_server()
    url = server.text_edit_url(target)
    return {"ok": True, "url": url, "path": rel}


@app.post("/api/md/open")
def api_md_open(payload: dict):
    root, *_ = _require_project()
    rel = str((payload or {}).get("path") or "")
    target = _safe_path(root, rel)
    if not target.is_file():
        raise ValueError("文件不存在。")
    if target.suffix.lower() not in {".md", ".markdown"}:
        raise ValueError("只能打开 Markdown 文件。")
    server = _markdown_server()
    return {"ok": True, "url": server.edit_url(target), "path": rel}


@app.post("/api/action/copy-path")
def api_copy_path(payload: dict):
    root, *_ = _require_project()
    target = _safe_path(root, (payload or {}).get("path", ""))
    return {"ok": True, "path": str(target)}


@app.post("/api/action/reveal")
def api_reveal(payload: dict):
    root, *_ = _require_project()
    target = _safe_path(root, (payload or {}).get("path", ""))
    if not target.exists():
        raise ValueError("路径不存在。")
    reveal_path(target)
    return {"ok": True}


@app.post("/api/action/rename")
def api_rename(payload: dict):
    root, _workspace, index, history, _agent = _require_project()
    rel = str((payload or {}).get("path") or "")
    new_name = str((payload or {}).get("name") or "").strip()
    path = _safe_path(root, rel)
    if not path.exists():
        raise ValueError("源文件已经不存在，请刷新项目。")
    if not new_name or new_name == path.name:
        return {"ok": True, "rel": rel, "unchanged": True}
    validate_windows_file_name(new_name)
    target = path.with_name(new_name)
    if target.exists():
        raise FileExistsError(str(target))
    if windows_path_units(str(target.resolve())) >= 260:
        raise ValueError(
            f"新名称过长：重命名后的完整路径将达 {windows_path_units(str(target.resolve()))} 字符，"
            "超过 260 字符上限，资源管理器/阅读器无法打开。请缩短名称。"
        )
    was_dir = path.is_dir()
    entry = index.entry_for_path(path) if not was_dir else None
    old_rel = _rel_of(root, path)
    if history is not None:
        affected = [path, target]
        if entry and entry.folder:
            affected.append(index.root / entry.folder / "citation.bib")
        history.before_mutation(affected)
    path.rename(target)
    new_rel = _rel_of(root, target)
    if was_dir:
        index.remap_folder_prefix(old_rel, new_rel)
    elif entry:
        for key, value in list(entry.files.items()):
            if isinstance(value, str) and Path(value).name == path.name:
                entry.files[key] = target.name
            elif isinstance(value, list):
                entry.files[key] = [
                    target.name if Path(str(item)).name == path.name else item
                    for item in value
                ]
        for attachment in entry.attachments:
            if Path(attachment.path).name == path.name:
                attachment.path = target.name
        mapping = index.data.get("mappings", {}).pop(old_rel, None)
        if mapping:
            index.data.setdefault("mappings", {})[new_rel] = mapping
        index.upsert(entry)
        if entry.folder:
            write_citation_bundle(index.root / entry.folder, entry)
    _log(f"重命名：{old_rel} → {new_rel}")
    return {"ok": True, "rel": new_rel, "message": "已重命名"}


@app.post("/api/action/delete")
def api_delete(payload: dict):
    root, _workspace, index, history, _agent = _require_project()
    rel = str((payload or {}).get("path") or "")
    path = _safe_path(root, rel)
    if not path.exists():
        raise ValueError("文件已经不存在，请刷新项目。")
    was_dir = path.is_dir()
    entry = index.entry_for_path(path) if not was_dir else None
    rel_norm = _rel_of(root, path)
    if history is not None:
        affected = [path]
        if entry and entry.folder:
            affected.append(index.root / entry.folder / "citation.bib")
        history.before_mutation(affected)
    if was_dir:
        shutil.rmtree(path)
        index.remove_folder_prefix(rel_norm)
    else:
        path.unlink()
        if entry:
            index.data.get("mappings", {}).pop(rel_norm, None)
            primary_name = str(entry.files.get("pdf") or "")
            is_primary = bool(primary_name) and (
                path.name == primary_name
                or any(a.role == "primary" and Path(a.path).name == path.name for a in entry.attachments)
            )
            removed = entry.remove_attachment(path.name)
            if not removed and is_primary:
                entry.files.pop("pdf", None)
            remaining = [a for a in entry.attachments if a.path]
            if is_primary and not remaining and not entry.files.get("pdf"):
                index.remove(entry.id)
            else:
                index.upsert(entry)
                if entry.folder:
                    write_citation_bundle(index.root / entry.folder, entry)
    _log(f"删除：{rel_norm}")
    return {"ok": True, "message": "已删除"}


@app.post("/api/action/transfer")
def api_transfer(payload: dict):
    root, _workspace, index, history, _agent = _require_project()
    rel = str((payload or {}).get("path") or "")
    dest_rel = str((payload or {}).get("dest") or "")
    mode = str((payload or {}).get("mode") or "copy").lower()
    if mode not in {"copy", "move"}:
        raise ValueError("不支持的文件操作。")
    source = _safe_path(root, rel)
    if not source.exists():
        raise ValueError("源文件已经不存在，请刷新项目。")
    if source.resolve() == root.resolve():
        raise ValueError("不能复制或移动项目根目录。")
    dest = _safe_path(root, dest_rel, allow_empty=True)
    if not dest.is_dir():
        raise ValueError("目标文件夹不存在。")
    if source.is_dir():
        try:
            dest.resolve().relative_to(source.resolve())
        except ValueError:
            pass
        else:
            raise ValueError("不能把文件夹移动到它自己的子目录。")
    target = dest / source.name
    if mode == "move":
        if source.resolve() == target.resolve():
            return {"ok": True, "unchanged": True, "rel": rel, "message": "文件已在当前文件夹"}
    if target.exists() or target.is_symlink():
        raise FileExistsError(str(target))
    if windows_path_units(str(target.resolve())) >= 260:
        raise ValueError(
            f"目标路径过长：完整路径将达 {windows_path_units(str(target.resolve()))} 字符，"
            "超过 260 字符上限。请缩短名称或选择更浅的目录。"
        )
    old_rel = _rel_of(root, source)
    new_rel = _rel_of(root, target)
    was_dir = source.is_dir()
    entry = None if was_dir else index.entry_for_path(source)
    if history is not None:
        affected = [source, target]
        if entry and entry.folder:
            affected.append(index.root / entry.folder / "citation.bib")
        history.before_mutation(affected)
    if mode == "move":
        move_no_clobber(source, target)
        if was_dir:
            index.remap_folder_prefix(old_rel, new_rel)
        _log(f"移动：{old_rel} → {new_rel}")
        message = "已移动"
    else:
        if was_dir:
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
        _log(f"复制：{old_rel} → {new_rel}")
        message = "已复制"
    return {"ok": True, "rel": new_rel, "message": message}


@app.post("/api/action/undo")
def api_undo():
    root, _workspace, index, history, _agent = _require_project()
    if not history.can_undo():
        return {"ok": True, "message": "没有可撤回的操作。", "undone": False}
    desc = history.undo(index)
    _log(f"撤回：{desc or '一步操作'}")
    return {"ok": True, "message": desc or "已撤回一步", "undone": True}


@app.post("/api/folder/new-note")
def api_new_note(payload: dict):
    root, _workspace, _index, history, _agent = _require_project()
    folder = _safe_path(root, (payload or {}).get("path", ""))
    if not folder.is_dir():
        raise ValueError("文件夹不存在。")
    notes = folder / "notes"
    if history is not None:
        history.before_mutation([notes])
    note = create_manual_note(folder)
    server = _markdown_server()
    url = server.edit_url(note)
    rel = _rel_of(root, note)
    _log(f"新建笔记：{rel}")
    return {"ok": True, "rel": rel, "url": url, "message": "已创建笔记"}


@app.post("/api/folder/edit-info")
def api_folder_edit_info(payload: dict):
    root, *_ = _require_project()
    folder = _safe_path(root, (payload or {}).get("path", ""))
    if not folder.is_dir():
        raise ValueError("文件夹不存在。")
    pdfs = sorted(iter_pdf_files(folder), key=lambda p: p.name.casefold())
    items = [{"name": p.name, "rel": _rel_of(root, p)} for p in pdfs]
    return {"ok": True, "pdfs": items}


def _info_key(path: Path) -> str:
    return str(path.resolve())


def _pop_info_evidence(path: Path) -> None:
    key = _info_key(path)
    with state.lock:
        state.info_fetch.pop(key, None)
        state.info_report.pop(key, None)


def _extras_from_entry(entry: LibraryEntry) -> dict[str, Any]:
    return {
        "volume": entry.volume or "",
        "issue": entry.issue or "",
        "pages": entry.pages or "",
        "url": entry.url or "",
        "date": entry.date or "",
        "keywords": list(entry.keywords),
    }


@app.get("/api/info/load")
def api_info_load(path: str):
    root, _workspace, index, _history, _agent = _require_project()
    target = _safe_path(root, path)
    if not target.is_file():
        raise ValueError("文件不存在，请刷新项目。")
    if target.suffix.lower() != ".pdf":
        raise ValueError("只有 PDF 可以编辑文献信息。")
    existing = index.entry_for_path(target)
    initial = LibraryEntry.from_dict(existing.to_dict()) if existing else LibraryEntry(title=target.stem, item_type="document")
    mapping = index.mapping_for(target) or {}
    key = _info_key(target)
    with state.lock:
        state.info_fetch.pop(key, None)
        state.info_report.pop(key, None)
    return {
        "ok": True,
        "path": _rel_of(root, target),
        "name": target.name,
        "existing": existing is not None,
        "mapping_status": mapping.get("status", ""),
        "auto_on_open": existing is None,
        "entry": initial.to_dict(),
        "form": _form_values_from_entry(initial),
        "reading_status": initial.reading_status or "unread",
        "extras": _extras_from_entry(initial),
        "item_types": ITEM_TYPES,
        "reading_statuses": READING_STATUSES,
        "labels": FIELD_LABELS,
    }


@app.post("/api/info/recognize")
def api_info_recognize(payload: dict):
    root, _workspace, index, _history, _agent = _require_project()
    target = _safe_path(root, (payload or {}).get("path", ""))
    if not target.is_file():
        raise ValueError("文件不存在，请刷新项目。")
    cache_dir = ProjectPaths.for_root(root).metadata_cache
    result = MetadataFetcher(cache_dir=cache_dir).fetch(target, allow_local_parse=False)
    with state.lock:
        state.info_fetch[_info_key(target)] = result
    entry = result.entry
    if not entry or not entry.title or result.source == "local":
        return {
            "ok": True,
            "entry": None,
            "summary": "常规学术数据库未命中。可手工填写，或在少数困难文献上使用 AI复核。",
        }
    role = "补充材料" if result.supplement.is_supplement else "主文献"
    summary = "\n".join(filter(None, [
        f"识别：{role} · {result.source}",
        f"标题：{entry.title}",
        f"作者：{', '.join(c.display() for c in entry.authors[:4]) or '—'}",
        f"年份：{entry.year or '—'}",
        f"DOI / arXiv / ISBN：{entry.doi or entry.arxiv_id or entry.isbn or '—'}",
    ]))
    copy_entry = LibraryEntry.from_dict(entry.to_dict())
    return {
        "ok": True,
        "entry": copy_entry.to_dict(),
        "form": _form_values_from_entry(copy_entry),
        "extras": _extras_from_entry(copy_entry),
        "summary": summary,
    }


@app.post("/api/info/network")
def api_info_network(payload: dict):
    root, _workspace, _index, _history, _agent = _require_project()
    target = _safe_path(root, (payload or {}).get("path", ""))
    if not target.is_file():
        raise ValueError("文件不存在，请刷新项目。")
    base = LibraryEntry.from_dict((payload or {}).get("base_entry") or {})
    entry = _entry_from_form(base, (payload or {}).get("form") or {})
    if not entry.title:
        return {"ok": True, "entry": None, "summary": "标题为空，无法联网搜索。"}
    if not re.search(r"[\u4e00-\u9fff]", entry.title):
        return {"ok": True, "entry": None, "summary": "仅对中文文献联网搜索。"}
    cache_dir = ProjectPaths.for_root(root).metadata_cache
    fetcher = MetadataFetcher(cache_dir=cache_dir)
    authors = [c.family or c.given for c in entry.creators]
    net = fetcher.openalex_search(entry.title, authors)
    source = "OpenAlex"
    if not net:
        net = fetcher.crossref_search(entry.title, authors)
        source = "Crossref"
    if not net:
        return {
            "ok": True,
            "entry": None,
            "summary": "OpenAlex/Crossref 未命中（需联网；书籍/扫描件通常无网络可补字段）。",
        }
    merged = LibraryEntry.from_dict(entry.to_dict())
    from app.library.crossref import merge_network_metadata
    filled = merge_network_metadata(merged, net)
    if not filled:
        return {"ok": True, "entry": None, "summary": "网络命中，但期刊/卷期/页码等无新字段可补。"}
    summary = "\n".join([
        f"来源：{source}（命中）",
        f"标题：{merged.title}",
        f"作者：{', '.join(c.display() for c in merged.authors[:4]) or '—'}",
        f"期刊：{merged.publication_title or '—'}",
        f"卷期：{merged.volume or '?'}/{merged.issue or '?'}",
        f"年份：{merged.year or '—'}",
        "补全字段：" + "、".join(filled),
    ])
    return {
        "ok": True,
        "entry": merged.to_dict(),
        "form": _form_values_from_entry(merged),
        "extras": _extras_from_entry(merged),
        "summary": summary,
    }


@app.post("/api/info/review")
def api_info_review(payload: dict):
    root, _workspace, _index, _history, _agent = _require_project()
    target = _safe_path(root, (payload or {}).get("path", ""))
    if not target.is_file():
        raise ValueError("文件不存在，请刷新项目。")
    report = MetadataRecoveryService(root).recover(target, pages=6, use_ai=True)
    with state.lock:
        state.info_report[_info_key(target)] = report
    candidate = report.recommended
    entry = candidate.entry if candidate else report.local_entry
    parts = []
    if candidate:
        parts.append(f"推荐来源：{candidate.source}")
    if report.ai_used:
        parts.append(f"AI 置信度：{report.ai_confidence:.0%}")
        if report.ai_reason:
            parts.append(f"理由：{report.ai_reason}")
    parts.extend([
        f"标题：{entry.title or '—'}",
        f"作者：{', '.join(c.display() for c in entry.authors[:4]) or '—'}",
        f"年份：{entry.year or '—'}",
        f"DOI / arXiv / ISBN：{entry.doi or entry.arxiv_id or entry.isbn or '—'}",
    ])
    copy_entry = LibraryEntry.from_dict(entry.to_dict())
    return {
        "ok": True,
        "entry": copy_entry.to_dict(),
        "form": _form_values_from_entry(copy_entry),
        "extras": _extras_from_entry(copy_entry),
        "summary": "\n".join(parts),
    }


@app.post("/api/info/cancel")
def api_info_cancel(payload: dict):
    root, *_ = _require_project()
    try:
        target = _safe_path(root, (payload or {}).get("path", ""))
    except ValueError:
        return {"ok": True}
    _pop_info_evidence(target)
    return {"ok": True}


def _preserve_entry_identity(existing: LibraryEntry, incoming: LibraryEntry) -> LibraryEntry:
    incoming.id = existing.id
    incoming.folder = existing.folder
    incoming.files = dict(existing.files)
    incoming.attachments = list(existing.attachments)
    incoming.ai_note = dict(existing.ai_note)
    incoming.created_at = existing.created_at
    if incoming.tags is None:
        incoming.tags = list(existing.tags)
    if incoming.keywords is None:
        incoming.keywords = list(existing.keywords)
    if not incoming.reading_status:
        incoming.reading_status = existing.reading_status
    return incoming


def _save_existing_info(root: Path, index: LibraryIndex, history: HistoryStore, edited: LibraryEntry) -> str:
    grouped = bool(history and HistoryStore.enabled())
    warning = ""
    if grouped:
        history.begin_group()
    try:
        if history:
            affected = []
            if edited.folder:
                affected.append(root / edited.folder / "citation.bib")
            history.before_mutation(affected, index)
        index.upsert(edited)
        try:
            if edited.folder and (edited.files.get("pdf") or edited.attachments):
                rename_archived_entry(root, edited, index=index)
        except Exception as exc:
            warning = f"信息已保存，但文件连续重命名失败：{exc}"
    finally:
        if grouped:
            history.end_group()
    return warning


def _extract_doi_safe(text: str) -> str:
    try:
        return extract_doi(text or "")
    except Exception:
        return ""


@app.post("/api/info/commit")
def api_info_commit(payload: dict):
    root, workspace, index, history, _agent = _require_project()
    data = payload or {}
    target = _safe_path(root, data.get("path", ""))
    if not target.is_file():
        raise ValueError("文件不存在，请刷新项目。")
    if target.suffix.lower() != ".pdf":
        raise ValueError("只有 PDF 可以编辑文献信息。")
    base = LibraryEntry.from_dict(data.get("base_entry") or {})
    confirmed = _entry_from_form(base, data.get("form") or {})
    confirmed.touch()
    existing = index.entry_for_path(target)
    answers = data.get("answers") or {}
    key = _info_key(target)

    try:
        with state.lock:
            fetch_result = state.info_fetch.get(key)
            report = state.info_report.get(key)
        supplement = getattr(report, "supplement", None) or getattr(fetch_result, "supplement", None)
        mapping = index.mapping_for(target) or {}

        if existing and mapping.get("status") in {"organized", "supplement"}:
            confirmed = _preserve_entry_identity(existing, confirmed)
            warning = _save_existing_info(root, index, history, confirmed)
            _pop_info_evidence(target)
            message = "信息已保存。"
            if warning:
                message = f"信息已保存。\n{warning}"
            return {"ok": True, "done": True, "message": message, "warning": warning, "folder": confirmed.folder or ""}

        folder_parent = next((
            entry for entry in index.entries()
            if entry.folder and (index.root / entry.folder).resolve() == target.parent.resolve()
        ), None)

        if (
            folder_parent is None and not existing and not mapping
            and target.parent.resolve() != workspace.root.resolve()
        ):
            rel_parent = target.parent.relative_to(workspace.root).as_posix()
            if not any(
                part in GENERATED_PARTS or part.startswith(".")
                for part in rel_parent.split("/")
            ):
                placeholder = LibraryEntry(title=target.parent.name, item_type="document", folder=rel_parent)
                placeholder.files["pdf"] = target.name
                confirmed = _preserve_entry_identity(placeholder, confirmed)
                warning = _save_existing_info(root, index, history, confirmed)
                _pop_info_evidence(target)
                message = "信息已保存。"
                if warning:
                    message = f"信息已保存。\n{warning}"
                return {"ok": True, "done": True, "message": message, "warning": warning, "folder": rel_parent}

        if not (supplement and supplement.is_supplement) and folder_parent and not mapping:
            from app.library.parts import is_part_of, parse_part
            cand_part = parse_part(target.stem) or parse_part(confirmed.title)
            if cand_part and is_part_of(confirmed.title, folder_parent.title):
                if "part_merge" not in answers:
                    return {
                        "ok": True, "done": False,
                        "confirm": {
                            "type": "part_merge",
                            "title": "信息",
                            "message": (
                                f"识别到这是《{folder_parent.title}》的续篇/分卷（{cand_part.marker}）。\n"
                                "是否并入该条目，并把文件夹重命名为规范正题？"
                            ),
                        },
                    }
                if answers.get("part_merge"):
                    archive_part_merge(root, target, folder_parent, index=index, part=cand_part)
                    _pop_info_evidence(target)
                    _log(f"并入分卷：{target.name} → {folder_parent.title}")
                    return {
                        "ok": True, "done": True,
                        "message": f"已并入：\n{index.root / folder_parent.folder}",
                        "folder": folder_parent.folder,
                    }

        contextual_supplement = False
        if not (supplement and supplement.is_supplement) and folder_parent and not mapping:
            same_doi = bool(
                confirmed.doi and folder_parent.doi
                and confirmed.doi.strip().casefold() == folder_parent.doi.strip().casefold()
            )
            same_title = bool(
                confirmed.title and folder_parent.title
                and confirmed.title.strip().casefold() == folder_parent.title.strip().casefold()
            )
            if same_doi or same_title:
                if "contextual" not in answers:
                    return {
                        "ok": True, "done": False,
                        "confirm": {
                            "type": "contextual",
                            "title": "信息",
                            "message": (
                                "这个未登记 PDF 位于已识别文献文件夹中，并且识别结果指向同一母文章。\n"
                                "是否作为 Supplementary Materials 加入该条目？"
                            ),
                        },
                    }
                if answers.get("contextual"):
                    contextual_supplement = True
                    confirmed = LibraryEntry.from_dict(folder_parent.to_dict())

        if (supplement and supplement.is_supplement) or contextual_supplement:
            if supplement and supplement.is_supplement and folder_parent and not mapping:
                detected_parent_doi = normalize_doi(supplement.parent_doi or "")
                current_parent_doi = normalize_doi(folder_parent.doi or "")
                if detected_parent_doi and current_parent_doi and detected_parent_doi != current_parent_doi:
                    if "doi_mismatch" not in answers:
                        return {
                            "ok": True, "done": False,
                            "confirm": {
                                "type": "doi_mismatch",
                                "title": "信息",
                                "message": (
                                    "补充材料识别出的母文章 DOI 与当前文献文件夹不同。\n"
                                    "仍要把它作为当前文献的 Supplementary Materials 吗？"
                                ),
                            },
                        }
                    if not answers.get("doi_mismatch"):
                        _pop_info_evidence(target)
                        return {"ok": True, "done": True, "aborted": True, "message": ""}
                confirmed = LibraryEntry.from_dict(folder_parent.to_dict())
            try:
                result = archive_supplement(
                    root,
                    target,
                    confirmed,
                    index=index,
                    parent_doi=(folder_parent.doi if folder_parent else "") or (supplement.parent_doi if supplement else ""),
                    supplement_doi=getattr(fetch_result, "doi", "") or _extract_doi_safe(getattr(report, "preview_text", "")),
                )
            except Exception:
                _pop_info_evidence(target)
                raise
            _pop_info_evidence(target)
            _log(f"归档补充材料：{target.name} → {result.folder.name}")
            return {
                "ok": True, "done": True,
                "message": f"已作为补充材料加入：\n{result.folder.name}",
                "folder": str(result.folder.relative_to(index.root).as_posix()),
            }

        duplicate, reason, score = index.find_duplicate(confirmed)
        if duplicate and duplicate.id != confirmed.id and duplicate.files.get("pdf"):
            if "duplicate" not in answers:
                return {
                    "ok": True, "done": False,
                    "confirm": {
                        "type": "duplicate",
                        "title": "信息",
                        "message": (
                            f"可能与已有条目重复（{reason}, {score:.0%}）：\n"
                            f"{duplicate.title}\n\n仍然归档吗？"
                        ),
                    },
                }
            if not answers.get("duplicate"):
                _pop_info_evidence(target)
                return {"ok": True, "done": True, "aborted": True, "message": ""}
        try:
            result = archive_pdf(root, target, confirmed, index=index)
        except Exception:
            _pop_info_evidence(target)
            raise
        _pop_info_evidence(target)
        _log(f"归档文献：{target.name} → {result.folder.name}")
        return {
            "ok": True, "done": True,
            "message": f"已保存：\n{result.folder.name}",
            "folder": result.folder.name,
        }
    except HTTPException:
        raise
    except Exception:
        raise


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str, after: int = 0):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if job is None:
        raise KeyError("任务不存在或已过期。")
    return {"ok": True, "job": job.to_dict(after_log=max(0, int(after)))}


@app.post("/api/jobs/{job_id}/cancel")
def api_job_cancel(job_id: str):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if job is None:
        raise KeyError("任务不存在或已过期。")
    if job.status == "running":
        job.cancel_event.set()
        job.add_log("已请求取消，正在等待当前请求结束…")
    return {"ok": True}


def _operation_done(root: Path, generation: int, source: Path, action: str, outputs: list[str]) -> None:
    with state.lock:
        if state.root is None or state.generation != generation or state.root != root:
            return
        workspace = state.workspace
        index = state.index
    if workspace is None or index is None:
        return
    if not source.exists():
        return
    try:
        source.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return
    workspace.state = workspace._load_state()
    index.reload()
    entry = index.entry_for_path(source)
    if not entry:
        return
    attachment = next(
        (item for item in entry.attachments if item.path and Path(item.path).name == source.name),
        None,
    )
    if attachment is None:
        return
    if action in ("translate", "parse"):
        layout = ArtifactLayout.for_source(source)
        parse_dir = layout.parse_dir
        if parse_dir.exists():
            attachment.artifacts["parseDir"] = artifact_relpath(source.parent, parse_dir)
    layout = ArtifactLayout.for_source(source)
    if layout.read_dir.exists():
        attachment.artifacts["readDir"] = artifact_relpath(source.parent, layout.read_dir)
    if action == "translate":
        rels: list[str] = []
        for value in outputs:
            try:
                candidate = Path(value).expanduser().resolve()
                rels.append(artifact_relpath(source.parent, candidate))
            except (OSError, ValueError):
                continue
        if rels:
            previous = list(attachment.artifacts.get("translations") or [])
            attachment.artifacts["translations"] = list(dict.fromkeys([*previous, *rels]))
    if attachment.role == "primary":
        if attachment.artifacts.get("parseDir"):
            entry.files["parseDir"] = attachment.artifacts["parseDir"]
        if attachment.artifacts.get("readDir"):
            entry.files["readDir"] = attachment.artifacts["readDir"]
        if attachment.artifacts.get("translations"):
            entry.files["translations"] = attachment.artifacts["translations"]
            entry.files.pop("translation", None)
    index.upsert(entry)
    if entry.folder:
        write_citation_bundle(index.root / entry.folder, entry)


def _require_source(root: Path, rel: str) -> Path:
    target = _safe_path(root, rel)
    if not target.is_file():
        raise RuntimeError("源文件已经不存在，请刷新项目。")
    return target


@app.post("/api/parse/start")
def api_parse_start(payload: dict):
    data = payload or {}
    root, workspace, index, _history, _agent = _require_project()
    target = _require_source(root, data.get("path", ""))
    engine = str(data.get("engine") or "arxiv").lower()
    if engine not in {"arxiv", "mineru"}:
        raise ValueError("未知的解析引擎。")
    if engine == "mineru":
        provider_id = registry.default_for("parse") or "mineru"
        if registry.get(provider_id) is None:
            raise RuntimeError("没有可用的 MinerU 解析服务。请点击主界面“设置”。")
    if has_parsed_latex(target) and not data.get("confirm"):
        return {
            "ok": True, "started": False,
            "confirm": {
                "type": "reparse",
                "title": "重新解析",
                "message": "已经存在解析结果。重新解析会更新 parsed/ 中的 parsed_en.tex、parsed_en.pdf 和 figures/（保留已有译文、read/ 与 citation 文件）。继续吗？",
            },
        }
    generation = state.generation
    label = {"arxiv": "用 arXiv 源码解析", "mineru": "MinerU 解析"}[engine]

    def worker(job: Job) -> None:
        ws = ProjectWorkspace(root).ensure()
        try:
            if engine == "mineru":
                provider_id = registry.default_for("parse") or "mineru"
                provider = registry.get(provider_id)
                if provider is None:
                    raise RuntimeError("没有可用的 MinerU 解析服务。请点击主界面“设置”。")
                ok, message = provider.validate_auth()
                if not ok:
                    raise RuntimeError(message + "\n\n请点击主界面“设置”完成 MinerU 配置。")
            ws.record_action(target, "parse", "running", message=f"{label} 任务已开始")
            job.add_log(f"任务已开始：{label}")
            layout = ArtifactLayout.for_source(target)
            HistoryStore(root).before_mutation(
                [layout.parse_dir, target.parent / "citation.bib"], None,
            )
            arxiv_id, title, authors, year = "", "", [], None
            try:
                entry = LibraryIndex(root).entry_for_path(target)
                if entry:
                    arxiv_id = entry.arxiv_id
                    title = entry.title
                    year = entry.year or None
                    authors = [
                        f"{author.given or ''} {author.family or ''}".strip()
                        for author in entry.authors
                        if author.family or author.given
                    ]
            except Exception:
                pass
            source_hash = ws.source_fingerprint(target)

            def on_status(text: str) -> None:
                job.add_log(text)
                job.update(message=text)

            tex_path = parse_document(
                target,
                project_root=root,
                status_cb=on_status,
                arxiv_id=arxiv_id,
                arxiv_only=engine == "arxiv",
                prefer_arxiv=engine == "arxiv",
                title=title,
                authors=authors,
                year=year,
            )
            outputs = [str(tex_path)]
            pdf_path = tex_path.with_suffix(".pdf")
            if pdf_path.exists():
                outputs.append(str(pdf_path))
            ws.record_action(target, "parse", "done", outputs, message="解析完成", source_hash=source_hash)
            status = ws.category_status(target, "parse")
            job.add_log(f"{status}：" + ", ".join(Path(value).name for value in outputs))
            _operation_done(root, generation, target, "parse", outputs)
            job.finish("done", status, result={"outputs": outputs})
        except Exception as exc:
            try:
                ws.record_action(target, "parse", "error", message=str(exc))
            except Exception:
                pass
            job.add_log(str(exc))
            job.finish("error", str(exc), error=str(exc))

    job = _start_job("parse", worker)
    _log(f"开始解析：{target.name}（{engine}）")
    return {"ok": True, "started": True, "job": job.to_dict()}


def _translate_provider():
    provider_id = registry.default_for("translate")
    if not provider_id:
        metas = registry.list_by_category("translate")
        provider_id = metas[0].provider_id if metas else ""
    provider = registry.get(provider_id) if provider_id else None
    if provider is None:
        metas = registry.list_by_category("translate")
        provider = registry.get(metas[0].provider_id) if metas else None
    return provider


@app.get("/api/translate/options")
def api_translate_options():
    _require_project()
    provider = _translate_provider()
    return {
        "ok": True,
        "langs": [{"value": value, "label": label} for value, label in TARGET_LANGS],
        "provider": provider.meta.name if provider else "",
    }


@app.post("/api/translate/start")
def api_translate_start(payload: dict):
    data = payload or {}
    root, _workspace, _index, _history, _agent = _require_project()
    target = _require_source(root, data.get("path", ""))
    lang = str(data.get("lang") or "zh-Hans")
    if lang not in {value for value, _label in TARGET_LANGS}:
        raise ValueError("不支持的目标语言。")
    provider = _translate_provider()
    if provider is None:
        raise RuntimeError("没有可用的翻译服务。请点击主界面“设置”完成服务配置。")
    suffix = target.suffix.lower()
    if suffix not in TRANSLATE_EXTS:
        raise RuntimeError(
            "当前翻译仅支持 PDF 与纯文本/LaTeX/Markdown；JSON/CSV/SRT/VTT 等结构化格式的保结构翻译尚未实现。"
        )
    if suffix == ".pdf" and not has_parsed_latex(target):
        raise RuntimeError(
            "该 PDF 尚未解析。请先点击主界面上的“解析”按钮（翻译与 AI 之间），确认解析完成后再开始翻译。"
        )
    if suffix != ".pdf":
        estimate = estimate_job(str(target), provider)
        if estimate["chunks"] > ESTIMATE_CONFIRM_CHUNKS and not data.get("confirm"):
            minutes = max(1, round(estimate["seconds"] / 60))
            return {
                "ok": True, "started": False,
                "confirm": {
                    "type": "long",
                    "title": "翻译",
                    "message": f"这份文档较长，预计约 {estimate['chunks']} 次请求 / {minutes} 分钟。继续吗？",
                },
            }
    generation = state.generation
    provider_id = provider.meta.provider_id

    def worker(job: Job) -> None:
        ws = ProjectWorkspace(root).ensure()
        usage_box: list[int] = []
        job.add_log(f"任务已开始：翻译（{target.name} → {lang}）")
        try:
            ws.record_action(target, "translate", "running", message="任务已开始")
            ok, message = provider.validate_auth()
            if not ok:
                raise RuntimeError(message + "\n\n请点击主界面“设置”完成服务配置。")
            layout = ArtifactLayout.for_source(target)
            HistoryStore(root).before_mutation(
                [layout.parse_dir, layout.translations_root, target.parent / "citation.bib"], None,
            )
            source_hash = ws.source_fingerprint(target)
            job.update(done=0, total=0, message="准备翻译…")

            def on_progress(done: int, total: int, message: str) -> None:
                job.update(done=done, total=total, message=message)

            def on_status(text: str) -> None:
                job.add_log(text)
                job.update(message=text)

            result = translate_document(
                target,
                provider,
                target_lang=lang,
                source_lang="auto",
                resume=True,
                progress_path=str(ws.progress_path),
                progress_cb=on_progress,
                status_cb=on_status,
                usage_cb=lambda chars: usage_box.append(chars),
                project_root=root,
                polish=True,
                cancel_flag=job.cancel_event.is_set,
            )
            outputs = [str(result)]
            translated_pdf = result.with_suffix('.pdf')
            if translated_pdf.is_file():
                outputs.append(str(translated_pdf))
            ws.record_action(target, "translate", "done", outputs, message="处理完成", source_hash=source_hash)
            status = ws.category_status(target, "translate")
            job.add_log(status)
            _operation_done(root, generation, target, "translate", outputs)
            job.finish("done", status, result={"outputs": outputs, "rel": _rel_of(root, result)})
        except InterruptedError as exc:
            try:
                ws.record_action(target, "translate", "error", message=str(exc))
            except Exception:
                pass
            job.add_log(f"已取消：{exc}")
            job.finish("cancelled", "已取消", error=str(exc))
        except Exception as exc:
            try:
                ws.record_action(target, "translate", "error", message=str(exc))
            except Exception:
                pass
            job.add_log(str(exc))
            job.finish("error", str(exc), error=str(exc))
        finally:
            if usage_box:
                try:
                    UsageLedger(ws.usage_path).record(provider_id, sum(usage_box))
                except Exception:
                    pass

    job = _start_job("translate", worker)
    _log(f"开始翻译：{target.name} → {lang}")
    return {"ok": True, "started": True, "job": job.to_dict()}


@app.post("/api/summarize")
def api_summarize(payload: dict):
    root, _workspace, _index, _history, _agent = _require_project()
    target = _require_source(root, (payload or {}).get("path", ""))
    if target.suffix.lower() != ".pdf":
        raise RuntimeError("只有 PDF 可以生成论文总结。")
    generation = state.generation

    def worker(job: Job) -> None:
        job.add_log(f"AI 总结：{target.name}")
        job.update(message="AI 正在阅读并生成总结…")
        try:
            note = generate_note(root, target)
            rel = _rel_of(root, note)
            with state.lock:
                same_project = state.root == root and state.generation == generation
            if same_project and state.agent is not None:
                pass
            job.finish("done", f"已生成：{rel}", result={"path": str(note), "rel": rel, "name": note.name})
        except Exception as exc:
            job.add_log(str(exc))
            job.finish("error", str(exc), error=str(exc))

    job = _start_job("summarize", worker)
    _log(f"开始 AI 总结：{target.name}")
    return {"ok": True, "started": True, "job": job.to_dict()}


@app.post("/api/md/export")
def api_md_export(payload: dict):
    root, _workspace, _index, _history, _agent = _require_project()
    target = _require_source(root, (payload or {}).get("path", ""))
    if target.suffix.lower() not in {".md", ".markdown"}:
        raise RuntimeError("只有 Markdown 文件可以导出 PDF。")

    def worker(job: Job) -> None:
        job.add_log(f"导出 PDF：{target.name}")
        job.update(message="正在生成 PDF…")
        try:
            output = Path(md_to_pdf(target)).resolve()
            rel = _rel_of(root, output) if root.resolve() in output.parents else str(output)
            job.finish("done", f"已生成：{rel}", result={"path": str(output), "rel": rel, "name": output.name})
        except Exception as exc:
            job.add_log(str(exc))
            job.finish("error", str(exc), error=str(exc))

    job = _start_job("md_export", worker)
    _log(f"开始导出 PDF：{target.name}")
    return {"ok": True, "started": True, "job": job.to_dict()}


def _is_generated_path(root: Path, path: Path) -> bool:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return True
    return any(part in GENERATED_PARTS or part.startswith(".") for part in rel.parts)


def _collect_batch_items(root: Path, entries: list[LibraryEntry], raw_paths: list[Path]) -> list[Path]:
    root = Path(root).resolve()
    seen: dict[str, Path] = {}

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if _is_generated_path(root, resolved) or not resolved.is_file():
            return
        seen.setdefault(str(resolved).casefold(), resolved)

    for entry in entries or []:
        files = getattr(entry, "files", None) or {}
        primary = str(files.get("pdf") or "")
        if not primary:
            continue
        folder = str(getattr(entry, "folder", "") or "")
        add(root / folder / primary)
    for value in raw_paths or []:
        candidate = Path(value)
        try:
            if candidate.parent.resolve() != root:
                continue
        except OSError:
            continue
        add(candidate)
    return sorted(seen.values(), key=lambda p: p.relative_to(root).as_posix().casefold())


@app.get("/api/batch/items")
def api_batch_items():
    root, _workspace, _index, _history, _agent = _require_project()
    index = LibraryIndex(root)
    index.reload()
    scan = scan_project(root, index)
    entries = index.entries()
    paths = _collect_batch_items(root, entries, list(scan.raw) + list(scan.failed))
    items = []
    for path in paths:
        entry = index.entry_for_path(path)
        items.append({
            "rel": _rel_of(root, path),
            "name": path.name,
            "recognized": entry is not None,
            "title": entry.title if entry else "",
            "year": (entry.year if entry else "") or "",
            "authors": [c.display() for c in entry.authors[:3]] if entry else [],
        })
    return {"ok": True, "items": items}


@app.post("/api/batch/organize")
def api_batch_organize(payload: dict):
    root, _workspace, index, _history, _agent = _require_project()
    raw_paths = list((payload or {}).get("paths") or [])
    if not raw_paths:
        raise ValueError("请选择 PDF。")
    selected: list[Path] = []
    for rel in raw_paths:
        target = _safe_path(root, rel)
        if not target.is_file() or target.suffix.lower() != ".pdf":
            continue
        if index.entry_for_path(target) is None:
            selected.append(target)
    if not selected:
        return {
            "ok": True, "started": False,
            "message": "所选 PDF 均已有条目；如需重新识别请逐篇点击“信息”。",
        }
    _log(f"批量识别：{len(selected)} 篇")

    def worker(job: Job) -> None:
        history = HistoryStore(root)
        cache_dir = ProjectPaths.for_root(root).metadata_cache
        batch_index = LibraryIndex(root)
        total = len(selected)
        lock = threading.Lock()
        state_box = {"done": 0, "ok": 0, "errors": []}

        def handle(path: Path) -> None:
            message = None
            try:
                fetcher = MetadataFetcher(cache_dir=cache_dir)
                result = fetcher.fetch(path, allow_local_parse=False)
                if not result.entry or not result.entry.title or result.source == "local":
                    message = f"{path.name}: 常规数据库未命中，请逐篇点击“信息”后使用 AI复核"
                else:
                    with lock:
                        if result.supplement.is_supplement:
                            archive_supplement(
                                root, path, result.entry, index=batch_index,
                                parent_doi=result.supplement.parent_doi,
                                supplement_doi=result.doi,
                            )
                        else:
                            duplicate, _reason, _score = batch_index.find_duplicate(result.entry)
                            if duplicate and duplicate.files.get("pdf"):
                                message = f"{path.name}: 母文章主 PDF 已存在，已跳过"
                            else:
                                archive_pdf(root, path, result.entry, index=batch_index)
            except Exception as exc:
                message = f"{path.name}: {exc}"
            with lock:
                state_box["done"] += 1
                if message is None:
                    state_box["ok"] += 1
                else:
                    state_box["errors"].append(message)
                done = state_box["done"]
            job.add_log(f"({done}/{total}) {path.name}" + (f" · {message}" if message else ""))
            job.update(done=done, total=total, message=f"({done}/{total}) {path.name}")

        try:
            history.begin_group()
            try:
                workers = max(1, min(6, total))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(pool.map(handle, selected))
            finally:
                history.end_group()
            errors = state_box["errors"]
            ok_count = state_box["ok"]
            summary = f"识别并归档 {ok_count} 篇，跳过/失败 {len(errors)} 篇。"
            detail = "\n".join(errors[:12])
            job.update(done=total, total=total, message="完成")
            job.finish("done", summary + (f"\n{detail}" if detail else ""), result={
                "ok_count": ok_count, "errors": errors, "detail": detail, "summary": summary,
            })
        except Exception as exc:
            job.add_log(str(exc))
            job.finish("error", str(exc), error=str(exc))

    job = _start_job("batch_organize", worker, total=len(selected))
    return {"ok": True, "started": True, "job": job.to_dict()}


@app.post("/api/batch/summarize")
def api_batch_summarize(payload: dict):
    root, _workspace, index, _history, _agent = _require_project()
    raw_paths = list((payload or {}).get("paths") or [])
    selected: list[Path] = []
    for rel in raw_paths:
        try:
            target = _safe_path(root, rel)
        except ValueError:
            continue
        if target.is_file() and index.entry_for_path(target) is not None:
            selected.append(target)
    if not selected:
        return {"ok": True, "started": False, "message": "请选择已经识别的 PDF。"}
    _log(f"批量 AI 总结：{len(selected)} 篇")

    def worker(job: Job) -> None:
        history = HistoryStore(root)
        ok_count = 0
        errors: list[str] = []
        total = len(selected)
        try:
            history.begin_group()
            try:
                for i, path in enumerate(selected, 1):
                    job.add_log(f"({i}/{total}) AI 总结：{path.name}")
                    job.update(done=i - 1, total=total, message=path.name)
                    try:
                        generate_note(root, path)
                        ok_count += 1
                    except Exception as exc:
                        errors.append(f"{path.name}: {exc}")
                        job.add_log(f"{path.name}: {exc}")
            finally:
                history.end_group()
            summary = f"成功 {ok_count} 篇，失败 {len(errors)} 篇。"
            detail = "\n".join(errors[:12])
            job.update(done=total, total=total, message="完成")
            job.finish("done", summary + (f"\n{detail}" if detail else ""), result={
                "ok_count": ok_count, "errors": errors, "detail": detail, "summary": summary,
            })
        except Exception as exc:
            job.add_log(str(exc))
            job.finish("error", str(exc), error=str(exc))

    job = _start_job("batch_summarize", worker, total=len(selected))
    return {"ok": True, "started": True, "job": job.to_dict()}


@app.post("/api/batch/export-bibtex")
def api_batch_export_bibtex(payload: dict):
    root, _workspace, index, _history, _agent = _require_project()
    raw_paths = list((payload or {}).get("paths") or [])
    seen: set[str] = set()
    entries: list[LibraryEntry] = []
    for rel in raw_paths:
        try:
            target = _safe_path(root, rel)
        except ValueError:
            continue
        entry = index.entry_for_path(target)
        if entry and entry.id not in seen:
            seen.add(entry.id)
            entries.append(entry)
    if not entries:
        return {"ok": True, "count": 0, "content": "", "message": "请选择已经识别的 PDF。"}
    content = export_bibtex(entries)
    return {"ok": True, "count": len(entries), "content": content, "filename": "library.bib"}


@app.get("/api/settings")
def api_settings_get():
    return {
        "ok": True,
        "settings": _settings_snapshot(),
        "status": _settings_status(),
    }


@app.post("/api/settings/save")
def api_settings_save(payload: dict):
    data = payload or {}
    values: dict[str, str] = {
        "DEFAULT_PROVIDER_PARSE": "mineru",
        "DEFAULT_PROVIDER_TRANSLATE": str(data.get("translate_provider") or "deepl_oneshot"),
        "TEX_BIN_DIR": str(data.get("tex_bin_dir") or "").strip(),
    }
    if values["DEFAULT_PROVIDER_TRANSLATE"] not in TRANSLATION_PROVIDER_NAMES:
        values["DEFAULT_PROVIDER_TRANSLATE"] = "deepl_oneshot"
    if data.get("mineru_token") is not None and str(data.get("mineru_token")).strip():
        values["MINERU_TOKEN"] = str(data.get("mineru_token")).strip()
    try:
        config.set_many(values)
    except FileExistsError:
        raise
    _log("保存设置到 config/.env.local")
    return {
        "ok": True,
        "message": "已保存到 config/.env.local",
        "settings": _settings_snapshot(),
        "status": _settings_status(),
    }


def _doc_names() -> list[str]:
    if not DOCS_ROOT.is_dir():
        return []
    return sorted(p.stem for p in DOCS_ROOT.glob("*.md") if p.is_file())


def _md_to_html(md_text: str) -> str:
    try:
        import markdown as md_lib
        return md_lib.markdown(md_text, extensions=["tables", "fenced_code"])
    except ImportError:
        import html as html_lib
        out = []
        in_code = False
        for line in md_text.split("\n"):
            if line.startswith("```"):
                in_code = not in_code
                out.append("<pre>" if in_code else "</pre>")
                continue
            if in_code:
                out.append(html_lib.escape(line))
                continue
            if line.startswith("# "):
                out.append(f"<h1>{html_lib.escape(line[2:])}</h1>")
            elif line.startswith("## "):
                out.append(f"<h2>{html_lib.escape(line[3:])}</h2>")
            elif line.startswith("### "):
                out.append(f"<h3>{html_lib.escape(line[4:])}</h3>")
            elif line.strip():
                out.append(f"<p>{html_lib.escape(line)}</p>")
        return "\n".join(out)


@app.get("/api/docs")
def api_docs(name: str = "index"):
    names = _doc_names()
    if not names:
        raise KeyError("未找到帮助文档。")
    doc_name = str(name or "index").strip()
    if doc_name.endswith(".md"):
        doc_name = doc_name[:-3]
    if doc_name not in names:
        doc_name = "index" if "index" in names else names[0]
    path = DOCS_ROOT / f"{doc_name}.md"
    text = path.read_text(encoding="utf-8", errors="replace")
    html = _md_to_html(text)
    html = re.sub(
        r'href="([A-Za-z0-9_-]+)\.(?:md|html)"',
        r'href="#" data-doc="\1"',
        html,
    )
    html = re.sub(r"<a href=\"(https?://)", r'<a target="_blank" rel="noopener" href="\1', html)
    title = doc_name
    match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    if match:
        title = re.sub(r"<[^>]+>", "", match.group(1)).strip() or doc_name
        html = re.sub(r"<h1[^>]*>.*?</h1>\s*", "", html, count=1, flags=re.S)
    docs = []
    for stem in names:
        doc_title = stem
        try:
            first = (DOCS_ROOT / f"{stem}.md").read_text(encoding="utf-8", errors="replace")
            for line in first.splitlines():
                if line.startswith("# "):
                    doc_title = line[2:].strip() or stem
                    break
        except OSError:
            pass
        docs.append({"name": stem, "title": doc_title})
    return {"ok": True, "name": doc_name, "title": title, "html": html, "docs": docs}


def _skill_root() -> Path:
    root, *_ = _require_project()
    ProjectPaths.for_root(root).ensure_runtime_gitignore()
    return project_skills_dir(root)


@app.get("/api/skills")
def api_skills_list():
    skill_root = _skill_root()
    skill_root.mkdir(parents=True, exist_ok=True)
    skills = []
    names = sorted(
        (p.name for p in skill_root.iterdir()
         if p.is_dir() and not p.is_symlink() and _valid_skill_name(p.name)),
        key=str.casefold,
    )
    for name in names:
        path = skill_root / name / "SKILL.md"
        content = ""
        if path.is_file():
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                content = ""
        skills.append({"name": name, "content": content})
    return {"ok": True, "skills": skills, "location": ".workknacks/skills/<名称>/SKILL.md"}


@app.post("/api/skills/new")
def api_skills_new(payload: dict):
    skill_root = _skill_root()
    name = str((payload or {}).get("name") or "").strip()
    if not _valid_skill_name(name):
        raise ValueError(f"无效的名称：{name}")
    target = skill_root / name
    existed = (target / "SKILL.md").exists()
    if not existed:
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: 一句话说明这个 Skill 做什么。\n"
            "allowed-tools: Read,Write,Edit,Glob,Grep\n---\n\n"
            f"# {name}\n\n写清楚：目标、适用场景、必须遵守的规则、输出方式。\n",
            encoding="utf-8",
        )
    content = (target / "SKILL.md").read_text(encoding="utf-8", errors="replace") if (target / "SKILL.md").exists() else ""
    return {"ok": True, "name": name, "content": content, "existed": existed}


@app.post("/api/skills/save")
def api_skills_save(payload: dict):
    data = payload or {}
    skill_root = _skill_root()
    name = str(data.get("name") or "").strip()
    if not _valid_skill_name(name):
        raise ValueError(f"无效的名称：{name}")
    target = skill_root / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(str(data.get("content") or ""), encoding="utf-8")
    return {"ok": True, "message": f"已保存 .workknacks/skills/{name}/SKILL.md"}


@app.post("/api/skills/delete")
def api_skills_delete(payload: dict):
    skill_root = _skill_root()
    name = str((payload or {}).get("name") or "").strip()
    if not _valid_skill_name(name):
        raise ValueError(f"无效的名称：{name}")
    target = skill_root / name
    if not target.is_dir():
        raise ValueError(f"Skill 不存在：{name}")
    shutil.rmtree(target, ignore_errors=True)
    return {"ok": True, "message": f"已删除项目 Skill「{name}」"}


@app.post("/api/skills/import")
def api_skills_import(payload: dict):
    data = payload or {}
    text = str(data.get("text") or "")
    filename = str(data.get("filename") or "skill.md").strip()
    skill_root = _skill_root()
    name = ""
    try:
        meta, _body = _frontmatter(text)
        name = str(meta.get("name") or "").strip().strip("\"'")
    except Exception:
        name = ""
    if not _valid_skill_name(name):
        name = Path(filename).stem.strip()
    if not _valid_skill_name(name):
        raise ValueError(f"无法从文件推导 Skill 名称：{filename}")
    target = skill_root / name
    if (target / "SKILL.md").exists() and not data.get("overwrite"):
        return {
            "ok": True,
            "needs_confirm": True,
            "name": name,
            "message": f"Skill「{name}」已存在，是否覆盖？",
        }
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(text, encoding="utf-8")
    return {"ok": True, "name": name, "message": f"已导入为 .workknacks/skills/{name}/SKILL.md"}


@app.get("/")
async def index():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    html = re.sub(
        r'(<meta name="wkn-build" content=")[^"]*(")',
        lambda m: m.group(1) + WEB_BUILD + m.group(2),
        html,
    )
    response = Response(
        html,
        media_type="text/html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
    )
    response.set_cookie(LOCAL_SESSION_COOKIE, LOCAL_SESSION_TOKEN,
                        httponly=True, samesite="strict", path="/")
    return response


app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


def _running_service() -> bool:
    from urllib.request import urlopen
    try:
        with urlopen(f"http://{HOST}:{PORT}/api/version", timeout=1) as response:
            status = json.load(response)
        return status.get("ok") is True and isinstance(status.get("build"), str)
    except Exception:
        return False


def _port_busy() -> bool:
    import socket
    sock = socket.socket()
    sock.settimeout(1)
    try:
        sock.connect((HOST, PORT))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _open_browser() -> None:
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if _running_service():
            webbrowser.open(f"http://{HOST}:{PORT}/")
            return
        time.sleep(0.2)
    logger.warning("浏览器未自动打开，请访问 http://%s:%s/", HOST, PORT)


def _desktop_enabled() -> bool:
    flag = os.environ.get("WORKKNACKS_DESKTOP", "").strip().lower()
    if flag in {"0", "false", "no", "off", "browser"}:
        return False
    try:
        from app.desktop import available
        return available()
    except Exception:
        return False


def main(start_dir: str | None = None) -> None:
    global _PENDING_START_DIR
    import uvicorn

    install_log_handler()
    _PENDING_START_DIR = start_dir
    if _host_only(HOST) not in LOOPBACK_HOSTS:
        raise RuntimeError("仅支持绑定本机回环地址（127.0.0.1 / localhost / ::1）")
    url = f"http://{HOST}:{PORT}/"
    if _port_busy():
        if _running_service():
            if _desktop_enabled():
                try:
                    from app.desktop import run_window
                    run_window(url)
                    return
                except Exception as exc:
                    _log(f"桌面窗口打开失败，改用浏览器：{exc}")
            webbrowser.open(url)
            return
        raise RuntimeError(f"端口 {PORT} 被其他程序占用，请关闭占用程序后重试。")
    try:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        tmp_token = SESSION_TOKEN_FILE.with_suffix(".tmp")
        tmp_token.write_text(LOCAL_SESSION_TOKEN, encoding="utf-8")
        os.replace(tmp_token, SESSION_TOKEN_FILE)
    except OSError:
        pass
    _log(f"启动 WorkKnacks 本地服务：{url}")
    if _desktop_enabled():
        from app.desktop import run_window
        server_obj = uvicorn.Server(uvicorn.Config(
            app, host=HOST, port=PORT, log_level="warning",
            log_config=None, access_log=False,
        ))
        server_thread = threading.Thread(
            target=server_obj.run, daemon=True, name="workknacks-server",
        )
        server_thread.start()
        deadline = time.monotonic() + 12
        while (time.monotonic() < deadline and not server_obj.started
               and server_thread.is_alive()):
            time.sleep(0.05)
        if server_obj.started:
            failed = None
            try:
                run_window(url)
            except Exception as exc:
                failed = exc
            finally:
                server_obj.should_exit = True
                server_thread.join(timeout=8)
            if failed is None:
                _log("WorkKnacks 本地服务已停止。")
                return
            _log(f"桌面窗口启动失败，改用浏览器：{failed}")
        else:
            server_obj.should_exit = True
            server_thread.join(timeout=3)
            _log("桌面窗口启动失败：本地服务未能启动，改用浏览器启动。")
    threading.Thread(target=_open_browser, daemon=True).start()
    try:
        uvicorn.run(app, host=HOST, port=PORT, log_level="warning",
                    log_config=None, access_log=False)
    finally:
        _log("WorkKnacks 本地服务已停止。")


if __name__ == "__main__":
    main()
