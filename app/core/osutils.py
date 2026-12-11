from __future__ import annotations

import atexit
import errno
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path


def same_file(a: str | Path, b: str | Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _same_path(src: Path, dst: Path) -> bool:
    try:
        if src.resolve() == dst.resolve():
            return True
    except OSError:
        pass
    return same_file(src, dst)


def _move_file_no_clobber(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
    except FileExistsError:
        raise FileExistsError(f'目标已存在，拒绝覆盖：{dst}') from None
    os.close(fd)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if getattr(exc, 'errno', None) == errno.EXDEV:
            try:
                shutil.copy2(src, dst)
            except BaseException:
                try:
                    os.unlink(dst)
                except OSError:
                    pass
                raise
            os.unlink(src)
        else:
            try:
                os.unlink(dst)
            except OSError:
                pass
            raise


def _move_dir_no_clobber(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)
    except OSError as exc:
        if getattr(exc, 'errno', None) == errno.EXDEV:
            if dst.exists() or dst.is_symlink():
                raise FileExistsError(f'目标已存在，拒绝覆盖：{dst}') from exc
            shutil.move(str(src), str(dst))
            return
        raise


def move_no_clobber(source: str | Path, target: str | Path) -> None:
    src, dst = Path(source), Path(target)
    if _same_path(src, dst):
        return
    if dst.exists() or dst.is_symlink():
        raise FileExistsError(f'目标已存在，拒绝覆盖：{dst}')
    if src.is_dir() and not src.is_symlink():
        _move_dir_no_clobber(src, dst)
    else:
        _move_file_no_clobber(src, dst)


def rename_no_clobber(source: str | Path, target: str | Path) -> None:
    src, dst = Path(source), Path(target)
    if str(src) == str(dst):
        return
    if dst.exists() or dst.is_symlink():
        if same_file(src, dst) and os.path.normcase(str(src)) == os.path.normcase(str(dst)):
            os.replace(src, dst)
            return
        raise FileExistsError(f'目标已存在，拒绝覆盖：{dst}')
    os.rename(src, dst)


def open_path(path: str | Path) -> None:
    target = str(Path(path).expanduser().resolve())
    if os.name == 'nt':
        os.startfile(target)
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', target])
    else:
        subprocess.Popen(['xdg-open', target])


def reveal_path(path: str | Path) -> None:
    target = Path(path).expanduser().resolve()
    if os.name == 'nt':
        subprocess.Popen(['explorer', '/select,', str(target)])
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', str(target)])
    else:
        open_path(target.parent)


_PICKER_WORKER_SCRIPT = """
import json
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog

root = tk.Tk()
root.withdraw()
try:
    root.attributes('-topmost', True)
except Exception:
    pass
root.update()
commands = queue.Queue()


def read_commands():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get('cmd') == 'quit':
            commands.put(None)
            return
        commands.put(message)
    commands.put(None)


threading.Thread(target=read_commands, daemon=True).start()


def respond(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + '\\n')
    sys.stdout.flush()


def poll():
    try:
        while True:
            message = commands.get_nowait()
            if message is None:
                root.destroy()
                return
            initial = str(message.get('initial') or '')
            kwargs = {'title': '打开文件夹', 'mustexist': True}
            if initial:
                kwargs['initialdir'] = initial
            try:
                root.update()
                path = filedialog.askdirectory(**kwargs)
                respond({'ok': True, 'path': path or ''})
            except Exception as exc:
                respond({'ok': False, 'error': str(exc)})
    except queue.Empty:
        pass
    root.after(15, poll)


respond({'ready': True})
root.after(15, poll)
root.mainloop()
"""

_PICK_FOLDER_SCRIPT = """
import sys
import tkinter as tk
from tkinter import filedialog

root = tk.Tk()
root.withdraw()
root.attributes('-topmost', True)
root.update()
initial = sys.argv[1] if len(sys.argv) > 1 else ''
kwargs = {'title': '打开文件夹', 'mustexist': True}
if initial:
    kwargs['initialdir'] = initial
path = filedialog.askdirectory(**kwargs)
root.destroy()
sys.stdout.write(path or '')
"""


class _FolderPickerWorker:
    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue = queue.Queue()
        self._ready = False

    @staticmethod
    def _read_lines(proc, lines) -> None:
        try:
            for line in proc.stdout:
                lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)

    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        env = dict(os.environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        self._proc = subprocess.Popen(
            [sys.executable, '-u', '-c', _PICKER_WORKER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            bufsize=1,
            env=env,
        )
        self._lines = queue.Queue()
        self._ready = False
        threading.Thread(
            target=self._read_lines, args=(self._proc, self._lines), daemon=True,
        ).start()

    def wait_ready(self, timeout: float = 4.0) -> None:
        if self._ready:
            return
        self.start()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('文件夹选择窗口启动超时')
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise RuntimeError('文件夹选择窗口启动超时') from exc
            if line is None:
                raise RuntimeError('文件夹选择窗口已退出')
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get('ready'):
                self._ready = True
                return

    def ask(self, initial: str = '', timeout: float = 900.0) -> str:
        self.wait_ready()
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError('文件夹选择窗口未启动')
        payload = json.dumps({'cmd': 'pick', 'initial': str(initial or '')}, ensure_ascii=False) + '\n'
        try:
            self._proc.stdin.write(payload)
            self._proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise RuntimeError(f'无法打开文件夹选择窗口：{exc}') from exc
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('选择文件夹超时')
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError('选择文件夹超时') from exc
            if line is None:
                raise RuntimeError('文件夹选择窗口已退出')
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get('ok'):
                return str(message.get('path') or '').strip()
            raise RuntimeError(f"无法打开文件夹选择窗口：{message.get('error') or '未知错误'}")

    def close(self) -> None:
        proc, self._proc = self._proc, None
        self._ready = False
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(json.dumps({'cmd': 'quit'}) + '\n')
                proc.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=0.6)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=0.6)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass


_PICKER_LOCK = threading.Lock()
_PICKER: _FolderPickerWorker | None = None


def _discard_folder_picker_locked() -> None:
    global _PICKER
    worker, _PICKER = _PICKER, None
    if worker is not None:
        worker.close()


def warm_folder_picker() -> None:
    def run() -> None:
        global _PICKER
        with _PICKER_LOCK:
            try:
                if _PICKER is None:
                    _PICKER = _FolderPickerWorker()
                _PICKER.wait_ready()
            except Exception:
                _discard_folder_picker_locked()

    threading.Thread(target=run, daemon=True, name='workknacks-folder-picker').start()


def close_folder_picker() -> None:
    with _PICKER_LOCK:
        _discard_folder_picker_locked()


def _pick_folder_once(initial: str = '') -> str:
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    try:
        proc = subprocess.run(
            [sys.executable, '-c', _PICK_FOLDER_SCRIPT, str(initial or '')],
            capture_output=True, timeout=900, env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f'无法打开文件夹选择窗口：{exc}') from exc
    if proc.returncode != 0:
        lines = proc.stderr.decode('utf-8', errors='replace').strip().splitlines()
        detail = f'：{lines[-1]}' if lines else ''
        raise RuntimeError(f'无法打开文件夹选择窗口{detail}')
    return proc.stdout.decode('utf-8', errors='replace').strip()


def pick_folder(initial: str = '') -> str:
    global _PICKER
    with _PICKER_LOCK:
        try:
            if _PICKER is None:
                _PICKER = _FolderPickerWorker()
            return _PICKER.ask(initial)
        except TimeoutError as exc:
            _discard_folder_picker_locked()
            raise RuntimeError(f'无法打开文件夹选择窗口：{exc}') from exc
        except Exception:
            _discard_folder_picker_locked()
        return _pick_folder_once(initial)


atexit.register(close_folder_picker)
