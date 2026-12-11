from __future__ import annotations

import gzip
import io
import json
import os
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import academic_translation as at
from app.core import pipeline
from app.core.chunker import MAX_CHUNK_CHARS, TextChunker
from app.core.progress import ProgressManager
from app.core.tokenizer import tokenize
from app.library import arxiv_source, operations, recovery
from app.library.artifacts import (
    ArtifactLayout,
    parse_entrypoint,
    parse_state,
    write_parse_manifest,
)
from app.library.operations import (
    ParseRequiredError,
    TranslationFormatError,
    _is_safe_polish_change,
    _tex_include_relpaths,
)
from app.providers import mineru
from app.providers.deepl import DeepLTranslateProvider
from app.providers.mineru import (
    MinerUParseProvider,
    PreviewResult,
    TexUntrustedError,
    _normalize_latex,
)
from app.library.recovery import MetadataRecoveryService


DOC = b'\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n'
NESTED_DOC = b'\\documentclass{article}\n\\begin{document}\nNested\n\\end{document}\n'
PDF_BYTES = b'%PDF-1.4\nfake pdf body\n'


def _tar(entries) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as archive:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeTranslator:

    def __init__(self, fn=None, max_chars: int = 1350, rps: float = 1000.0):
        self.meta = SimpleNamespace(
            provider_id='fake',
            max_chunk_chars=max_chars,
            max_chunks_per_sec=rps,
        )
        self.calls: list[str] = []
        self._fn = fn or (lambda text, target, source: text)

    def _translate(self, text, target_lang='zh-Hans', source_lang='en'):
        self.calls.append(text)
        return self._fn(text, target_lang, source_lang)


def _replacing(mapping):
    def fn(text, target, source):
        for old, new in mapping.items():
            text = text.replace(old, new)
        return text
    return fn


def test_container_payloads_are_not_binary(tmp_path):
    tar_bytes = _tar([('a.tex', DOC)])
    gz_bytes = gzip.compress(tar_bytes)
    assert arxiv_source._looks_like_container(tar_bytes)
    assert arxiv_source._looks_like_container(gz_bytes)
    assert arxiv_source._is_pdf_or_binary(tar_bytes) is False
    assert arxiv_source._is_pdf_or_binary(gz_bytes) is False

    destination = tmp_path / 'src'
    arxiv_source._extract_archive(tar_bytes, destination)
    assert (destination / 'a.tex').read_bytes() == DOC
    assert arxiv_source._is_pdf_or_binary(b'\x00\x01binary') is True


def test_write_plain_source_skips_containers(tmp_path):
    destination = tmp_path / 'plain'
    destination.mkdir()
    arxiv_source._write_plain_source(gzip.compress(DOC), destination)
    assert not (destination / 'main.tex').exists()
    arxiv_source._write_plain_source(DOC, destination)
    assert (destination / 'main.tex').read_bytes() == DOC


def _fake_download(payload: bytes):
    def fake(paper_id, work_dir, timeout=60):
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        archive = work_dir / 'source.tar.gz'
        archive.write_bytes(payload)
        return archive
    return fake


def test_fetch_arxiv_gzip_tex_source_not_rejected(tmp_path, monkeypatch):
    source_pdf = tmp_path / 'paper.pdf'
    source_pdf.write_bytes(PDF_BYTES)
    target = ArtifactLayout.for_source(source_pdf).parse_dir
    monkeypatch.setattr(arxiv_source, '_download', _fake_download(gzip.compress(DOC)))
    entry = arxiv_source.fetch_arxiv_source('2401.00001', target, source_path=source_pdf)
    assert entry == target / 'parsed_en.tex'
    assert entry.is_file()
    manifest = json.loads((target / 'parse_manifest.json').read_text(encoding='utf-8'))
    assert manifest['entrypoint'] == 'parsed_en.tex'
    assert manifest['source']['sha256']
    assert parse_state(source_pdf) == 'ready'


def test_fetch_nested_entry_preserves_relative_deps(tmp_path, monkeypatch):
    payload = _tar([
        ('sub/paper.tex', NESTED_DOC),
        ('sub/sec.tex', b'Section body without documentclass.\n'),
        ('sub/figs/plot.png', b'png'),
    ])
    target = tmp_path / 'parsed'
    monkeypatch.setattr(arxiv_source, '_download', _fake_download(payload))
    entry = arxiv_source.fetch_arxiv_source('2401.00002', target)
    assert entry == target / 'sub' / 'paper.tex'
    assert (target / 'sub' / 'sec.tex').is_file()
    assert not (target / 'main.tex').exists()
    manifest = json.loads((target / 'parse_manifest.json').read_text(encoding='utf-8'))
    assert manifest['entrypoint'] == 'sub/paper.tex'
    assert manifest['compile_cwd'] == 'sub'
    assert parse_entrypoint(target) == target / 'sub' / 'paper.tex'


