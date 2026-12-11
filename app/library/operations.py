from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.core.netpolicy import require_network
from app.core.pipeline import translate_file
from app.providers import registry
from app.providers.mineru import TexUntrustedError, compile_latex
from app.policies import load_policy

from .artifacts import (
    TRANSLATION_MANIFEST_NAME,
    ArtifactLayout,
    _safe_lang,
    lang_tag,
    parse_entrypoint,
    parse_state,
    write_parse_manifest,
)
from .arxiv_source import arxiv_id_for_title, fetch_arxiv_source
from .fetch import extract_arxiv_id, extract_pdf_text


class ParseRequiredError(RuntimeError):
    pass


class TranslationFormatError(ValueError):
    pass


SUPPORTED_TRANSLATE_SUFFIXES = {'.pdf', '.md', '.markdown', '.txt', '.tex'}


def _active_parse_dir(layout: ArtifactLayout) -> Path | None:
    if layout.parsed_root.is_dir() and parse_entrypoint(layout.parsed_root).is_file():
        return layout.parsed_root
    return None


def parsed_latex_path(source: str | Path) -> Path:
    layout = ArtifactLayout.for_source(source)
    directory = _active_parse_dir(layout)
    if directory is not None:
        return parse_entrypoint(directory)
    return layout.parsed_tex


def has_parsed_latex(source: str | Path) -> bool:
    return parse_state(source) == 'ready' and parsed_latex_path(source).is_file()


def parse_document(
    source: str | Path,
    provider_id: str | None = None,
    *,
    project_root: str | Path | None = None,
    polish: bool = True,
    status_cb=None,
    arxiv_id: str | None = None,
    prefer_arxiv: bool = True,
    arxiv_only: bool = False,
    title: str = '',
    authors: list[str] | None = None,
    year: int | None = None,
) -> Path:

    def status(text: str):
        if status_cb:
            try:
                status_cb(text)
            except Exception:
                pass

    path = Path(source).expanduser().resolve()
    require_network('文档解析（arXiv 源码 / MinerU）')
    layout = ArtifactLayout.for_source(path)
    output_dir = layout.ensure_parse_dir()

    arxiv = ''
    if arxiv_only or prefer_arxiv:
        arxiv = _resolve_arxiv_id(arxiv_id, path, title, authors=authors, year=year)
    if arxiv_only:
        if not arxiv:
            raise RuntimeError('未能识别该文献的 arXiv 编号，无法用 arXiv 源码解析。可先用 MinerU。')
        tex_path = _parse_from_arxiv(path, output_dir, arxiv, status)
        if tex_path is None:
            raise RuntimeError('arXiv 上没有可下载的 TeX 源码，无法用 arXiv 解析。可改用 MinerU。')
    else:
        tex_path = None
        if prefer_arxiv and arxiv:
            tex_path = _parse_from_arxiv(path, output_dir, arxiv, status)
        if tex_path is None:
            provider_id = provider_id or registry.default_for('parse') or 'mineru'
            provider = registry.get(provider_id)
            if not provider:
                raise RuntimeError(f'找不到解析供应商：{provider_id}')
            ok, message = provider.validate_auth()
            if not ok:
                raise RuntimeError(message)
            status('MinerU 正在解析 PDF…')
            result = provider.process_file(str(path), str(output_dir))
            tex_path = _finalize_provider_output(output_dir, result, provider_id, path, status)

    root: Path | None = None
    if polish:
        root = _polish_root(path, project_root, status)
    if polish and root is not None:
        status('AI 正在校对整理 LaTeX…')
        try:
            _polish_parsed_latex(root, path, tex_path)
        except Exception as exc:
            status(f'解析初稿已生成，但 AI 润色未完成（保留初稿）：{exc}')

    status('正在编译 PDF…')
    try:
        compile_latex(tex_path)
    except TexUntrustedError as exc:
        status(f'已跳过自动编译（TeX 来源未获信任授权）：{exc}')
    except Exception as exc:
        status(f'解析部分完成：TeX 已生成，但 PDF 编译失败：{exc}')
    return tex_path


def _polish_root(path: Path, project_root, status) -> Path | None:
    if project_root:
        return Path(project_root).expanduser().resolve()
    try:
        return _discover_project_root(path)
    except RuntimeError as exc:
        status(f'已跳过 AI 润色（{exc}）；解析结果本身仍然可用。')
        return None


