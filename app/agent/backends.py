from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .claude_cli import ClaudeCLI, ClaudeCancelled, ClaudeStreamTranslator

DEFAULT_BACKEND = "claude"


class PassthroughTranslator:
    """Default translator for CLIs that already emit WorkKnacks stream events."""

    def feed(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        return [dict(event)] if isinstance(event, dict) else []

    def finish(self) -> list[dict[str, Any]]:
        return []


@dataclass(frozen=True, slots=True)
class BackendSpec:
    id: str
    label: str
    cli_factory: Callable[[], Any]
    translator_factory: Callable[[], Any]
    cancelled_exceptions: tuple[type[BaseException], ...] = ()

    def create_cli(self) -> Any:
        return self.cli_factory()

    def create_translator(self) -> Any:
        return self.translator_factory()

    def is_cancelled(self, exc: BaseException) -> bool:
        return bool(self.cancelled_exceptions) and isinstance(exc, self.cancelled_exceptions)


_BACKENDS: dict[str, BackendSpec] = {}
_BACKEND_LOCK = threading.RLock()


def register_backend(
    name: str,
    cli_factory: Callable[[], Any],
    *,
    label: str | None = None,
    translator_factory: Callable[[], Any] | None = None,
    cancelled_exceptions: Iterable[type[BaseException]] = (),
    replace: bool = False,
) -> BackendSpec:
    """Register a coding-agent CLI backend for ProjectAgent.

    The CLI adapter should expose available(), available_fast(), run(...) and
    cancel() compatible with ClaudeCLI. Raw tool events are normalized by
    translator_factory (identity when omitted).
    """
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("后端名称不能为空。")
    with _BACKEND_LOCK:
        if key in _BACKENDS and not replace:
            raise ValueError(f"后端「{key}」已注册。")
        spec = BackendSpec(
            id=key,
            label=str(label or key).strip() or key,
            cli_factory=cli_factory,
            translator_factory=translator_factory or PassthroughTranslator,
            cancelled_exceptions=tuple(cancelled_exceptions),
        )
        _BACKENDS[key] = spec
        return spec


def unregister_backend(name: str) -> bool:
    key = str(name or "").strip().lower()
    with _BACKEND_LOCK:
        return _BACKENDS.pop(key, None) is not None


def get_backend(name: str | None = None) -> BackendSpec:
    key = str(name or DEFAULT_BACKEND).strip().lower()
    with _BACKEND_LOCK:
        spec = _BACKENDS.get(key)
    if spec is None:
        names = ", ".join(sorted(_BACKENDS))
        raise ValueError(f"未知 AI 后端「{key}」。可用后端：{names or '无'}")
    return spec


def resolve_backend_name(configured: str = "") -> str:
    value = os.environ.get("WORKKNACKS_AI_BACKEND", "").strip() or str(configured or "").strip()
    return (value or DEFAULT_BACKEND).lower()


def list_backends() -> tuple[BackendSpec, ...]:
    with _BACKEND_LOCK:
        return tuple(spec for _, spec in sorted(_BACKENDS.items()))


register_backend(
    DEFAULT_BACKEND,
    ClaudeCLI,
    label="Claude Code",
    translator_factory=ClaudeStreamTranslator,
    cancelled_exceptions=(ClaudeCancelled,),
)
