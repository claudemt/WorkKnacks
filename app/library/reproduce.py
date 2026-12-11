from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path, PurePosixPath


def _read_dir_for_change(root: Path, rel: str) -> tuple[Path, Path] | None:
    parts = PurePosixPath(str(rel).replace(chr(92), '/')).parts
    for index in range(len(parts) - 2, -1, -1):
        if parts[index] == 'read':
            read_rel = PurePosixPath(*parts[: index + 1])
            read_dir = (root / Path(*read_rel.parts)).resolve()
            try:
                read_dir.relative_to(root.resolve())
            except ValueError:
                return None
            if read_dir.is_dir():
                return read_rel, read_dir
    return None


def _script_env(root: Path, temp_dir: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    allow = {
        'PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC',
        'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'LOCALAPPDATA', 'APPDATA',
        'LANG', 'LC_ALL', 'PYTHONUTF8', 'TEX_BIN_DIR',
    }
    for key, value in os.environ.items():
        if key.upper() in allow:
            env[key] = value
    for leaf, names in (
        ('tmp', ('TEMP', 'TMP', 'TMPDIR')),
        ('mpl', ('MPLCONFIGDIR',)),
    ):
        directory = temp_dir / leaf
        directory.mkdir(parents=True, exist_ok=True)
        env.update(dict.fromkeys(names, str(directory)))
    env['HOME'] = str(temp_dir)
    env['USERPROFILE'] = str(temp_dir)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['WORKKNACKS_PROJECT_ROOT'] = str(root)
    previous = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = os.pathsep.join([str(root)] + ([previous] if previous else []))
    return env


def _tail(text: str, limit: int = 4000) -> str:
    text = str(text or '')
    return text if len(text) <= limit else text[-limit:]


def run_reproduce_changes(root: str | Path, changes) -> dict[str, object]:
    root_path = Path(root).expanduser().resolve()
    affected: dict[Path, dict[str, bool]] = {}
    for change in changes:
        rel = str(getattr(change, 'relative_path', '') or '').replace(chr(92), '/')
        if not rel:
            continue
        found = _read_dir_for_change(root_path, rel)
        if found is None:
            continue
        read_rel, read_dir = found
        entry = affected.setdefault(read_dir, {'scripts': False, 'build': False})
        parts = PurePosixPath(rel).parts
        name = parts[-1] if parts else ''
        if name == 'read.tex':
            entry['build'] = True
        if name.endswith('.py'):
            entry['scripts'] = True
        if name == 'read.tex' or (len(parts) >= 2 and parts[-2] == 'figures'):
            entry['build'] = True

    scripts_result: list[dict[str, object]] = []
    compiled: list[str] = []
    build_errors: list[dict[str, object]] = []
    if not affected:
        return {'scripts': scripts_result, 'compiled': compiled, 'build_errors': build_errors}

    tmp_base = root_path / '.workknacks' / 'tmp' / 'reproduce'
    tmp_base.mkdir(parents=True, exist_ok=True)
    run_tmp = Path(tempfile.mkdtemp(prefix=f'{uuid.uuid4().hex[:8]}-', dir=str(tmp_base)))
    env = _script_env(root_path, run_tmp)
    try:
        for read_dir, flags in sorted(affected.items()):
            figures_dir = read_dir / 'figures'
            if flags['scripts'] and figures_dir.is_dir():
                scripts = sorted(
                    (
                        item for item in figures_dir.iterdir()
                        if item.is_file()
                        and item.suffix.lower() == '.py'
                        and not item.name.startswith(('_', '.'))
                        and not item.is_symlink()
                    ),
                    key=lambda item: item.name.casefold(),
                )
                for script in scripts:
                    rel_script = script.relative_to(root_path).as_posix()
                    record: dict[str, object] = {
                        'script': rel_script, 'ok': False, 'returncode': None, 'output': '',
                    }
                    try:
                        completed = subprocess.run(
                            [sys.executable, '-B', '-X', 'utf8', str(script)],
                            cwd=figures_dir,
                            env=env,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            timeout=300,
                        )
                        record['returncode'] = completed.returncode
                        record['ok'] = completed.returncode == 0
                        record['output'] = _tail(completed.stdout.decode('utf-8', errors='replace'))
                    except subprocess.TimeoutExpired as exc:
                        output = exc.stdout.decode('utf-8', errors='replace') if isinstance(exc.stdout, bytes) else (exc.stdout or '')
                        record['output'] = _tail(output + chr(10) + '生成脚本超时（300 秒）')
                    except Exception as exc:
                        record['output'] = f'{type(exc).__name__}: {exc}'
                    scripts_result.append(record)
            if (read_dir / 'read.tex').is_file() and (flags['build'] or any(
                str(item.get('script', '')).startswith(read_dir.relative_to(root_path).as_posix() + '/figures/')
                for item in scripts_result
            )):
                read_rel = (read_dir / 'read.tex').relative_to(root_path).as_posix()
                try:
                    from app.preamble_assets.preamble import compile_report

                    compile_report(read_dir, passes=2, source_name='read.tex')
                    compiled.append(read_rel)
                except Exception as exc:
                    build_errors.append({'source': read_rel, 'error': _tail(str(exc), 6000)})
    finally:
        shutil.rmtree(run_tmp, ignore_errors=True)
    return {'scripts': scripts_result, 'compiled': compiled, 'build_errors': build_errors}
