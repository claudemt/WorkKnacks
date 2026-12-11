from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path

from app.agent import ProjectAgent
from app.agent.skills import get_skill
from app.core.atomic_io import atomic_write_text
from app.core.netpolicy import require_network

from .artifacts import ArtifactLayout, artifact_relpath
from .index import LibraryIndex
from .operations import ensure_pdf_latex
from .tags import merge_tags, parse_keywords_from_note, suggest_rule_tags


LENGTH_HINTS = {
    'brief': '使用 brief 档：只保留一句物理结论、核心方法/方程链、3 个关键结果和一个限制。',
    'standard': '使用 standard 档：保持精炼，但完整讲清问题、物理图像、关键推导/方法链、结果、适用区间和复现路径。',
    'detailed': '使用 detailed 档：增加关键符号、近似清单、方程 sanity check、图表证据与复现参数。',
    'deep-reading': '使用 deep-reading 档：在 detailed 基础上追加 claim-evidence ledger 与优先级明确的复现/核验任务。',
}


def _sha256_file(path: Path) -> str:
    try:
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b''):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ''


def generate_note(
    root: str | Path,
    pdf_path: str | Path,
    *,
    length: str = 'standard',
    focus: str = '',
) -> Path:
    root_path = Path(root).expanduser().resolve()
    pdf = Path(pdf_path).expanduser().resolve()
    try:
        pdf.relative_to(root_path)
    except ValueError as exc:
        raise ValueError('PDF 必须位于项目根目录内') from exc
    require_network('AI 总结（Claude CLI）')

    from .history import HistoryStore
    _layout = ArtifactLayout.for_source(pdf)
    HistoryStore(root_path).before_mutation(
        [_layout.parse_dir, _layout.notes_root, pdf.parent / 'citation.bib'],
        None,
    )
    parsed: Path | None
    try:
        parsed = ensure_pdf_latex(pdf, project_root=root_path)
    except Exception:
        parsed = None
    if parsed is not None and not parsed.is_file():
        parsed = None
    if not get_skill('summarize', root_path, allow_project=False):
        raise RuntimeError('summarize 全局 Skill 不可用')

    index = LibraryIndex(root_path)
    entry = index.entry_for_path(pdf)
    metadata = ''
    if entry:
        metadata = (
            f'条目元信息：title={entry.title!r}; year={entry.year!r}; '
            f'DOI={entry.doi!r}; arXiv={entry.arxiv_id!r}; publication={entry.publication_title!r}.'
        )

    rel_pdf = pdf.relative_to(root_path).as_posix()
    provided: list[str] = [rel_pdf]
    if parsed is not None:
        parsed_rel = parsed.relative_to(root_path).as_posix()
        provided.append(parsed_rel)
        coverage = 'provided-parsed-latex-unverified'
        body = [
            f'@file "{parsed_rel}"',
            f'总结 {rel_pdf}；请阅读提供的解析稿（parsed_en.tex）及同目录下的依赖文件。',
            '引用原文结论时写明所在章节/公式编号并标注 [原文]；自身推导标注 [推断]；无法定位时明确说明，不要声称已读全文。',
            '物理论文优先给出关键推导、近似、物理图像和可复现检查；结论必须能在提供的解析稿中找到依据。',
        ]
    else:
        parsed_rel = ''
        coverage = 'metadata-only'
        body = [
            f'总结 {rel_pdf}；注意：本轮未能取得解析稿，只有元信息，'
            '不要把未读内容当作已读，明确标注信息缺口。',
            '本节内容均为 [推断] 或元信息，不能给出需要定位到正文的断言。',
        ]
    message = '\n'.join(filter(None, [
        *body,
        metadata,
        LENGTH_HINTS.get(length, LENGTH_HINTS['standard']),
        f'重点：{focus}' if focus else '',
    ]))
    agent = ProjectAgent(root_path)
    run = agent.run_automatic(message, task_kind='论文总结', extra_skills=('summarize',))
    output = str(run.output or '').strip()
    if not output:
        raise RuntimeError('AI 未返回总结内容，未写入笔记')

    layout = ArtifactLayout.for_source(pdf)
    layout.ensure_notes()
    note_path = layout.note_path('summary')
    atomic_write_text(note_path, output + '\n')

    if entry:
        keywords = parse_keywords_from_note(output)
        merge_tags(entry, [*suggest_rule_tags(entry), *keywords])
        note_rel = artifact_relpath(pdf.parent, note_path)
        attachment = next(
            (item for item in entry.attachments if item.path and Path(item.path).name == pdf.name),
            None,
        )
        if attachment:
            attachment.artifacts['note'] = note_rel
            if parsed is not None:
                attachment.artifacts['parseDir'] = artifact_relpath(pdf.parent, parsed.parent)
        if not attachment or attachment.role == 'primary':
            entry.files['note'] = note_rel
            if parsed is not None:
                entry.files['parseDir'] = artifact_relpath(pdf.parent, parsed.parent)
            entry.ai_note = {
                'status': 'done',
                'path': note_rel,
                'length': length,
                'summary': _summary_line(output),
                'generatedAt': datetime.now().isoformat(timespec='seconds'),
                'coverage': coverage,
                'providedFiles': provided,
                'parsePath': parsed_rel,
                'parseSha256': _sha256_file(parsed) if parsed is not None else '',
                'grounding': {
                    'coverage': coverage,
                    'providedFiles': provided,
                    'parseRevision': _sha256_file(parsed) if parsed is not None else '',
                    'readRangeVerified': False,
                    'note': '只能证明提供了哪些文件，不能证明模型实际读了全文。',
                },
            }
        index.upsert(entry)
    return note_path


def _summary_line(markdown: str) -> str:
    for line in str(markdown or '').splitlines():
        text = line.strip().lstrip('#>').strip()
        if text and len(text) > 20:
            return text[:240]
    return ''