def test_tex_include_graph_resolves_against_compile_cwd(tmp_path):
    root = tmp_path / 'root'
    (root / 'sub').mkdir(parents=True)
    (root / 'main.tex').write_text('\\input{sub/sec}\n', encoding='utf-8')
    (root / 'sub' / 'sec.tex').write_text('body\n\\input{chap}\n', encoding='utf-8')
    (root / 'sub' / 'chap.tex').write_text('chapter\n', encoding='utf-8')
    assert _tex_include_relpaths(root / 'main.tex', root) == ['sub/sec.tex', 'sub/chap.tex']

    nested = tmp_path / 'nested'
    (nested / 'sub').mkdir(parents=True)
    (nested / 'sub' / 'paper.tex').write_text('\\input{sec}\n', encoding='utf-8')
    (nested / 'sub' / 'sec.tex').write_text('body\n', encoding='utf-8')
    assert _tex_include_relpaths(nested / 'sub' / 'paper.tex', nested) == ['sub/sec.tex']


def test_parse_state_bound_to_source_sha(tmp_path):
    source = tmp_path / 'paper.pdf'
    source.write_bytes(PDF_BYTES)
    layout = ArtifactLayout.for_source(source)
    parse_dir = layout.ensure_parse_dir()
    (parse_dir / 'parsed_en.tex').write_bytes(DOC)
    write_parse_manifest(parse_dir, provider='mineru', entrypoint='parsed_en.tex', source=source)
    assert parse_state(source) == 'ready'
    assert operations.has_parsed_latex(source) is True

    source.write_bytes(PDF_BYTES + b'changed body')
    assert parse_state(source) == 'stale'
    assert operations.has_parsed_latex(source) is False
    with pytest.raises(ParseRequiredError):
        operations.translate_document(source, FakeTranslator())

    (parse_dir / 'parse_manifest.json').unlink()
    assert parse_state(source) == 'absent'
    assert operations.has_parsed_latex(source) is False


def test_manifest_entrypoint_traversal_falls_back(tmp_path):
    parse_dir = tmp_path / 'parsed'
    parse_dir.mkdir()
    (parse_dir / 'parsed_en.tex').write_bytes(DOC)
    write_parse_manifest(parse_dir, provider='x', entrypoint='../../evil.tex')
    assert parse_entrypoint(parse_dir) == parse_dir / 'parsed_en.tex'


def test_normalize_latex_ambiguous_basename_rejected(tmp_path):
    raw = tmp_path / 'raw'
    for rel, data in (
        ('a/fig.png', b'A'),
        ('b/fig.png', b'B'),
        ('c/plot.png', b'C'),
        ('paper.tex', (
            '\\documentclass{article}\n\\begin{document}\n'
            '\\includegraphics{fig.png}\n'
            '\\includegraphics{a/fig.png}\n'
            '\\includegraphics{plot.png}\n'
            '\\includegraphics{missing.png}\n'
            '\\end{document}\n'
        ).encode('utf-8')),
    ):
        path = raw / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    out = tmp_path / 'out'
    out.mkdir()
    main = _normalize_latex(raw, out)
    text = main.read_text(encoding='utf-8')
    assert '\\fbox{\\ttfamily [图缺失: fig.png]}' in text
    assert '\\fbox{\\ttfamily [图缺失: missing.png]}' in text
    assert 'figures/plot.png' in text
    assert 'figures/fig.png' in text
    assert (out / 'figures' / 'fig.png').read_bytes() == b'A'
    assert (out / 'figures' / 'fig-2.png').read_bytes() == b'B'
    missing = (out / 'figures_missing.txt').read_text(encoding='utf-8')
    assert '# fig.png' in missing and '# missing.png' in missing
    assert '% [图缺失' not in text