def _finalize_provider_output(
    output_dir: Path,
    result: str,
    provider_id: str,
    source: Path,
    status,
) -> Path:
    layout = ArtifactLayout.for_source(source)
    main_tex = layout.parsed_tex
    entrypoint = main_tex
    if not main_tex.is_file():
        candidates = sorted(
            (item for item in output_dir.rglob('*.tex') if item.is_file()),
            key=lambda item: item.stat().st_mtime_ns,
            reverse=True,
        )
        if not candidates:
            raise RuntimeError('MinerU 解析完成但未找到 LaTeX 结果')
        picked = candidates[0]
        relative = picked.relative_to(output_dir)
        if relative.parent == Path('.'):
            if picked != main_tex:
                shutil.copy2(picked, main_tex)
            entrypoint = main_tex
        else:
            entrypoint = picked
    if entrypoint == main_tex:
        manifest_entry = main_tex.relative_to(output_dir).as_posix()
    else:
        manifest_entry = entrypoint.relative_to(output_dir).as_posix()
    relative = entrypoint.relative_to(output_dir)
    manifest_entry = manifest_entry if 'manifest_entry' in locals() else relative.as_posix()
    figures_missing = []
    missing_file = output_dir / 'figures_missing.txt'
    if missing_file.is_file():
        try:
            figures_missing = [
                line[1:].strip() for line in
                missing_file.read_text(encoding='utf-8', errors='replace').splitlines()
                if line.startswith('# ')
            ]
        except OSError:
            figures_missing = []
    write_parse_manifest(
        output_dir,
        provider=provider_id,
        entrypoint=manifest_entry,
        compile_cwd=relative.parent.as_posix() if relative.parent != Path('.') else '.',
        source=source,
        figures_missing=figures_missing,
    )
    if status:
        status(f'解析入口：{manifest_entry}（已绑定源 PDF 指纹）')
    return entrypoint


def _resolve_arxiv_id(
    explicit: str | None,
    path: Path,
    title: str = '',
    authors: list[str] | None = None,
    year: int | None = None,
) -> str:
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    if path.suffix.lower() == '.pdf':
        name_id = extract_arxiv_id(path.name)
        if name_id:
            return name_id
        text = extract_pdf_text(path, max_pages=3)
        embedded = extract_arxiv_id(text)
        if embedded:
            return embedded
    if title:
        try:
            found = arxiv_id_for_title(title, authors=authors, year=year)
        except Exception:
            found = ''
        if found:
            return found
    return ''


def _parse_from_arxiv(
    path: Path,
    output_dir: Path,
    arxiv: str,
    status,
) -> Path | None:
    return fetch_arxiv_source(arxiv, output_dir, status=status, source_path=path)


def ensure_pdf_latex(source: str | Path, *, project_root: str | Path | None = None) -> Path:
    path = Path(source).expanduser().resolve()
    if has_parsed_latex(path):
        return parsed_latex_path(path)
    return parse_document(path, project_root=project_root)


def translate_document(
    source: str | Path,
    provider,
    *,
    target_lang: str = 'zh-Hans',
    source_lang: str = 'en',
    resume: bool = True,
    progress_path: str | None = None,
    progress_cb=None,
    status_cb=None,
    usage_cb=None,
    project_root: str | Path | None = None,
    polish: bool = True,
    cancel_flag=None,
) -> Path:

    def status(text: str):
        if status_cb:
            try:
                status_cb(text)
            except Exception:
                pass

    path = Path(source).expanduser().resolve()
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_TRANSLATE_SUFFIXES:
        raise TranslationFormatError(
            f'不支持的翻译格式：{suffix or "（无扩展名）"}。'
            '目前只支持 PDF 与纯文本/LaTeX/Markdown；JSON/CSV/SRT/VTT 等结构化格式尚未实现保结构翻译。'
        )
    layout = ArtifactLayout.for_source(path)
    common = dict(
        target_lang=target_lang,
        source_lang=source_lang,
        resume=resume,
        progress_path=progress_path,
        progress_cb=progress_cb,
        usage_cb=usage_cb,
        cancel_flag=cancel_flag,
    )

    if suffix == '.pdf':
        state = parse_state(path)
        if state != 'ready':
            raise ParseRequiredError(
                'PDF 尚未解析或解析稿已过期（源 PDF 已变更）。请先完成或重新完成解析，再开始翻译。'
            )
        entry = parsed_latex_path(path)
        if entry.suffix.lower() != '.tex':
            raise ParseRequiredError(f'解析入口不是 TeX 文件：{entry.name}')
        status('正在翻译解析稿（输出到 parsed/parsed_zh.tex，保留英文原文与依赖）…')
        result = _translate_tex_tree(path, entry, layout, provider, status=status, **common)
    elif suffix == '.tex':
        layout.ensure_translations()
        output = path.parent / f'{path.stem}.{_safe_lang(target_lang)}.tex'
        status('正在翻译 TeX 文档…')
        result = Path(translate_file(str(path), provider, output_path=str(output), **common))
    else:
        layout.ensure_translations()
        output = layout.translation_path(target_lang, suffix)
        status('正在翻译文档…')
        result = Path(translate_file(str(path), provider, output_path=str(output), **common))

    root = Path(project_root).expanduser().resolve() if project_root else None
    if polish and root is not None and result.suffix.lower() == '.tex':
        status('AI 正在润色译文…')
        try:
            _polish_translation(root, path, result)
        except Exception as exc:
            status(f'译文已生成，但 AI 润色未完成（保留译文）：{exc}')
    return result


