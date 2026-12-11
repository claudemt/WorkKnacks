from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable
from fastapi import APIRouter

from app.agent.backends import PassthroughTranslator
from app.agent.mentions import completion_data
from app.agent.skills import list_skills
from app.library.reproduce import run_reproduce_changes


class AiRun:
    def __init__(self, *, root, generation: int, agent, session_id: str | None):
        self.id = uuid.uuid4().hex[:12]
        self.root = root
        self.generation = generation
        self.agent = agent
        self.session_id = session_id
        self.status = "running"
        self.events: list[dict[str, Any]] = []
        self.changes: list[Any] = []
        self.applying = False
        self.applied = False
        self.created = time.time()
        self.lock = threading.RLock()

    def append(self, event: dict[str, Any], terminal: str | None = None) -> None:
        with self.lock:
            self.events.append(event)
            if terminal:
                self.status = terminal

    def read(self, after: int) -> dict[str, Any]:
        with self.lock:
            events = self.events[after:]
            return {
                "id": self.id,
                "status": self.status,
                "events": events,
                "next": len(self.events),
            }


def serialize_changes(changes: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": index,
            "relative_path": change.relative_path,
            "kind": change.kind,
            "reason": change.reason or "",
            "diff": change.text_diff(),
        }
        for index, change in enumerate(changes)
    ]