class _FakeParseProvider:
    def __init__(self):
        self.meta = SimpleNamespace(provider_id='fake-parse', name='fake', category='parse')
        self.calls = 0

    def validate_auth(self):
        return True, 'ok'

    def process_file(self, input_path, output_dir):
        self.calls += 1
        nested = Path(output_dir) / 'sub' / 'paper.tex'
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_bytes(NESTED_DOC)
        return str(nested)


def test_parse_document_partial_success_and_manifest(tmp_path, monkeypatch):
    source = tmp_path / 'paper.pdf'
    source.write_bytes(PDF_BYTES)
    provider = _FakeParseProvider()
    monkeypatch.setattr(operations, 'require_network', lambda operation: None)
    monkeypatch.setattr(operations.registry, 'get', lambda pid: provider)
    monkeypatch.setattr(
        operations, 'compile_latex',
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError('no engine')),
    )
    statuses: list[str] = []
    entry = operations.parse_document(
        source, provider_id='fake-parse', prefer_arxiv=False, polish=False,
        status_cb=statuses.append,
    )
    assert entry == ArtifactLayout.for_source(source).parse_dir / 'sub' / 'paper.tex'
    assert not (entry.parent.parent / 'main.tex').exists()
    assert parse_state(source) == 'ready'
    assert parse_entrypoint(entry.parent.parent) == entry
    assert any('部分完成' in item for item in statuses)


def test_parse_document_polish_failure_keeps_tex(tmp_path, monkeypatch):
    source = tmp_path / 'paper.pdf'
    source.write_bytes(PDF_BYTES)
    provider = _FakeParseProvider()
    monkeypatch.setattr(operations, 'require_network', lambda operation: None)
    monkeypatch.setattr(operations.registry, 'get', lambda pid: provider)
    monkeypatch.setattr(
        operations, '_polish_parsed_latex',
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError('claude unavailable')),
    )
    monkeypatch.setattr(
        operations, 'compile_latex',
        lambda *a, **k: (_ for _ in ()).throw(TexUntrustedError('skip')),
    )
    statuses: list[str] = []
    entry = operations.parse_document(
        source, provider_id='fake-parse', prefer_arxiv=False,
        project_root=tmp_path, status_cb=statuses.append,
    )
    assert entry.is_file()
    assert any('润色未完成（保留初稿）' in item for item in statuses)
    assert any('跳过自动编译' in item for item in statuses)


