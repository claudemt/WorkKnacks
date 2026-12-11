from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping


_ENV_ALLOWLIST = {
    'PATH', 'HOME', 'USER', 'LOGNAME', 'SHELL', 'TERM', 'LANG', 'LC_ALL',
    'LC_CTYPE', 'TZ', 'TMPDIR', 'TEMP', 'TMP',
    'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'PATHEXT',
    'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA',
    'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'COMMONPROGRAMFILES',
    'COMMONPROGRAMFILES(X86)', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE',
    'PROCESSOR_IDENTIFIER', 'OS', 'USERNAME', 'USERDOMAIN', 'LOGONSERVER',
    'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
    'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'ALL_PROXY',
    'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS', 'REQUESTS_CA_BUNDLE',
}
_ENV_ALLOWED_PREFIXES = ('ANTHROPIC_', 'CLAUDE_')


def minimal_child_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    source = os.environ if base is None else base
    allowed: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper in _ENV_ALLOWLIST or upper.startswith(_ENV_ALLOWED_PREFIXES):
            allowed[key] = value
    return allowed


@dataclass(slots=True)
class ClaudeCLIOptions:
    model: str = ''
    effort: str = 'medium'
    max_turns: int = 24
    max_budget_usd: float = 0.0
    permission_mode: str = 'acceptEdits'
    tools: tuple[str, ...] | None = ('Read', 'Edit', 'Write', 'Glob', 'Grep')
    bare_mode: bool = True
    strict_mcp: bool = True
    include_partial_messages: bool = True
    deadline_seconds: float = 0.0


@dataclass(slots=True)
class ClaudeRun:
    output: str
    session_id: str
    exit_code: int
    events: list[dict[str, Any]] = field(default_factory=list)
    stderr: str = ''


class ClaudeCancelled(RuntimeError):
    pass


_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000


def _terminate_process_tree(process: subprocess.Popen, grace: float = 3.0) -> None:

    if process.poll() is not None:
        return
    if os.name == 'nt':
        try:
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(process.pid)],
                capture_output=True, timeout=10,
                creationflags=_CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass


class ClaudeCLI:


    def __init__(self, executable: str | None = None):
        self.executable = executable or os.environ.get('CLAUDE_BIN') or shutil.which('claude') or 'claude'
        self._process: subprocess.Popen[str] | None = None
        self._stop: threading.Event | None = None
        self._lock = threading.RLock()
        self._available_cache: tuple[float, bool, str] | None = None
        self._available_checking = False
        self._available_lock = threading.Lock()

    def _cached_available(self) -> tuple[bool, str] | None:
        with self._available_lock:
            cached = self._available_cache
            if cached is not None and time.monotonic() - cached[0] < 60.0:
                return cached[1], cached[2]
        return None

    def available(self) -> tuple[bool, str]:
        cached = self._cached_available()
        if cached is not None:
            return cached
        exe = shutil.which(self.executable) if not Path(self.executable).exists() else self.executable
        if not exe:
            result = (False, '未找到 Claude Code CLI。请先安装并完成 claude auth login。')
        else:
            try:
                proc = subprocess.run(
                    [str(exe), '--version'], capture_output=True, text=True, timeout=8,
                    env=minimal_child_env(),
                )
                version = (proc.stdout or proc.stderr).strip()
                result = (proc.returncode == 0, version or 'Claude Code CLI 可用')
            except Exception as exc:
                result = (False, str(exc))
        with self._available_lock:
            self._available_cache = (time.monotonic(), result[0], result[1])
        return result

    def available_fast(self) -> tuple[bool, str]:
        cached = self._cached_available()
        if cached is not None:
            return cached
        start = False
        with self._available_lock:
            if not self._available_checking:
                self._available_checking = True
                start = True
        if start:
            def warm():
                try:
                    self.available()
                finally:
                    with self._available_lock:
                        self._available_checking = False
            threading.Thread(target=warm, daemon=True).start()
        return True, ''

    def auth_status(self) -> dict[str, Any]:
        try:
            proc = subprocess.run(
                [self.executable, 'auth', 'status'], capture_output=True, text=True, timeout=10,
                env=minimal_child_env(),
            )
            payload = json.loads(proc.stdout or '{}') if (proc.stdout or '').strip().startswith('{') else {}
            payload.setdefault('ok', proc.returncode == 0)
            if proc.stderr.strip():
                payload.setdefault('message', proc.stderr.strip())
            return payload
        except Exception as exc:
            return {'ok': False, 'message': str(exc)}

    def build_command(
        self,
        *,
        session_id: str,
        resume: bool,
        options: ClaudeCLIOptions,
        mcp_config: str | Path | None = None,
        session_name: str = '',
        additional_dirs: Iterable[str | Path] = (),
    ) -> list[str]:
        cmd = [self.executable, '-p', '--output-format', 'stream-json', '--verbose']
        if options.include_partial_messages:
            cmd.append('--include-partial-messages')
        if resume:
            cmd.extend(['--resume', session_id])
        else:
            cmd.extend(['--session-id', session_id])
            if session_name:
                cmd.extend(['--name', session_name[:80]])
        if options.model:
            cmd.extend(['--model', options.model])
        if options.effort:
            cmd.extend(['--effort', options.effort])
        if options.max_turns > 0:
            cmd.extend(['--max-turns', str(options.max_turns)])
        if options.max_budget_usd > 0:
            cmd.extend(['--max-budget-usd', f'{options.max_budget_usd:.4f}'])
        if options.permission_mode:
            cmd.extend(['--permission-mode', options.permission_mode])
        if options.tools is not None:

            cmd.extend(['--tools', ','.join(options.tools)])


        if options.bare_mode:
            cmd.append('--bare')
        safe_dirs: list[str] = []
        for value in additional_dirs:
            path = Path(value).expanduser().resolve()
            if path.is_dir():
                safe_dirs.append(str(path))
        if safe_dirs:
            cmd.append('--add-dir')
            cmd.extend(safe_dirs)
        if options.strict_mcp and mcp_config:


            cmd.extend([
                '--strict-mcp-config', '--mcp-config', str(mcp_config),
                '--disallowedTools', 'mcp__*',
            ])
        return cmd

    def run(
        self,
        prompt: str,
        *,
        cwd: str | Path,
        session_id: str,
        resume: bool,
        options: ClaudeCLIOptions | None = None,
        mcp_config: str | Path | None = None,
        session_name: str = '',
        additional_dirs: Iterable[str | Path] = (),
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_text: Callable[[str], None] | None = None,
    ) -> ClaudeRun:
        options = options or ClaudeCLIOptions()
        command = self.build_command(
            session_id=session_id,
            resume=resume,
            options=options,
            mcp_config=mcp_config,
            session_name=session_name,
            additional_dirs=additional_dirs,
        )
        stop = threading.Event()
        with self._lock:
            if self._process is not None:
                raise RuntimeError('Claude Agent 已在运行')
            self._stop = stop
            popen_kwargs: dict[str, Any] = {
                'cwd': str(Path(cwd).resolve()),
                'stdin': subprocess.PIPE,
                'stdout': subprocess.PIPE,
                'stderr': subprocess.PIPE,
                'text': True,
                'encoding': 'utf-8',
                'errors': 'replace',
                'bufsize': 1,
                'env': minimal_child_env(),
            }
            if os.name == 'nt':
                popen_kwargs['creationflags'] = _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
            else:
                popen_kwargs['start_new_session'] = True
            try:
                self._process = subprocess.Popen(command, **popen_kwargs)
            except FileNotFoundError as exc:
                self._stop = None
                raise RuntimeError('未找到 Claude Code CLI。请先安装 Claude Code。') from exc
            except OSError as exc:
                self._stop = None
                raise RuntimeError(f'无法启动 Claude Code CLI：{exc}') from exc
            process = self._process

        events: list[dict[str, Any]] = []
        streamed: list[str] = []
        streamed_chars = 0
        final_result = ''
        result_error = ''
        stdout_queue: queue.Queue = queue.Queue()
        stderr_chunks: list[str] = []
        stderr_bytes = 0
        stderr_done = threading.Event()
        stderr_lock = threading.Lock()
        max_output_chars = 4_000_000
        max_events = 10_000
        max_stderr_bytes = 64 * 1024

        def _read_stdout() -> None:
            try:
                assert process.stdout is not None
                for raw in process.stdout:
                    stdout_queue.put(('stdout', raw))
            except (OSError, ValueError):
                pass
            finally:
                stdout_queue.put(('stdout_eof', None))

        def _read_stderr() -> None:
            nonlocal stderr_bytes
            try:
                assert process.stderr is not None
                while True:
                    chunk = process.stderr.readline()
                    if not chunk:
                        break
                    with stderr_lock:
                        if stderr_bytes < max_stderr_bytes:
                            piece = str(chunk)[: max_stderr_bytes - stderr_bytes]
                            stderr_chunks.append(piece)
                            stderr_bytes += len(piece)
            except (OSError, ValueError):
                pass
            finally:
                stderr_done.set()

        def _write_stdin() -> None:
            try:
                assert process.stdin is not None
                process.stdin.write(str(prompt))
                process.stdin.flush()
                process.stdin.close()
            except (BrokenPipeError, OSError, ValueError):
                pass

        readers = [
            threading.Thread(target=_read_stdout, name='claude-stdout', daemon=True),
            threading.Thread(target=_read_stderr, name='claude-stderr', daemon=True),
            threading.Thread(target=_write_stdin, name='claude-stdin', daemon=True),
        ]
        for reader in readers:
            reader.start()

        deadline = (
            time.monotonic() + float(options.deadline_seconds)
            if options.deadline_seconds and options.deadline_seconds > 0
            else None
        )
        cancelled = False
        timed_out = False
        failure: BaseException | None = None
        exit_code = -1
        try:
            while True:
                if stop.is_set():
                    cancelled = True
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    timed_out = True
                    break
                try:
                    kind, payload = stdout_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if kind == 'stdout_eof':
                    break
                raw = str(payload)
                line = raw.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    event = {'type': 'raw', 'text': raw.rstrip('\n')}
                if not isinstance(event, dict):
                    continue
                if len(events) < max_events:
                    events.append(event)
                if on_event:
                    on_event(event)
                delta = _text_delta(event)
                if delta:
                    if streamed_chars < max_output_chars:
                        streamed.append(delta)
                        streamed_chars += len(delta)
                    if on_text:
                        on_text(delta)
                if event.get('type') == 'result':
                    if isinstance(event.get('result'), str):
                        final_result = event['result']
                    if event.get('is_error'):
                        result_error = str(event.get('result') or event.get('error') or '')
                event_session = str(event.get('session_id') or event.get('sessionId') or '')
                if event_session:
                    session_id = event_session
        except BaseException as exc:
            failure = exc
        finally:
            if cancelled or timed_out or failure is not None:
                _terminate_process_tree(process)
            try:
                exit_code = process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                _terminate_process_tree(process)
                try:
                    exit_code = process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    exit_code = -1
            stderr_done.wait(timeout=5)
            with stderr_lock:
                stderr = ''.join(stderr_chunks)
            with self._lock:
                self._process = None
                self._stop = None

        if cancelled:
            raise ClaudeCancelled('任务已取消')
        if timed_out:
            raise RuntimeError('Claude Agent 运行超时，已终止进程树')
        if failure is not None:
            raise failure
        output = final_result.strip() or ''.join(streamed).strip()
        if exit_code != 0:
            detail = _strip_telemetry(stderr) or result_error.strip() or final_result.strip() or f'Claude Code exited with {exit_code}'
            raise RuntimeError(detail)
        if result_error:
            raise RuntimeError(_strip_telemetry(stderr) or result_error.strip())
        return ClaudeRun(output=output, session_id=session_id, exit_code=exit_code, events=events, stderr=stderr)

    def cancel(self) -> bool:
        with self._lock:
            process = self._process
            stop = getattr(self, '_stop', None)
            if stop is not None:
                stop.set()
        if process is None or process.poll() is not None:
            return False
        _terminate_process_tree(process)
        return True