def _tex_include_relpaths(entry: Path, root: Path, *, limit: int = 50) -> list[str]:
    pattern = re.compile(r'\\(?:input|include|subfile)\s*\{([^}]+)\}')
    root = root.resolve()
    entry = entry.resolve()
    base_dir = entry.parent
    try:
        entry.relative_to(root).as_posix()
    except ValueError:
        return []
    queue: list[Path] = [entry]
    seen: set[Path] = {entry}
    result: list[str] = []
    while queue and len(result) < limit:
        current = queue.pop(0)
        try:
            text = current.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        for match in pattern.finditer(text):
            name = match.group(1).strip()
            if not name or name.startswith('/'):
                continue
            raw_name = name if Path(name).suffix.lower() == '.tex' else name + '.tex'
            candidate = None
            for base in (base_dir, current.parent):
                probe = (base / raw_name).resolve()
                if probe.is_file():
                    candidate = probe
                    break
            if candidate is None:
                continue
            try:
                candidate.relative_to(root)
            except ValueError:
                continue
            if candidate in seen or candidate == entry:
                continue
            seen.add(candidate)
            try:
                body = candidate.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            if '\\documentclass' in body:
                continue
            result.append(candidate.relative_to(root).as_posix())
            queue.append(candidate)
    return result


def _resolve_tex_include(
    name: str,
    current_rel: Path,
    entry_rel: Path,
    parse_dir: Path,
) -> Path | None:
    raw_name = name if Path(name).suffix.lower() == '.tex' else name + '.tex'
    root = parse_dir.resolve()
    bases: list[Path] = []
    for base in (entry_rel.parent, current_rel.parent):
        if base not in bases:
            bases.append(base)
    for base in bases:
        probe = (root / base / raw_name).resolve()
        try:
            probe.relative_to(root)
        except ValueError:
            continue
        if probe.is_file():
            return probe.relative_to(root)
    return None


def _rewrite_tex_includes(
    text: str,
    *,
    current_rel: Path,
    entry_rel: Path,
    include_map: dict[str, str],
    parse_dir: Path,
) -> str:
    pattern = re.compile(r'(\\(?:input|include|subfile)\s*\{)([^}]+)(\})')

    def replace(match: re.Match[str]) -> str:
        name = match.group(2).strip()
        if not name or name.startswith('/'):
            return match.group(0)
        resolved = _resolve_tex_include(name, current_rel, entry_rel, parse_dir)
        if resolved is None:
            return match.group(0)
        target_rel = include_map.get(resolved.as_posix())
        if target_rel is None or target_rel == resolved.as_posix():
            return match.group(0)
        source_dir = current_rel.parent
        relative = Path(os.path.relpath(target_rel, source_dir.as_posix() if str(source_dir) != '.' else '.'))
        new_name = relative.as_posix()
        if Path(name).suffix.lower() != '.tex' and new_name.lower().endswith('.tex'):
            new_name = new_name[:-4]
        return f'{match.group(1)}{new_name}{match.group(3)}'

    return pattern.sub(replace, text)