def test_recovery_preview_uses_actual_pages(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    pdf = root / 'p.pdf'
    pdf.write_bytes(PDF_BYTES)
    cache_dir = root / 'cache'
    cache_dir.mkdir()

    class _Paths:
        def cache_file(self, kind, key, suffix):
            return cache_dir / f'{kind}{suffix}'

    class _PreviewProvider:
        def preview_file(self, input_path, output_path, *, pages='1-6', ocr=False, language=''):
            target = Path(output_path)
            target.write_text('# Title\n\nAbstract text.\n', encoding='utf-8')
            return PreviewResult(str(target), '1-3', warnings=['低置信页'])

    service = object.__new__(MetadataRecoveryService)
    service.root = root.resolve()
    service.paths = _Paths()
    monkeypatch.setattr(recovery.registry, 'get', lambda pid: _PreviewProvider())
    text, label, warnings = service._preview(pdf, pages=6, ocr=False, fallback='')
    assert 'Abstract text.' in text
    assert label == 'MinerU pages 1-3'
    assert '低置信页' in warnings


def test_compile_latex_all_engines_fail_keeps_old_pdf(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'sub').mkdir(parents=True)
    entry = root / 'sub' / 'paper.tex'
    entry.write_bytes(NESTED_DOC)
    old_pdf = root / 'sub' / 'paper.pdf'
    old_pdf.write_bytes(b'%PDF-1.4\nOLD CONTENT\n')

    commands: list[list[str]] = []
    monkeypatch.setattr(mineru, '_tex_attempts', lambda name: [(['fake-engine', name], 1)])

    def fake_run(cmd, *, timeout, cwd=None, env=None):
        commands.append(list(cmd))
        return SimpleNamespace(returncode=1, stdout='', stderr='engine exploded')

    monkeypatch.setattr(mineru, '_run', fake_run)
    with pytest.raises(RuntimeError) as info:
        mineru.compile_latex(entry, cwd=root, trusted=True, timeout=30)
    message = str(info.value)
    assert '所有引擎均未产出有效 PDF' in message
    assert 'engine exploded' in message
    assert 'sub/paper.tex' in message
    assert commands == [['fake-engine', 'sub/paper.tex']]
    assert old_pdf.read_bytes() == b'%PDF-1.4\nOLD CONTENT\n'
    assert not list((root / 'sub').glob('.tex-build-*'))


def test_placeholder_tokens_are_unique_and_ordered():
    plan_a = at.AcademicLatexPlan.build('Alpha $x$ beta.')
    tokens_a = at._PLACEHOLDER_RE.findall(plan_a.protected_text)
    assert len(tokens_a) == 1
    plan_b = at.AcademicLatexPlan.build('Alpha $y$ beta.')
    tokens_b = at._PLACEHOLDER_RE.findall(plan_b.protected_text)
    assert tokens_a != tokens_b

    expected = ['[[WK_KEEP_0000aaaa_000000]]', '[[WK_KEEP_0000aaaa_000001]]']
    assert at._tokens_intact(' '.join(expected), expected) is True
    assert at._tokens_intact(' '.join(reversed(expected)), expected) is False
    assert at._tokens_intact(' '.join(expected[:1]), expected) is False


def test_fallback_output_revalidated_and_rejected():
    plan = at.AcademicLatexPlan.build('Alpha $x$ beta.')
    segment = plan.translatable_segments[0]

    def injector(text, target='zh-Hans', source='en'):
        return text + ' [[WK_KEEP_deadbeef_000001]]'

    with pytest.raises(at.TranslationContractError):
        at.translate_segment_preserving_tokens(
            segment, lambda text: injector(text),
        )


def test_fallback_keeps_tokens_in_order():
    plan = at.AcademicLatexPlan.build('Alpha $x$ beta.')
    segment = plan.translatable_segments[0]

    def dropper(text):
        return at._PLACEHOLDER_RE.sub('', text)

    restored = at.translate_segment_preserving_tokens(segment, dropper)
    assert restored == segment.text


@pytest.mark.parametrize('source', [
    'Plain text with $a+b$ and prices \\$5 and 50\\% done.\n',
    'Inline \\(x_1\\) then \\[ y = 2 \\] end.\n',
    '\\begin {align}\na &= b \\\\ % \\end{align} fake\nc &= d\n\\end{align}\ntail\n',
    '\\section{A \\emph{B} C}\n',
    '\\verb|x $ y| and `code`\n',
    'unclosed $math and \\section{group\n',
    '\\foo{a}{b} {nested \\emph{x}} tail\n',
])
def test_tokenize_identity_roundtrip(source):
    tokens = tokenize(source)
    assert ''.join(raw for _kind, raw in tokens) == source


def test_tokenize_math_and_comment_boundaries():
    tokens = tokenize('Price \\$5 and $x$.\n')
    keeps = [raw for kind, raw in tokens if kind == 'keep']
    assert '$x$' in keeps
    assert '\\$' in keeps

    tokens = tokenize('a % $not math$\nb $y$')
    keeps = [raw for kind, raw in tokens if kind == 'keep']
    comment = [raw for raw in keeps if raw.startswith('%')]
    assert comment == ['% $not math$']
    assert '$y$' in keeps

    tokens = tokenize('\\begin {align}\na &= b \\\\ % \\end{align} fake\nc &= d\n\\end{align}\n')
    env = [raw for kind, raw in tokens if kind == 'keep' and raw.startswith('\\begin')]
    assert len(env) == 1
    assert env[0].endswith('\\end{align}')
    assert '% \\end{align} fake' in env[0]


def test_tokenize_recursion_uses_current_buffer_coordinates():
    tokens = tokenize('\\section{Alpha \\emph{Beta} Gamma}')
    keeps = [raw for kind, raw in tokens if kind == 'keep']
    texts = ''.join(raw for kind, raw in tokens if kind == 'text')
    assert 'Beta' in texts
    assert '\\section{' in keeps and '\\emph{' in keeps
    assert all('Beta' not in raw for raw in keeps)
    plan = at.AcademicLatexPlan.build('\\section{Alpha \\emph{Beta} Gamma}')
    assert any('Beta' in segment.text for segment in plan.translatable_segments)


def test_glossary_applied_after_protection_only_to_prose(tmp_path):
    source = tmp_path / 'doc.tex'
    source.write_text(
        '\\documentclass{article}\n\\begin{document}\n'
        '库伦 定律与 $库伦$ 公式。\n'
        '\\end{document}\n',
        encoding='utf-8',
    )
    provider = FakeTranslator()
    output = tmp_path / 'out.tex'
    pipeline.translate_file(
        str(source), provider, target_lang='zh-Hans', output_path=str(output), resume=False,
    )
    text = output.read_text(encoding='utf-8')
    assert '库仑' in text and '$库伦$' in text

    english = tmp_path / 'en.tex'
    pipeline.translate_file(
        str(source), FakeTranslator(), target_lang='en', output_path=str(english), resume=False,
    )
    assert '库伦' in english.read_text(encoding='utf-8')
    assert pipeline._apply_glossary('库伦', 'en') == '库伦'
    assert pipeline._apply_glossary('库伦', 'zh-Hans') == '库仑'


def test_structured_formats_explicitly_rejected(tmp_path):
    provider = FakeTranslator()
    for suffix in ('.json', '.csv', '.srt', '.vtt'):
        source = tmp_path / f'data{suffix}'
        source.write_text('{"a": 1}', encoding='utf-8')
        with pytest.raises(TranslationFormatError):
            operations.translate_document(source, provider, polish=False)
    assert provider.calls == []
    assert '.json' not in DeepLTranslateProvider.meta.supported_formats
    assert '.csv' not in DeepLTranslateProvider.meta.supported_formats
    assert pipeline.MD_FORMATS == ('.md', '.markdown')


def test_translate_pdf_tree_preserves_dependencies(tmp_path, monkeypatch):
    source_pdf = tmp_path / 'paper.pdf'
    source_pdf.write_bytes(PDF_BYTES)
    layout = ArtifactLayout.for_source(source_pdf)
    parse_dir = layout.ensure_parse_dir()
    (parse_dir / 'parsed_en.tex').write_text(
        '\\documentclass{article}\n\\begin{document}\nHello world.\n'
        '\\input{sec}\n\\includegraphics{figures/x.png}\n\\end{document}\n',
        encoding='utf-8',
    )
    (parse_dir / 'sec.tex').write_text('Section contents here.\n', encoding='utf-8')
    (parse_dir / 'figures').mkdir()
    (parse_dir / 'figures' / 'x.png').write_bytes(b'PNG')
    write_parse_manifest(parse_dir, provider='mineru', entrypoint='parsed_en.tex', source=source_pdf)

    monkeypatch.setattr(
        operations, 'compile_latex',
        lambda *a, **k: (_ for _ in ()).throw(TexUntrustedError('skip')),
    )
    provider = FakeTranslator(_replacing({'Hello world.': '你好世界。', 'Section contents': '章节内容'}))
    statuses: list[str] = []
    result = operations.translate_document(
        source_pdf, provider, polish=False, status_cb=statuses.append,
        progress_path=str(tmp_path / 'progress.json'),
    )
    assert result == parse_dir / 'parsed_zh.tex'
    translated = result.read_text(encoding='utf-8')
    assert '你好世界。' in translated
    assert '\\input{sec_zh}' in translated
    assert 'figures/x.png' in translated
    assert '章节内容' in (parse_dir / 'sec_zh.tex').read_text(encoding='utf-8')
    assert (parse_dir / 'figures' / 'x.png').read_bytes() == b'PNG'
    manifest = json.loads((parse_dir / 'translation_manifest.json').read_text(encoding='utf-8'))
    assert set(manifest['translated']) == {'parsed_en.tex', 'sec.tex'}
    assert manifest['entrypoint'] == 'parsed_en.tex'
    assert manifest['translated_entry'] == 'parsed_zh.tex'
    assert 'Hello world.' in (parse_dir / 'parsed_en.tex').read_text(encoding='utf-8')
    assert any('跳过 PDF 编译' in item for item in statuses)


def test_direct_tex_translation_writes_sibling(tmp_path):
    source = tmp_path / 'doc.tex'
    original = (
        '\\documentclass{article}\n\\begin{document}\nHello there.\n'
        '\\end{document}\n'
    )
    source.write_text(original, encoding='utf-8')
    provider = FakeTranslator(_replacing({'Hello there.': '你好。'}))
    output = operations.translate_document(
        source, provider, polish=False, progress_path=str(tmp_path / 'p.json'),
    )
    assert output == tmp_path / 'doc.zh-Hans.tex'
    assert output.is_file()
    assert '你好。' in output.read_text(encoding='utf-8')
    assert source.read_text(encoding='utf-8') == original


def test_progress_hash_bound_to_source_bytes(tmp_path):
    state = tmp_path / 'state.json'
    source = tmp_path / 'a.txt'
    source.write_bytes(b'one')
    manager = ProgressManager(str(state), namespace='ns-one')
    manager.bind_snapshot(str(source), b'one')
    digest = manager.file_hash(str(source))

    mtime = source.stat().st_mtime
    source.write_bytes(b'two')
    os.utime(source, (mtime, mtime))
    assert manager.file_hash(str(source)) == digest
    assert ProgressManager(str(state), namespace='ns-one').file_hash(str(source)) != digest

    other = ProgressManager(str(state), namespace='ns-two')
    other.bind_snapshot(str(source), b'two')
    assert other.file_hash(str(source)) != digest


def test_translate_file_rejects_source_changed_mid_task(tmp_path):
    source = tmp_path / 'a.txt'
    source.write_text('Hello world. ' * 5, encoding='utf-8')
    before = source.read_bytes()

    def mutate(text, target, source_lang):
        source.write_bytes(before + b' tampered')
        return text

    with pytest.raises(RuntimeError) as info:
        pipeline.translate_file(str(source), FakeTranslator(mutate), resume=False)
    assert '源文件在翻译过程中被修改' in str(info.value)
    assert not (tmp_path / 'a-翻译.txt').exists()


def test_polish_change_guard_rejects_science_and_delete():
    def change(rel, kind, before, after):
        return SimpleNamespace(relative_path=rel, kind=kind, before=before, after=after)

    assert _is_safe_polish_change(
        change('t.tex', 'modify', '数字 10 % 的 $x$'.encode(), '数字 10 % 的 $x$，更流畅。'.encode()),
        't.tex',
    ) is True
    assert _is_safe_polish_change(
        change('t.tex', 'modify', '$a$ 公式'.encode(), '$b$ 公式'.encode()), 't.tex',
    ) is False
    assert _is_safe_polish_change(
        change('t.tex', 'delete', b'', b''), 't.tex',
    ) is False
    assert _is_safe_polish_change(
        change('other.tex', 'modify', b'plain', b'plain2'), 't.tex',
    ) is False
    assert _is_safe_polish_change(
        change('t.tex', 'modify', b'\xff', b'text'), 't.tex',
    ) is False


def test_retry_transient_then_success(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(pipeline, '_sleep_cancellable', lambda seconds, flag: sleeps.append(seconds))
    calls = {'n': 0}

    class Flaky(FakeTranslator):
        def _translate(self, text, target_lang='zh-Hans', source_lang='en'):
            calls['n'] += 1
            if calls['n'] == 1:
                raise TimeoutError('timed out')
            return 'ok'

    assert pipeline._call_with_retry(Flaky(), 'text', 'zh-Hans') == 'ok'
    assert calls['n'] == 2
    assert sleeps == [60.0]


def test_permanent_error_not_retried(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(pipeline, '_sleep_cancellable', lambda seconds, flag: sleeps.append(seconds))
    calls = {'n': 0}

    class Broken(FakeTranslator):
        def _translate(self, text, target_lang='zh-Hans', source_lang='en'):
            calls['n'] += 1
            raise ValueError('unsupported language')

    with pytest.raises(ValueError):
        pipeline._call_with_retry(Broken(), 'text', 'zh-Hans')
    assert calls['n'] == 1
    assert sleeps == []


def test_no_sleep_after_final_failure(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(pipeline, '_sleep_cancellable', lambda seconds, flag: sleeps.append(seconds))

    class Down(FakeTranslator):
        def _translate(self, text, target_lang='zh-Hans', source_lang='en'):
            raise ConnectionError('network unreachable')

    with pytest.raises(RuntimeError) as info:
        pipeline._call_with_retry(Down(), 'text', 'zh-Hans', max_retries=3)
    assert '已放弃本次重试' in str(info.value)
    assert len(sleeps) == 2


def test_cancel_interrupts_retry_wait():
    state = {'cancelled': False}

    class Down(FakeTranslator):
        def _translate(self, text, target_lang='zh-Hans', source_lang='en'):
            raise TimeoutError('timed out')

    def cancel():
        state['cancelled'] = True
        return True

    with pytest.raises(InterruptedError):
        pipeline._call_with_retry(Down(), 'text', 'zh-Hans', cancel_flag=cancel)


def test_translate_file_cancel_contract(tmp_path):
    source = tmp_path / 'doc.txt'
    source.write_text('Some English text. ' * 10, encoding='utf-8')
    provider = FakeTranslator()
    with pytest.raises(InterruptedError):
        pipeline.translate_file(str(source), provider, resume=False, cancel_flag=lambda: True)
    assert provider.calls == []
    assert not (tmp_path / 'doc-翻译.txt').exists()


def test_usage_counted_per_request(monkeypatch):
    monkeypatch.setattr(pipeline, '_pace', lambda provider, cancel_flag=None: None)
    usage: list[int] = []
    request = pipeline._make_request(FakeTranslator(), 'zh-Hans', 'en', None, usage.append)
    assert request('abcd') == 'abcd'
    request('ef')
    assert usage == [4, 2]


def test_transient_classification():
    assert pipeline._is_transient_error(TimeoutError('x')) is True
    assert pipeline._is_transient_error(ConnectionError('x')) is True
    assert pipeline._is_transient_error(ValueError('HTTP 429 rate limit')) is True
    assert pipeline._is_transient_error(ValueError('auth failed')) is False
    assert pipeline._is_transient_error(InterruptedError('cancel')) is False


def test_translate_file_rejects_same_output_path(tmp_path):
    source = tmp_path / 'a.txt'
    source.write_text('Hello world.', encoding='utf-8')
    provider = FakeTranslator()
    with pytest.raises(ValueError) as info:
        pipeline.translate_file(str(source), provider, output_path=str(source), resume=False)
    assert '拒绝覆盖原始文献' in str(info.value)
    assert provider.calls == []
    assert source.read_text(encoding='utf-8') == 'Hello world.'


@pytest.mark.parametrize('limit', [0, -1, -100, True, '1350', MAX_CHUNK_CHARS + 1])
def test_chunker_rejects_invalid_limits(limit):
    with pytest.raises(ValueError):
        TextChunker(limit)


def test_chunker_advances_and_respects_limit():
    text = ('word ' * 500).strip()
    chunks = TextChunker(200).chunk(text)
    assert len(chunks) > 1
    assert all(0 < len(chunk) <= 200 for chunk in chunks)
    joined = ''.join(chunks)
    assert ''.join(joined.split()) == ''.join(text.split())


def test_pipeline_rejects_non_positive_provider_limit(tmp_path):
    source = tmp_path / 'a.txt'
    source.write_text('Hello world.', encoding='utf-8')
    provider = FakeTranslator(max_chars=-5)
    with pytest.raises(ValueError) as info:
        pipeline.translate_file(str(source), provider, resume=False)
    assert '分块上限' in str(info.value)
    assert provider.calls == []


def _mineru_provider(token: str) -> MinerUParseProvider:
    provider = MinerUParseProvider()
    provider.config = {'MINERU_TOKEN': token}
    return provider


def test_mineru_token_never_in_argv(monkeypatch):
    token = 'sekret-token-123'
    provider = _mineru_provider(token)
    seen: list[list[str]] = []

    def fake_run(cmd, *, timeout, cwd=None, env=None):
        seen.append(list(cmd))
        assert token not in ' '.join(cmd)
        if cmd[1] == 'version':
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    monkeypatch.setattr(mineru, '_run', fake_run)
    ok, _message = provider.validate_auth()
    assert ok is True
    assert provider._conn_args() == []
    assert provider._conn_env()['MINERU_TOKEN'] == token
    assert token not in json.dumps(seen)


def test_mineru_verify_failure_is_not_authenticated(monkeypatch):
    token = 'sekret-token-456'
    provider = _mineru_provider(token)

    def fake_run(cmd, *, timeout, cwd=None, env=None):
        if cmd[1] == 'version':
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        return SimpleNamespace(returncode=1, stdout='', stderr=f'not logged in ({token})')

    monkeypatch.setattr(mineru, '_run', fake_run)
    ok, message = provider.validate_auth()
    assert ok is False
    assert '不能视为已认证' in message
    assert token not in message

    def broken_run(cmd, *, timeout, cwd=None, env=None):
        if cmd[1] == 'version':
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        raise OSError('network down')

    monkeypatch.setattr(mineru, '_run', broken_run)
    ok, message = provider.validate_auth()
    assert ok is False
    assert '无法验证' in message


def test_mineru_output_error_redacts_token():
    token = 'sekret-token-789'
    error = mineru._output_error(
        SimpleNamespace(returncode=2, stdout='', stderr=f'bad token {token}'),
        'MinerU', token,
    )
    assert token not in str(error)
