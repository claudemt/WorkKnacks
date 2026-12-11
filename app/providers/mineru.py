from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .base import ParseProvider, ProviderMeta, ProviderRegistry


FLASH_MAX_BYTES = 10 * 1024 * 1024
IMAGE_PRIORITY = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tif', '.tiff', '.svg', '.pdf', '.eps')
IMAGE_EXTENSIONS = set(IMAGE_PRIORITY)
MAX_BUILD_FILES = 10000
MAX_BUILD_BYTES = 512 * 1024 * 1024
TEX_TRUST_ENV = 'WORKKNACKS_TEX_TRUST'
TEX_TRUST_MARKER = 'tex-trusted'
_TRUST_VALUES = {'1', 'true', 'yes', 'on'}


@dataclass(slots=True)
class PreviewResult:
    text_path: str
    actual_pages: str
    provider: str = 'mineru'
    warnings: list[str] = field(default_factory=list)
    input_sha256: str = ''

    def __fspath__(self) -> str:
        return self.text_path

    def __str__(self) -> str:
        return self.text_path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _run(
    cmd: list[str], *, timeout: int, cwd: str | Path | None = None, env: dict | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout,
        cwd=str(Path(cwd).resolve()) if cwd is not None else None,
        env=env,
    )


def _output_error(result: subprocess.CompletedProcess[str], prefix: str,
                  token: str = '') -> RuntimeError:
    text = (result.stderr or result.stdout or '').strip()
    if token:
        text = text.replace(token, '***')
    if result.returncode == 4 or '10mb' in text.casefold() or 'lightweight api limit' in text.casefold():
        return RuntimeError(
            f'{prefix}: 文件超过 MinerU flash-extract 的 10MB/20页限制。'
            '完整解析必须使用标准 extract；请先运行 mineru-open-api auth 或配置 MINERU_TOKEN。'
        )
    return RuntimeError(f'{prefix}: {text[-1200:] or f"exit {result.returncode}"}')


def _copy_unique(source: Path, destination_dir: Path) -> Path:
    destination_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[^\w.-]+', '-', source.stem, flags=re.UNICODE).strip('-') or 'figure'
    suffix = source.suffix.lower()
    target = destination_dir / f'{stem}{suffix}'
    number = 2
    while target.exists():
        target = destination_dir / f'{stem}-{number}{suffix}'
        number += 1
    shutil.copy2(source, target)
    return target


def _neutralize_missing_figures(
    text: str,
    resolve: Callable[[str], str | None],
    missing_placeholder: Callable[[str], str],
) -> str:

    out: list[str] = []
    i, n = 0, len(text)
    prefix = '\\pandocbounded{'
    while i < n:
        if text.startswith(prefix, i):
            depth = 1
            j = i + len(prefix)
            while j < n and depth:
                if text[j] == '{':
                    depth += 1
                elif text[j] == '}':
                    depth -= 1
                j += 1
            inner = text[i + len(prefix): j - 1]
            match = re.match(r'\\includegraphics(\s*\[[^\]]*\])?\s*\{([^}]+)\}', inner)
            if match and resolve(match.group(2).strip()) is None:
                out.append(missing_placeholder(match.group(2).strip()))
            else:
                out.append(text[i:j])
            i = j
        else:
            out.append(text[i])
            i += 1
    return ''.join(out)