def _translate_tex_tree(
    source_pdf: Path,
    entry: Path,
    layout: ArtifactLayout,
    provider,
    *,
    status,
    target_lang,
    source_lang,
    resume,
    progress_path,
    progress_cb,
    usage_cb,
    cancel_flag,
) -> Path:
    parse_dir = layout.parse_dir
    if not entry.is_file() or not parse_dir.is_dir():
        raise ValueError('找不到解析目录，无法翻译解析稿')
    try:
        entry_rel = entry.relative_to(parse_dir)
    except ValueError as exc:
        raise ValueError('解析入口不在解析目录内，无法翻译') from exc
    tag = lang_tag(target_lang)
    if str(target_lang).strip().casefold().startswith('en') and tag == 'en' and entry.name == 'parsed_en.tex':
        return entry
    if entry_rel.parent == Path('.'):
        translated_entry_rel = Path(f'parsed_{tag}.tex')
    else:
        translated_entry_rel = entry_rel.with_name(f'parsed_{tag}.tex')
    includes = [] if cancel_flag and cancel_flag() else _tex_include_relpaths(entry, parse_dir)
    include_map: dict[str, str] = {entry_rel.as_posix(): translated_entry_rel.as_posix()}
    for rel in includes:
        rel_path = Path(rel)
        output_rel = rel_path.with_name(f'{rel_path.stem}_{tag}{rel_path.suffix}')
        include_map[rel] = output_rel.as_posix()
    staging = Path(tempfile.mkdtemp(prefix=f'.translate-{tag}-', dir=str(parse_dir)))
    staged_outputs: dict[str, Path] = {}
    try:
        for original_rel, translated_rel in include_map.items():
            if cancel_flag and cancel_flag():
                raise InterruptedError('用户取消')
            source_file = parse_dir / original_rel
            staged_file = staging / Path(translated_rel).name
            staged_file.parent.mkdir(parents=True, exist_ok=True)
            status(f'正在翻译：{original_rel}')
            try:
                translate_file(
                    str(source_file), provider,
                    target_lang=target_lang,
                    source_lang=source_lang,
                    output_path=str(staged_file),
                    resume=resume,
                    progress_path=progress_path,
                    progress_cb=progress_cb,
                    usage_cb=usage_cb,
                    cancel_flag=cancel_flag,
                )
            except InterruptedError:
                raise
            if staged_file.is_file():
                text = staged_file.read_text(encoding='utf-8', errors='replace')
                rewritten = _rewrite_tex_includes(
                    text,
                    current_rel=Path(original_rel),
                    entry_rel=entry_rel,
                    include_map=include_map,
                    parse_dir=parse_dir,
                )
                if rewritten != text:
                    staged_file.write_text(rewritten, encoding='utf-8')
            staged_outputs[translated_rel] = staged_file
        output_rels = set(include_map.values())
        translated_sources = list(include_map.keys())
        untranslated: list[str] = []
        for item in sorted(parse_dir.rglob('*.tex')):
            if not item.is_file():
                continue
            rel = item.relative_to(parse_dir).as_posix()
            if rel not in translated_sources and rel not in output_rels:
                untranslated.append(rel)
        manifest = {
            'schema': 2,
            'source_pdf': source_pdf.name,
            'entrypoint': entry_rel.as_posix(),
            'translated_entry': translated_entry_rel.as_posix(),
            'target_lang': str(target_lang),
            'translated': translated_sources,
            'outputs': sorted(output_rels),
            'untranslated': untranslated,
            'created_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        }
        for translated_rel, staged_file in staged_outputs.items():
            if not staged_file.is_file():
                raise RuntimeError(f'翻译未生成输出：{translated_rel}')
            target = parse_dir / translated_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged_file, target)
        (parse_dir / TRANSLATION_MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
        )
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    tree_entry = parse_dir / translated_entry_rel
    try:
        compile_latex(tree_entry)
    except TexUntrustedError as exc:
        status(f'译文已生成；已跳过 PDF 编译（未获信任授权）：{exc}')
    except Exception as exc:
        status(f'译文已生成，但编译失败（保留译文）：{exc}')
    return tree_entry


_SCIENCE_PATTERNS = (
    re.compile(r'\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|eqnarray\*?|aligned|split|cases|displaymath)\}.*?\\end\{\1\}', re.S),
    re.compile(r'\$\$.*?\$\$', re.S),
    re.compile(r'\\\[.*?\\\]', re.S),
    re.compile(r'\\\(.*?\\\)', re.S),
    re.compile(r'\$[^$\n]+?\$'),
    re.compile(r'\\(?:cite\w*|ref|eqref|label|autoref|cref|Cref)\s*\{[^}]*\}'),
    re.compile(r'\b\d+(?:\.\d+)?\s*(?:%|‰|°|[A-Za-z]{1,6})?\b'),
)