def _strip_telemetry(text: str) -> str:


    if not text:
        return text.strip()
    lines = [line for line in text.splitlines() if not line.lstrip().startswith('[claude-code:')]
    return '\n'.join(lines).strip()


def _text_delta(event: dict[str, Any]) -> str:

    if event.get('type') == 'stream_event':
        inner = event.get('event') or {}
        if isinstance(inner, dict):
            delta = inner.get('delta') or {}
            if isinstance(delta, dict) and isinstance(delta.get('text'), str):
                return delta['text']
    if event.get('type') == 'content_block_delta':
        delta = event.get('delta') or {}
        if isinstance(delta, dict) and isinstance(delta.get('text'), str):
            return delta['text']


    if event.get('type') in {'assistant_delta', 'text'} and isinstance(event.get('text'), str):
        return event['text']
    return ''


def _clip_event_text(value: Any, limit: int) -> str:
    text = str(value or '')
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + '…'


def _clean_tool_path(value: Any) -> str:
    text = str(value or '').strip().replace('\\', '/')
    if not text:
        return ''
    marker = '/worktree/'
    if marker in text:
        text = text.rsplit(marker, 1)[-1]
    return _clip_event_text(text, 140)


def _tool_input_summary(name: str, data: Any) -> str:
    if not isinstance(data, dict) or not data:
        return ''
    tool = str(name or '')
    if tool in {'Read', 'Edit', 'Write', 'NotebookEdit'}:
        return _clean_tool_path(data.get('file_path') or data.get('notebook_path') or data.get('path'))
    if tool == 'Glob':
        pattern = str(data.get('pattern') or '').strip()
        base = _clean_tool_path(data.get('path'))
        return _clip_event_text(' '.join(part for part in (pattern, f'@ {base}' if base else '') if part), 140)
    if tool == 'Grep':
        pattern = str(data.get('pattern') or '').strip()
        base = _clean_tool_path(data.get('path'))
        parts = [f'/{pattern}/' if pattern else '', f'@ {base}' if base else '']
        return _clip_event_text(' '.join(part for part in parts if part), 140)
    if tool == 'Bash':
        return _clip_event_text(' '.join(str(data.get('command') or '').split()), 140)
    if tool == 'WebFetch':
        return _clip_event_text(data.get('url') or '', 140)
    if tool in {'WebSearch', 'ToolSearch'}:
        return _clip_event_text(' '.join(str(data.get('query') or '').split()), 140)
    if tool == 'Task':
        return _clip_event_text(' '.join(str(data.get('description') or data.get('prompt') or '').split()), 140)
    for key in ('file_path', 'path', 'pattern', 'query', 'url', 'command', 'description'):
        value = data.get(key)
        if not value:
            continue
        if key in {'file_path', 'path'}:
            return _clean_tool_path(value)
        return _clip_event_text(' '.join(str(value).split()), 140)
    try:
        return _clip_event_text(json.dumps(data, ensure_ascii=False, sort_keys=True), 140)
    except (TypeError, ValueError):
        return ''