class AIChatService:
    """Registers the reusable AI chat HTTP API on an existing app state."""

    def __init__(self, *, state, require_project: Callable[[], Any], log: Callable[[str], None]):
        self.state = state
        self.require_project = require_project
        self.log = log
        self.router = APIRouter()
        self._register_routes()

    def active_run(self) -> AiRun | None:
        with self.state.lock:
            run = self.state.active_run
        if run is not None and run.status == "running":
            return run
        return None

    def sessions_payload(self, agent) -> dict[str, Any]:
        sessions = agent.sessions.list()
        try:
            revision = list(agent.sessions.revision())
        except Exception:
            revision = [0, 0]
        return {
            "sessions": [
                {
                    "id": item.id,
                    "title": item.title,
                    "created_at": item.created_at,
                    "updated_at": item.updated_at,
                    "message_count": item.message_count,
                    "native_started": item.native_started,
                }
                for item in sessions
            ],
            "revision": revision,
        }

    def cli_status(self, agent) -> dict[str, Any]:
        try:
            fast = getattr(agent.cli, "available_fast", None)
            ok, message = fast() if callable(fast) else agent.cli.available()
            return {"available": bool(ok), "message": message}
        except Exception as exc:
            return {"available": False, "message": str(exc)}

    def backend_info(self, agent) -> dict[str, Any]:
        return {
            "id": str(getattr(agent, "backend_id", "claude") or "claude"),
            "label": str(getattr(agent, "backend_label", "Claude Code") or "Claude Code"),
        }

    def _register_routes(self) -> None:
        router = self.router
        router.add_api_route("/api/ai/sessions", self.api_ai_sessions, methods=["GET"])
        router.add_api_route("/api/ai/session/{session_id}", self.api_ai_session, methods=["GET"])
        router.add_api_route("/api/ai/session/rename", self.api_ai_session_rename, methods=["POST"])
        router.add_api_route("/api/ai/session/delete", self.api_ai_session_delete, methods=["POST"])
        router.add_api_route("/api/ai/completion", self.api_ai_completion, methods=["GET"])
        router.add_api_route("/api/ai/undo-state", self.api_ai_undo_state, methods=["GET"])
        router.add_api_route("/api/ai/undo", self.api_ai_undo, methods=["POST"])
        router.add_api_route("/api/ai/run", self.api_ai_run, methods=["POST"])
        router.add_api_route("/api/ai/run/{run_id}", self.api_ai_run_status, methods=["GET"])
        router.add_api_route("/api/ai/run/{run_id}/cancel", self.api_ai_run_cancel, methods=["POST"])
        router.add_api_route("/api/ai/run/{run_id}/apply", self.api_ai_run_apply, methods=["POST"])
        router.add_api_route("/api/ai/run/{run_id}/discard", self.api_ai_run_discard, methods=["POST"])

    def api_ai_sessions(self):
        _root, _workspace, _index, _history, agent = self.require_project()
        payload = self.sessions_payload(agent)
        active = self.active_run()
        payload.update({
            "ok": True,
            "running": bool(active),
            "active_run": active.id if active else "",
            "cli": self.cli_status(agent),
            "backend": self.backend_info(agent),
        })
        return payload

    def api_ai_session(self, session_id: str):
        _root, _workspace, _index, _history, agent = self.require_project()
        info = agent.sessions.info(session_id)
        if info is None:
            raise KeyError("会话不存在或已删除。")
        records = agent.sessions.read(session_id)
        messages = []
        for record in records:
            role = str(record.get("role") or "")
            if role not in {"user", "assistant"}:
                continue
            messages.append({
                "role": role,
                "content": str(record.get("content") or ""),
                "ts": str(record.get("ts") or ""),
                "automatic": bool(record.get("automatic")),
                "task_kind": str(record.get("task_kind") or ""),
            })
        return {"ok": True, "id": session_id, "title": info.title, "messages": messages}

    def api_ai_session_rename(self, payload: dict):
        _root, _workspace, _index, _history, agent = self.require_project()
        data = payload or {}
        session_id = str(data.get("session_id") or "")
        title = str(data.get("title") or "").strip()
        if not title:
            raise ValueError("标题不能为空。")
        if agent.sessions.info(session_id) is None:
            raise KeyError("会话不存在或已删除。")
        agent.sessions.rename(session_id, title)
        info = agent.sessions.info(session_id)
        return {"ok": True, "title": info.title if info else title}

    def api_ai_session_delete(self, payload: dict):
        _root, _workspace, _index, _history, agent = self.require_project()
        session_id = str((payload or {}).get("session_id") or "")
        active = self.active_run()
        if active is not None and active.session_id == session_id:
            raise RuntimeError("该对话正在处理中，请先停止任务。")
        if agent.sessions.info(session_id) is None:
            raise KeyError("会话不存在或已删除。")
        agent.sessions.delete(session_id)
        return {"ok": True, "message": "已删除当前对话"}

    def api_ai_completion(self):
        root, *_ = self.require_project()
        try:
            data = completion_data(root)
        except Exception:
            data = {"file": []}
        try:
            specs = list_skills(root)
        except Exception:
            specs = []
        return {
            "ok": True,
            "files": list(data.get("file") or []),
            "skills": [spec.name for spec in specs],
            "skill_details": [
                {
                    "name": spec.name,
                    "label": spec.label,
                    "description": spec.description[:400],
                    "source": spec.source,
                    "source_label": spec.source_label(),
                    "allowed_tools": list(spec.allowed_tools),
                }
                for spec in specs
            ],
        }

    def api_ai_undo_state(self):
        _root, _workspace, _index, _history, agent = self.require_project()
        backup = agent.latest_backup()
        if backup is not None:
            return {"ok": True, "available": True, "already_undone": False}
        previous = agent.latest_backup(include_undone=True)
        return {"ok": True, "available": False, "already_undone": previous is not None}

    def api_ai_undo(self):
        root, *_rest, agent = self.require_project()
        backup = agent.latest_backup()
        if backup is None:
            previous = agent.latest_backup(include_undone=True)
            message = "最近一次 AI 写回已经撤销。" if previous is not None else "当前项目没有可撤销的 AI 写回。"
            return {"ok": True, "restored": [], "message": message}
        restored = agent.undo_backup(backup)
        self.log(f"撤销 AI 写回：{len(restored)} 个文件")
        return {"ok": True, "restored": restored, "message": f"已撤销 {len(restored)} 个文件"}

    def api_ai_run(self, payload: dict):
        data = payload or {}
        root, _workspace, _index, _history, agent = self.require_project()
        message = str(data.get("message") or "").strip()
        if not message:
            raise ValueError("请输入要发送给 AI 的内容。")
        session_id = data.get("session_id") or None
        extra_skills = [str(item) for item in (data.get("extra_skills") or []) if str(item).strip()]
        with self.state.lock:
            existing = self.state.active_run
            if existing is not None and existing.status == "running":
                raise RuntimeError("AI 正在处理任务，请稍候或先停止当前任务。")
            generation = self.state.generation
            run = AiRun(root=root, generation=generation, agent=agent, session_id=session_id)
            self.state.active_run = run
            self.state.ai_runs[run.id] = run
            old_ids = [rid for rid, item in self.state.ai_runs.items()
                       if item.status != "running" and rid != run.id]
            for rid in old_ids[:-20]:
                self.state.ai_runs.pop(rid, None)

        def worker() -> None:
            try:
                make_translator = getattr(agent, "stream_translator", None)
                translator = make_translator() if callable(make_translator) else PassthroughTranslator()

                def on_event(event: dict) -> None:
                    for item in translator.feed(event):
                        run.append(item)

                result = agent.run(
                    message,
                    session_id=session_id,
                    extra_skills=tuple(extra_skills),
                    on_event=on_event,
                    on_text=lambda text: run.append({"type": "text", "text": text}),
                )
                for item in translator.finish():
                    run.append(item)
                changes = list(result.pending_changes or [])
                blocked = list(result.blocked_changes or [])
                with run.lock:
                    run.changes = changes
                    run.session_id = result.session_id
                run.append(
                    {
                        "type": "done",
                        "session_id": result.session_id,
                        "output": result.output,
                        "pending_changes": serialize_changes(changes),
                        "blocked_changes": [
                            {"relative_path": item.relative_path, "reason": item.reason}
                            for item in blocked
                        ],
                        "context_files": list(result.context_files or []),
                    },
                    terminal="done",
                )
            except Exception as exc:
                check_cancel = getattr(agent, "is_cancelled_error", None)
                if callable(check_cancel) and check_cancel(exc):
                    run.append(
                        {"type": "cancelled", "message": "本轮任务已取消，未收集任何改动。"},
                        terminal="cancelled",
                    )
                else:
                    message_text = str(exc) or "AI 任务失败"
                    run.append({"type": "error", "message": message_text}, terminal="error")
                    self.log(f"AI 任务失败：{message_text}")
            finally:
                with self.state.lock:
                    if self.state.active_run is run:
                        self.state.active_run = None

        threading.Thread(target=worker, daemon=True, name=f"wk-ai-{run.id}").start()
        self.log(f"AI 任务开始：{message[:60]}")
        return {"ok": True, "run": {"id": run.id, "status": run.status, "session_id": run.session_id}}

    def api_ai_run_status(self, run_id: str, after: int = 0):
        with self.state.lock:
            run = self.state.ai_runs.get(run_id)
        if run is None:
            raise KeyError("AI 任务不存在或已过期。")
        payload = run.read(max(0, int(after)))
        payload["ok"] = True
        return payload

    def api_ai_run_cancel(self, run_id: str):
        with self.state.lock:
            run = self.state.ai_runs.get(run_id)
        if run is None:
            raise KeyError("AI 任务不存在或已过期。")
        stopping = False
        try:
            stopping = bool(run.agent.cancel())
        except Exception:
            stopping = False
        return {"ok": True, "stopping": stopping}

    def api_ai_run_apply(self, run_id: str):
        with self.state.lock:
            run = self.state.ai_runs.get(run_id)
        if run is None:
            raise KeyError("AI 任务不存在或已过期。")
        with run.lock:
            if run.applying:
                raise RuntimeError("正在写回中，请稍候。")
            changes = list(run.changes)
            if not changes:
                raise ValueError("没有可写回的改动。")
            run.applying = True
        try:
            run.agent.apply_changes(changes)
            reproduce: dict[str, object] = {"scripts": [], "compiled": [], "build_errors": []}
            try:
                reproduce = run_reproduce_changes(run.root, changes)
            except Exception as exc:
                reproduce = {
                    "scripts": [], "compiled": [],
                    "build_errors": [{"source": "", "error": str(exc)}],
                }
            compiled_reads = [str(item) for item in (reproduce.get("compiled") or [])]
            compiled_set = set(compiled_reads)
            remaining = [
                change for change in changes
                if str(change.relative_path).replace(chr(92), "/") not in compiled_set
            ] if compiled_set else changes
            compiled = [*compiled_reads, *run.agent.recompile_changed_latex(remaining)]
            with run.lock:
                run.changes = []
                run.applied = True
            scripts_total = len(reproduce.get("scripts") or [])
            scripts_failed = sum(1 for item in (reproduce.get("scripts") or []) if not item.get("ok"))
            build_failed = len(reproduce.get("build_errors") or [])
            parts = [f"已写回 {len(changes)} 个文件"]
            if scripts_total:
                parts.append(f"已运行生成脚本 ×{scripts_total}（成功 {scripts_total - scripts_failed}）")
            if compiled:
                parts.append(f"已重编译 PDF ×{len(compiled)}")
            if scripts_failed or build_failed:
                parts.append(f"部分复现步骤失败（脚本 {scripts_failed}，编译 {build_failed}）")
            message = "，".join(parts)
            self.log(f"AI 写回：{len(changes)} 个文件；{message}")
            return {
                "ok": True, "applied": len(changes), "compiled": compiled,
                "reproduce": reproduce, "message": message,
            }
        except Exception:
            with run.lock:
                run.applying = False
            raise
        finally:
            with run.lock:
                if run.status == "running":
                    run.applying = False

    def api_ai_run_discard(self, run_id: str):
        with self.state.lock:
            run = self.state.ai_runs.get(run_id)
        if run is None:
            return {"ok": True}
        with run.lock:
            run.changes = []
            run.applied = False
        return {"ok": True}