def _scientific_span_bag(text: str) -> list[str]:
    spans: list[str] = []
    for pattern in _SCIENCE_PATTERNS:
        for match in pattern.finditer(str(text or '')):
            spans.append(match.group(0))
    return sorted(spans)


def _is_safe_polish_change(change, relative_path: str) -> bool:
    rel = str(getattr(change, 'relative_path', '') or '').replace('\\', '/')
    if rel != relative_path:
        return False
    if str(getattr(change, 'kind', '') or '') != 'modify':
        return False
    before = getattr(change, 'before', None) or b''
    after = getattr(change, 'after', None) or b''
    try:
        before_text = before.decode('utf-8')
        after_text = after.decode('utf-8')
    except UnicodeDecodeError:
        return False
    return _scientific_span_bag(before_text) == _scientific_span_bag(after_text)


def _restore_bytes(target: Path, data: bytes) -> None:
    temp = target.with_name(f'.{target.name}.restore-{uuid.uuid4().hex}')
    try:
        temp.write_bytes(data)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _polish_translation(root: Path, original: Path, translated: Path) -> str:
    from app.agent import ProjectAgent

    try:
        rel_original = original.relative_to(root).as_posix()
        rel_translated = translated.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError('翻译润色文件必须位于当前项目内') from exc

    message = (
        load_policy('translation') + '\n\n'
        f'@file "{rel_original}"\n'
        f'@file "{rel_translated}"\n'
        '请按以上规范执行一次翻译后润色，逐段对照原文与译文，只编辑译文文件。'
    )
    agent = ProjectAgent(root)
    run = agent.run_automatic(message, task_kind='翻译润色', extra_skills=('polish',))
    changes = list(run.pending_changes)
    allowed = [change for change in changes if _is_safe_polish_change(change, rel_translated)]
    rejected = [change for change in changes if change not in allowed]
    if rejected:
        names = '、'.join(str(getattr(c, 'relative_path', '?')) for c in rejected[:5])
        raise RuntimeError(
            f'AI 润色候选包含删除/新增或其他文件改动（{names}），或改动了公式/引用/数值等受保护内容，已拒绝写回。'
        )
    if allowed:
        target = root / rel_translated
        original_bytes = target.read_bytes()
        agent.apply_changes(allowed)
        if target.suffix.lower() == '.tex':
            try:
                compile_latex(target)
            except Exception as exc:
                _restore_bytes(target, original_bytes)
                raise RuntimeError(f'润色候选编译失败，已还原原译文：{exc}') from exc
    return run.output


def _discover_project_root(path: Path) -> Path:
    for parent in [path.parent, *path.parents]:
        if (parent / '.workknacks').exists():
            return parent.resolve()
    raise RuntimeError('无法定位项目根目录；解析润色需要从 WorkKnacks 项目内启动。')


def _polish_parsed_latex(root: Path, source: Path, tex_path: Path) -> str:

    from app.agent import ProjectAgent

    try:
        rel_tex = tex_path.relative_to(root).as_posix()
        rel_source = source.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError('解析文件必须位于当前项目内') from exc

    message = (
        load_policy('parsing') + '\n\n'
        f'@file "{rel_tex}"\n'
        f'这是 MinerU 从 {rel_source} 自动生成的 LaTeX。请按以上规范执行一次解析后润色，直接编辑该文件。'
    )
    agent = ProjectAgent(root)
    result = agent.run_automatic(message, task_kind='解析润色', extra_skills=('polish',))
    changes = list(result.pending_changes)
    allowed = [change for change in changes if _is_safe_polish_change(change, rel_tex)]
    rejected = [change for change in changes if change not in allowed]
    if rejected:
        names = '、'.join(str(getattr(c, 'relative_path', '?')) for c in rejected[:5])
        raise RuntimeError(
            f'AI 解析润色候选包含删除/新增或其他文件改动（{names}），或改动了公式/引用/数值等受保护内容，已拒绝写回。'
        )
    if allowed:
        target = root / rel_tex
        original_bytes = target.read_bytes()
        agent.apply_changes(allowed)
        try:
            compile_latex(target)
        except Exception as exc:
            _restore_bytes(target, original_bytes)
            raise RuntimeError(f'解析润色候选编译失败，已还原原文件：{exc}') from exc
    return result.output