class ClaudeStreamTranslator:
    """Convert Claude CLI stream-json events into compact events for the chat UI."""

    def __init__(self) -> None:
        self._blocks: dict[int, dict[str, Any]] = {}
        self._tool_names: dict[str, str] = {}
        self._started_tools: set[str] = set()
        self._summarized_tools: set[str] = set()
        self._saw_stream = False

    def _tool_start(self, out: list[dict[str, Any]], tool_id: str, name: str) -> None:
        if not tool_id or tool_id in self._started_tools:
            if name and tool_id and tool_id not in self._tool_names:
                self._tool_names[tool_id] = name
            return
        self._started_tools.add(tool_id)
        if name:
            self._tool_names[tool_id] = name
        out.append({'type': 'tool_start', 'id': tool_id, 'name': name or self._tool_names.get(tool_id, '')})

    def _tool_input(self, out: list[dict[str, Any]], tool_id: str, name: str, data: Any) -> None:
        if not tool_id or tool_id in self._summarized_tools or not isinstance(data, dict) or not data:
            return
        self._tool_start(out, tool_id, name)
        self._summarized_tools.add(tool_id)
        resolved = name or self._tool_names.get(tool_id, '')
        out.append({
            'type': 'tool_input',
            'id': tool_id,
            'name': resolved,
            'summary': _tool_input_summary(resolved, data),
        })

    def _stream_event(self, inner: Any, out: list[dict[str, Any]]) -> None:
        if not isinstance(inner, dict):
            return
        kind = inner.get('type')
        if kind == 'content_block_start':
            index = inner.get('index', 0)
            block = inner.get('content_block')
            if not isinstance(block, dict):
                return
            info = {
                'type': str(block.get('type') or ''),
                'id': str(block.get('id') or ''),
                'name': str(block.get('name') or ''),
                'json': '',
            }
            if isinstance(block.get('input'), dict) and block.get('input'):
                info['initial'] = block['input']
            self._blocks[index] = info
            if info['type'] == 'tool_use':
                self._tool_start(out, info['id'], info['name'])
            return
        if kind == 'content_block_delta':
            index = inner.get('index', 0)
            block = self._blocks.setdefault(index, {'type': '', 'id': '', 'name': '', 'json': ''})
            delta = inner.get('delta')
            if not isinstance(delta, dict):
                return
            delta_type = delta.get('type')
            if delta_type == 'thinking_delta':
                text = delta.get('thinking')
                if isinstance(text, str) and text:
                    out.append({'type': 'thinking_delta', 'text': _clip_event_text(text, 16000)})
            elif delta_type == 'input_json_delta' and block.get('type') == 'tool_use':
                chunk = delta.get('partial_json')
                if isinstance(chunk, str) and chunk:
                    block['json'] = str(block.get('json') or '') + chunk
                    if len(block['json']) > 20000:
                        block['json'] = block['json'][:20000]
            return
        if kind == 'content_block_stop':
            index = inner.get('index', 0)
            block = self._blocks.pop(index, None)
            if not block:
                return
            if block.get('type') == 'thinking':
                out.append({'type': 'thinking_end'})
            elif block.get('type') == 'tool_use':
                data: Any = None
                raw = str(block.get('json') or '').strip()
                if raw:
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        data = None
                if not isinstance(data, dict):
                    data = block.get('initial') if isinstance(block.get('initial'), dict) else None
                self._tool_input(out, str(block.get('id') or ''), str(block.get('name') or ''), data)

    def _tool_result(self, block: dict[str, Any], out: list[dict[str, Any]]) -> None:
        tool_id = str(block.get('tool_use_id') or '')
        raw = block.get('content')
        if isinstance(raw, list):
            parts = [
                str(item.get('text') or '')
                for item in raw
                if isinstance(item, dict) and item.get('type') == 'text'
            ]
            text = '\n'.join(part for part in parts if part)
        elif isinstance(raw, str):
            text = raw
        else:
            text = ''
        out.append({
            'type': 'tool_result',
            'id': tool_id,
            'name': self._tool_names.get(tool_id, ''),
            'is_error': bool(block.get('is_error')),
            'summary': _clip_event_text(' '.join(text.split()), 240),
        })

    def feed(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not isinstance(event, dict):
            return out
        event_type = event.get('type')
        if event_type == 'stream_event':
            self._saw_stream = True
            self._stream_event(event.get('event'), out)
            return out
        if event_type in {'assistant', 'user'}:
            message = event.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            if not isinstance(content, list):
                return out
            for block in content:
                if not isinstance(block, dict):
                    continue
                block_type = block.get('type')
                if event_type == 'user':
                    if block_type == 'tool_result':
                        self._tool_result(block, out)
                    continue
                if block_type == 'thinking':
                    if self._saw_stream:
                        continue
                    text = block.get('thinking')
                    if isinstance(text, str) and text:
                        out.append({'type': 'thinking_delta', 'text': _clip_event_text(text, 16000)})
                        out.append({'type': 'thinking_end'})
                elif block_type == 'text':
                    if self._saw_stream:
                        continue
                    text = block.get('text')
                    if isinstance(text, str) and text:
                        out.append({'type': 'text', 'text': text})
                elif block_type == 'tool_use':
                    tool_id = str(block.get('id') or '')
                    name = str(block.get('name') or '')
                    self._tool_start(out, tool_id, name)
                    self._tool_input(out, tool_id, name, block.get('input'))
        return out

    def finish(self) -> list[dict[str, Any]]:
        open_thinking = any(block.get('type') == 'thinking' for block in self._blocks.values())
        self._blocks.clear()
        return [{'type': 'thinking_end'}] if open_thinking else []