def _normalize_latex(raw_dir: Path, output_dir: Path) -> Path:
    tex_files = [p for p in raw_dir.rglob('*.tex') if p.is_file()]
    if not tex_files:
        raise RuntimeError('MinerU 标准 extract 已完成，但未找到 LaTeX 输出。请确认 CLI 支持 -f latex。')


    source_tex = max(tex_files, key=lambda p: (p.stat().st_size, p.stat().st_mtime_ns))
    text = source_tex.read_text(encoding='utf-8', errors='replace')

    figures = output_dir / 'figures'
    figures.mkdir(parents=True, exist_ok=True)

    image_map: dict[str, tuple[str, str] | None] = {}
    figure_entries: list[dict] = []

    def register(key: str, identity: str, replacement: str) -> None:
        if not key:
            return
        existing = image_map.get(key)
        if existing is not None and existing[0] != identity:
            image_map[key] = None
            return
        if key in image_map and image_map[key] is None:
            return
        image_map[key] = (identity, replacement)

    for image in sorted(raw_dir.rglob('*')):
        if not image.is_file() or image.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        target = _copy_unique(image, figures)
        replacement = f'figures/{target.name}'
        identity = str(image.resolve())
        variants = {image.name, image.as_posix().replace('\\', '/')}
        try:
            variants.add(image.relative_to(source_tex.parent).as_posix())
        except ValueError:
            pass
        try:
            variants.add(image.relative_to(raw_dir).as_posix())
        except ValueError:
            pass
        for variant in variants:
            register(variant.replace('\\', '/'), identity, replacement)
        try:
            figure_entries.append({
                'source': image.relative_to(raw_dir).as_posix(),
                'output': replacement,
                'source_sha256': _sha256(image),
                'output_sha256': _sha256(target),
            })
        except OSError:
            pass

    missing: list[str] = []

    def _resolve(raw: str) -> str | None:

        raw = raw.strip().replace('\\', '/')
        entry = image_map.get(raw)
        if entry is not None:
            return entry[1]
        if entry is None and raw in image_map:
            return None
        base = Path(raw).name
        base_entry = image_map.get(base)
        if base_entry is not None:
            return base_entry[1]
        if base in image_map:
            return None
        if not Path(raw).suffix:
            for ext in IMAGE_PRIORITY:
                for key in (raw + ext, base + ext):
                    candidate = image_map.get(key)
                    if candidate is not None:
                        return candidate[1]
                    if key in image_map:
                        return None
        return None

    def _missing_placeholder(raw: str) -> str:
        missing.append(raw)
        safe = re.sub(r'[^A-Za-z0-9._/-]+', '-', str(raw)).replace('_', r'\_') or 'figure'
        return f'\\fbox{{\\ttfamily [图缺失: {safe}]}}'

    def repl(match: re.Match[str]) -> str:
        opts = match.group(1) or ''
        raw = match.group(2).strip()
        replacement = _resolve(raw)
        if replacement is None:
            return _missing_placeholder(raw)
        return f'\\includegraphics{opts}{{{replacement}}}'


    text = _neutralize_missing_figures(text, _resolve, _missing_placeholder)
    text = re.sub(r'\\includegraphics(\s*\[[^\]]*\])?\s*\{([^}]+)\}', repl, text)
    main_tex = output_dir / 'parsed_en.tex'
    main_tex.write_text(_ensure_arxiv_document(text, output_dir), encoding='utf-8')
    missing_file = output_dir / 'figures_missing.txt'
    if missing:
        missing_file.write_text(
            '\n'.join(f'# {p}' for p in sorted(set(missing))) + '\n',
            encoding='utf-8',
        )
    else:
        missing_file.unlink(missing_ok=True)
    if figure_entries:
        (output_dir / 'figures_manifest.json').write_text(
            json.dumps(figure_entries, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
    return main_tex


_TEX_AUX_SUFFIXES = {'.aux', '.log', '.out', '.toc', '.fls', '.fdb_latexmk', '.synctex.gz', '.xdv'}
_TEX_ENV_ALLOW = {
    'PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC',
    'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'TEMP', 'TMP',
    'LOCALAPPDATA', 'APPDATA', 'LANG', 'LC_ALL',
}


class TexUntrustedError(RuntimeError):
    pass


def _is_tex_aux_name(name: str) -> bool:
    lowered = name.casefold()
    return any(lowered.endswith(suffix) for suffix in _TEX_AUX_SUFFIXES)


def _ensure_arxiv_document(text: str, output_dir: Path | None = None) -> str:

    normalized = text.strip()
    if '\\documentclass' in normalized:
        return normalized + '\n'
    preamble_input = None
    if output_dir is not None:
        project_root = _find_project_root(output_dir)
        preamble_file = (project_root / 'preamble.tex') if project_root is not None else None
        if preamble_file is not None and preamble_file.is_file():
            rel = os.path.relpath(preamble_file, output_dir).replace(os.sep, '/')
            preamble_input = '\\input{' + rel + '}\n'
    header = preamble_input or (
        '\\usepackage[margin=1in]{geometry}\n'
        '\\usepackage{amsmath,amssymb}\n'
        '\\usepackage{graphicx}\n'
        '\\usepackage{hyperref}\n'
    )
    return (
        '\\documentclass[11pt]{article}\n'
        + header
        + '\\graphicspath{{figures/}}\n'
        '\\begin{document}\n'
        + normalized
        + '\n\\end{document}\n'
    )


def _tex_bin_dirs() -> list[Path]:
    dirs: list[Path] = []
    configured = os.environ.get('TEX_BIN_DIR', '').strip()
    if configured:
        dirs.append(Path(configured).expanduser())
    for drive in ('D:', 'C:', 'E:'):
        base = Path(drive + '/texlive')
        try:
            if base.is_dir():
                for year_dir in sorted(base.iterdir(), reverse=True):
                    candidate = year_dir / 'bin' / 'windows'
                    if candidate.is_dir():
                        dirs.append(candidate)
        except OSError:
            pass
    local = os.environ.get('LOCALAPPDATA') or ''
    if local:
        for rel in ('Programs/MiKTeX/miktex/bin/x64', 'Programs/MiKTeX/miktex/bin'):
            candidate = Path(local) / rel
            if candidate.is_dir():
                dirs.append(candidate)
    return dirs


def _tex_env(workdir: Path | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in _TEX_ENV_ALLOW or upper.startswith('TEX'):
            env[key] = value
    dirs = [str(d) for d in _tex_bin_dirs()]
    base_path = env.get('PATH', os.environ.get('PATH', ''))
    if dirs:
        env['PATH'] = os.pathsep.join(dirs + ([base_path] if base_path else []))
    if workdir is None:
        return env
    workdir = Path(workdir)
    for name in ('TEXMFOUTPUT', 'TEXMFVAR', 'TEXMFCONFIG', 'TEXMFHOME'):
        env.pop(name, None)
    env['TEXMFOUTPUT'] = str(workdir)
    for var, sub in (
        ('TEXMFVAR', '.texmf-var'),
        ('TEXMFCONFIG', '.texmf-config'),
        ('TEXMFHOME', '.texmf-home'),
    ):
        directory = workdir / sub
        directory.mkdir(parents=True, exist_ok=True)
        env[var] = str(directory)
    env['HOME'] = str(workdir)
    env['USERPROFILE'] = str(workdir)
    env['openin_any'] = 'r'
    env['openout_any'] = 'p'
    return env


def _which_tex(tool: str) -> str | None:
    found = shutil.which(tool)
    if found:
        return found
    dirs = [str(d) for d in _tex_bin_dirs()]
    if not dirs:
        return None
    return shutil.which(tool, path=os.pathsep.join(dirs + [os.environ.get('PATH', '')]))


def tex_compile_trusted(path: str | Path) -> bool:
    value = os.environ.get(TEX_TRUST_ENV, '').strip().casefold()
    if value in _TRUST_VALUES:
        return True
    start = Path(path).expanduser().resolve()
    if start.is_file():
        start = start.parent
    for parent in (start, *start.parents):
        if (parent / '.workknacks' / TEX_TRUST_MARKER).is_file():
            return True
    return False


def _compile_error_tail(result, cwd: Path, entry_rel: str) -> str:
    log = (Path(cwd) / entry_rel).with_suffix('.log')
    if log.is_file():
        lines = [line for line in log.read_text(encoding='utf-8', errors='replace').splitlines() if line.strip()]
        return '\n'.join(lines[-15:])
    text = (result.stderr or result.stdout or '').strip()
    return '\n'.join(text.splitlines()[-15:])


def _tex_attempts(entry_name: str) -> list[tuple[list[str], int]]:
    attempts: list[tuple[list[str], int]] = []
    latexmk = _which_tex('latexmk')
    if latexmk:
        attempts.append((
            [latexmk, '-norc', '-xelatex', '-no-shell-escape', '-interaction=nonstopmode', '-halt-on-error', entry_name],
            1,
        ))
    tectonic = _which_tex('tectonic')
    if tectonic:
        attempts.append(([tectonic, '--untrusted', '--keep-logs', '--keep-intermediates', entry_name], 1))
    for engine in ('xelatex', 'lualatex', 'pdflatex'):
        exe = _which_tex(engine)
        if exe:
            attempts.append((
                [exe, '-no-shell-escape', '-interaction=nonstopmode', '-halt-on-error', entry_name],
                2,
            ))
    return attempts


def _copy_tex_tree(source: Path, destination: Path, *, skip: set[Path]) -> None:
    files = 0
    total = 0
    destination.mkdir(parents=True, exist_ok=True)
    for item in sorted(source.rglob('*')):
        rel = item.relative_to(source)
        if any(part.startswith(('.tex-build-', '.translate-', '.workknacks')) for part in rel.parts):
            continue
        if item.is_symlink():
            continue
        if item.is_dir():
            (destination / rel).mkdir(parents=True, exist_ok=True)
            continue
        if not item.is_file():
            continue
        if item.resolve() in skip:
            continue
        if _is_tex_aux_name(item.name):
            continue
        size = item.stat().st_size
        files += 1
        total += size
        if files > MAX_BUILD_FILES or total > MAX_BUILD_BYTES:
            raise RuntimeError('待编译 TeX 项目过大，已停止复制以避免资源耗尽。')
        shutil.copy2(item, destination / rel)


def _valid_pdf(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size < 8:
            return False
        with path.open('rb') as handle:
            return handle.read(5) == b'%PDF-'
    except OSError:
        return False


def _find_project_root(workdir: Path) -> Path | None:
    for parent in (workdir, *workdir.parents):
        if ((parent / '.workknacks').is_dir()
                or (parent / 'preamble.py').is_file()
                or (parent / 'preamble' / 'build.py').is_file()):
            return parent
    return None


def compile_latex(
    main_tex: str | Path,
    *,
    cwd: str | Path | None = None,
    output_path: str | Path | None = None,
    timeout: int = 900,
    trusted: bool | None = None,
) -> Path:
    base = Path(cwd).expanduser().resolve() if cwd is not None else None
    tex = Path(main_tex).expanduser()
    if not tex.is_absolute() and base is not None:
        tex = base / tex
    tex = tex.resolve()
    if tex.suffix.lower() != '.tex':
        raise ValueError(f'compile_latex 只接受 .tex 入口：{tex.name}')
    if not tex.is_file():
        raise FileNotFoundError(f'找不到 TeX 入口：{tex}')
    workdir = base or tex.parent
    try:
        entry_rel = tex.relative_to(workdir).as_posix()
    except ValueError:
        raise ValueError('TeX 入口必须位于工作目录（cwd）内') from None

    out = Path(output_path).expanduser().resolve() if output_path is not None else (tex.parent / f'{tex.stem}.pdf')
    if out.suffix.lower() != '.pdf':
        raise ValueError(f'输出必须是 .pdf：{out.name}')
    if out == tex:
        raise ValueError('输出路径不能与 TeX 入口相同')
    if out.is_dir():
        raise ValueError(f'输出路径已存在且是目录：{out}')
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        try:
            if out.samefile(tex):
                raise ValueError('输出路径与 TeX 入口是同一文件')
        except OSError:
            pass

    is_trusted = tex_compile_trusted(tex) if trusted is None else bool(trusted)
    if not is_trusted:
        raise TexUntrustedError(
            'TeX 源码未标记为可信，默认不自动编译（外部/OCR 源码可能执行本机命令）。'
            f'确认来源可信后可设置环境变量 {TEX_TRUST_ENV}=1，'
            f'或在项目 .workknacks/ 下创建 {TEX_TRUST_MARKER} 标记文件后重试。'
        )

    attempts = _tex_attempts(entry_rel)
    if not attempts:
        raise RuntimeError(
            '未找到可用的 TeX 编译器（latexmk/tectonic/xelatex/lualatex/pdflatex）。'
            '请安装 TeX Live 或 MiKTeX，或在下拉配置里手动指定编译器路径（TEX_BIN_DIR）。'
        )

    sandbox_root = Path(tempfile.mkdtemp(prefix='.tex-build-', dir=str(out.parent)))
    deadline = time.monotonic() + max(1, int(timeout))
    try:
        project_root = _find_project_root(workdir)
        if project_root is not None and project_root != workdir:
            try:
                rel_work = workdir.relative_to(project_root)
            except ValueError:
                project_root = None
                rel_work = Path('.')
        else:
            rel_work = Path('.')
        if project_root is not None and rel_work != Path('.'):
            build = sandbox_root / rel_work
            _copy_tex_tree(workdir, build, skip={out})
            preamble_src = project_root / 'preamble'
            if preamble_src.is_dir() and not workdir.is_relative_to(preamble_src):
                _copy_tex_tree(preamble_src, sandbox_root / 'preamble', skip=set())
            for name in ('preamble.tex', 'preamble.py'):
                source = project_root / name
                if source.is_file():
                    shutil.copy2(source, sandbox_root / name)
        else:
            build = sandbox_root
            _copy_tex_tree(workdir, build, skip={out})
        env = _tex_env(build)
        pdf_in_build = build / entry_rel
        pdf_in_build = pdf_in_build.with_suffix('.pdf')
        last_error = ''
        any_attempt = False
        for cmd, passes in attempts:
            ok = True
            for _ in range(passes):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    ok = False
                    last_error = last_error or '编译总时限已用尽'
                    break
                result = _run(cmd, timeout=max(1, int(remaining)), cwd=build, env=env)
                any_attempt = True
                if result.returncode != 0:
                    ok = False
                    last_error = _compile_error_tail(result, build, entry_rel)
                    break
            if ok and _valid_pdf(pdf_in_build):
                staged_pdf = out.parent / f'.{out.name}.tmp-{uuid.uuid4().hex}'
                try:
                    shutil.copy2(pdf_in_build, staged_pdf)
                    os.replace(staged_pdf, out)
                finally:
                    staged_pdf.unlink(missing_ok=True)
                return out
            pdf_in_build.unlink(missing_ok=True)
        detail = f'\n\n编译器输出：\n{last_error}' if last_error else ''
        reason = '' if any_attempt else '（未实际运行任何编译器，可能超过总时限）'
        raise RuntimeError(
            f'LaTeX 编译失败，所有引擎均未产出有效 PDF{reason}；旧输出保持不变。'
            f'{detail}\n入口：{entry_rel}'
        )
    finally:
        shutil.rmtree(sandbox_root, ignore_errors=True)


def _publish_directory(staging: Path, target: Path) -> None:
    if target.exists() and not target.is_dir():
        raise RuntimeError(f'解析目标已存在且不是目录：{target}')
    backup: Path | None = None
    if target.is_dir():
        backup = target.with_name(f'.{target.name}.old-{uuid.uuid4().hex}')
        os.replace(target, backup)
    try:
        os.replace(staging, target)
    except OSError:
        if backup is not None:
            try:
                os.replace(backup, target)
            except OSError:
                pass
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


def _page_bounds(spec: str, page_count: int) -> tuple[int, int]:

    text = str(spec or '1-6').strip()
    match = re.fullmatch(r'(\d+)(?:\s*-\s*(\d+))?', text)
    if not match:
        return 0, min(page_count, 6)
    start = max(1, int(match.group(1)))
    end = int(match.group(2) or start)
    if end < start:
        start, end = end, start
    return min(page_count, start - 1), min(page_count, end)


def _crop_pdf_pages(source: Path, pages: str, temp_dir: Path) -> tuple[Path, int, int]:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(str(source))
    start, end = _page_bounds(pages, len(reader.pages))
    if end <= start:
        raise RuntimeError('PDF 没有可用于前页识别的页面。')
    writer = PdfWriter()
    for index in range(start, end):
        writer.add_page(reader.pages[index])
    candidate = temp_dir / f'pages-{start + 1}-{end}.pdf'
    with candidate.open('wb') as fh:
        writer.write(fh)
    return candidate, start + 1, end


def _fit_flash_pdf(source: Path, pages: str, temp_dir: Path) -> tuple[Path, int, int]:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(str(source))
    start, end = _page_bounds(pages, len(reader.pages))
    if end <= start:
        raise RuntimeError('PDF 没有可用于前页识别的页面。')

    for final in range(end, start, -1):
        if final - start > 20:
            continue
        writer = PdfWriter()
        for index in range(start, final):
            writer.add_page(reader.pages[index])
        candidate = temp_dir / f'preview-{start + 1}-{final}.pdf'
        with candidate.open('wb') as fh:
            writer.write(fh)
        if candidate.stat().st_size <= FLASH_MAX_BYTES:
            return candidate, start + 1, final
        candidate.unlink(missing_ok=True)
    raise RuntimeError(
        'PDF 的单页体积仍超过 MinerU flash-extract 10MB 限制。'
        '请配置 MinerU Token 或运行 mineru-open-api auth 后使用标准 extract。'
    )


def _likely_scanned_pdf(source: Path, sample_pages: int = 4) -> bool:
    if source.suffix.lower() != '.pdf':
        return False
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(source))
        pages = reader.pages[: min(sample_pages, len(reader.pages))]
        if not pages:
            return False
        chars = sum(len((page.extract_text() or '').strip()) for page in pages)
        return chars < 80 * len(pages)
    except Exception:
        return False


class MinerUParseProvider(ParseProvider):
    meta = ProviderMeta(
        provider_id='mineru',
        name='MinerU',
        category='parse',
        description='PDF/图片/DOCX/PPTX → LaTeX',
        max_chunk_chars=0,
        max_chunks_per_sec=0,
        requires_auth=True,
        required_keys=[],
        supported_formats=['.pdf', '.png', '.jpg', '.jpeg', '.docx', '.pptx'],
    )


    def _conn_args(self) -> list[str]:
        args: list[str] = []
        base_url = (self.config.get('MINERU_BASE_URL') or '').strip()
        if base_url:
            args += ['--base-url', base_url]
        return args

    def _token(self) -> str:
        return (self.config.get('MINERU_TOKEN') or '').strip()

    def _conn_env(self) -> dict[str, str]:
        env = dict(os.environ)
        token = self._token()
        if token:
            env['MINERU_TOKEN'] = token
        return env

    def _redact(self, text: str) -> str:
        token = self._token()
        text = str(text or '')
        return text.replace(token, '***') if token else text

    def _model_value(self) -> str:
        return (self.config.get('MINERU_MODEL') or 'auto').strip() or 'auto'

    def _cli_available(self) -> tuple[bool, str]:
        try:
            result = _run(['mineru-open-api', 'version'], timeout=30, env=self._conn_env())
        except FileNotFoundError:
            return False, 'mineru-open-api 未安装'
        except Exception as exc:
            return False, f'MinerU CLI 检测失败：{self._redact(str(exc))}'
        return (True, 'mineru-open-api 可用') if result.returncode == 0 else (False, 'mineru-open-api 不可用')

    def _precision_authenticated(self) -> tuple[bool, str]:
        ok, message = self._cli_available()
        if not ok:
            return ok, message


        try:
            verify = _run(
                ['mineru-open-api', 'auth', '--verify', *self._conn_args()],
                timeout=45, env=self._conn_env(),
            )
        except Exception as exc:
            return False, self._redact(f'MinerU 登录状态无法验证（CLI/网络异常）：{exc}')
        if verify.returncode == 0:
            return True, 'MinerU 标准 extract 登录已验证'
        detail = self._redact((verify.stderr or verify.stdout or '').strip())[-300:]
        if self._token():
            return False, (
                'MinerU Token 已配置，但 auth --verify 未通过：状态未知/认证失败，'
                '不能视为已认证。请检查 Token 有效性或网络。'
                + (f' 详情：{detail}' if detail else '')
            )
        return False, 'MinerU 标准 extract 需要登录：请运行 mineru-open-api auth 或配置 MINERU_TOKEN'

    def validate_auth(self) -> tuple[bool, str]:
        return self._precision_authenticated()

    def preview_file(
        self,
        input_path: str,
        output_path: str,
        *,
        pages: str = '1-6',
        ocr: bool = False,
        language: str = '',
    ) -> PreviewResult:

        source = Path(input_path).expanduser().resolve()
        target = Path(output_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        lang = str(language or '').strip()
        precision, _ = self._precision_authenticated()
        warnings: list[str] = []

        with tempfile.TemporaryDirectory(prefix='workknacks-mineru-preview-') as temp_name:
            temp_root = Path(temp_name)
            raw = temp_root / 'out'
            raw.mkdir(parents=True, exist_ok=True)
            upload = source
            actual_pages = 'n/a'
            if source.suffix.lower() == '.pdf':
                if precision:
                    upload, first, last = _crop_pdf_pages(source, pages, temp_root)
                else:
                    upload, first, last = _fit_flash_pdf(source, pages, temp_root)
                actual_pages = f'{first}-{last}'
            elif source.stat().st_size > FLASH_MAX_BYTES and not precision:
                raise RuntimeError(
                    '文件超过 MinerU flash-extract 10MB 限制。请配置 MinerU Token 或运行 mineru-open-api auth。'
                )

            if precision:
                cmd = [
                    'mineru-open-api', 'extract', str(upload), '-o', str(raw),
                    '-f', 'md', '--model', self._model_value(), '--timeout', '900',
                    *self._conn_args(),
                ]
                if ocr or _likely_scanned_pdf(source):
                    cmd.append('--ocr')
            else:
                cmd = [
                    'mineru-open-api', 'flash-extract', str(upload), '-o', str(raw),
                    '--timeout', '900', *self._conn_args(),
                ]
                if ocr:
                    cmd.append('--ocr')
            if lang:
                cmd.extend(['--language', lang])
            result = _run(cmd, timeout=1000, env=self._conn_env())
            if result.returncode != 0:
                raise _output_error(result, 'MinerU 前页识别失败', token=self._token())

            candidates = sorted(
                (item for item in raw.rglob('*.md') if item.is_file()),
                key=lambda item: item.stat().st_mtime_ns,
                reverse=True,
            )
            if candidates:
                content = candidates[0].read_text(encoding='utf-8', errors='replace')
                if not content.strip():
                    raise RuntimeError('MinerU 前页识别结果为空（Markdown 无正文），不作为文献正文使用。')
                shutil.copy2(candidates[0], target)
                return PreviewResult(
                    text_path=str(target),
                    actual_pages=actual_pages,
                    provider='mineru',
                    warnings=warnings,
                    input_sha256=_sha256(upload) if upload.is_file() else '',
                )
        raise RuntimeError('MinerU 前页识别完成但未找到 Markdown 输出（stdout 仅为日志，未当作正文）。')

    def process_file(self, input_path: str, output_dir: str) -> str:
        source = Path(input_path).expanduser().resolve()
        target = Path(output_dir).expanduser().resolve()
        ok, message = self._precision_authenticated()
        if not ok:
            raise RuntimeError(message)

        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f'.{target.name}.mineru-', dir=str(target.parent)))
        raw = Path(tempfile.mkdtemp(prefix='.mineru-raw-', dir=str(target.parent)))
        try:
            cmd = [
                'mineru-open-api', 'extract', str(source), '-o', str(raw),
                '-f', 'latex', '--model', self._model_value(), '--timeout', '1800',
                *self._conn_args(),
            ]
            if _likely_scanned_pdf(source):
                cmd.append('--ocr')
            result = _run(cmd, timeout=1900, env=self._conn_env())
            if result.returncode != 0:
                raise _output_error(result, 'MinerU 标准解析失败', token=self._token())
            _normalize_latex(raw, staging)
            if not (staging / 'parsed_en.tex').is_file():
                raise RuntimeError('MinerU 解析完成但未生成 parsed_en.tex')
            old_pdf = target / 'parsed_en.pdf'
            if not old_pdf.is_file():
                legacy_pdf = target / 'main.pdf'
                if legacy_pdf.is_file():
                    old_pdf = legacy_pdf
            if old_pdf.is_file() and not (staging / 'parsed_en.pdf').exists():
                shutil.copy2(old_pdf, staging / 'parsed_en.pdf')
            _publish_directory(staging, target)
        finally:
            shutil.rmtree(raw, ignore_errors=True)
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        return str(target / 'parsed_en.tex')


ProviderRegistry.register(MinerUParseProvider)
