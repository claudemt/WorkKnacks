from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from app.library.archive import archive_supplement
from app.library.arxiv_source import _entry_meta, _parse_arxiv_ident, _verify_candidate
from app.library.biblio import export_bibtex
from app.library.crossref import (
    entry_from_crossref,
    entry_from_openalex,
    merge_network_metadata,
    search_crossref,
    search_openalex,
)
from app.library.entry import (
    Creator,
    LibraryEntry,
    is_valid_isbn,
    normalize_doi,
    strip_identifier_prose_tail,
)
from app.library.fetch import (
    _strip_reference_section,
    extract_doi,
    extract_isbn,
    metadata_from_latex,
)
from app.library.index import LibraryIndex
from app.library.recovery import MetadataRecoveryService, RecoveryCandidate, RecoveryReport
from app.library.rename import build_name
from app.library.scan import scan_project
from app.library.supplement import detect_supplement


PDF_BYTES = b'%PDF-1.4\n% fake but with valid header\n'


def _pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PDF_BYTES)
    return path


def test_entry_for_path_exact_match_beats_basename_collision(tmp_path: Path):
    root = tmp_path / 'lib'
    _pdf(root / 'A' / 'paper.pdf')
    _pdf(root / 'B' / 'paper.pdf')
    index = LibraryIndex(root)
    entry_a = LibraryEntry(title='论文 A', folder='A', files={'pdf': 'paper.pdf'})
    entry_b = LibraryEntry(title='论文 B', folder='B', files={'pdf': 'paper.pdf'})
    index.upsert(entry_a, save=False)
    index.upsert(entry_b, save=False)
    index.save()

    assert index.entry_for_path(root / 'B' / 'paper.pdf').id == entry_b.id
    assert index.entry_for_path(root / 'A' / 'paper.pdf').id == entry_a.id
    assert index.entry_for_path('paper.pdf') is None


def test_entry_for_path_rejects_outside_root_and_unique_basename_fallback(tmp_path: Path):
    root = tmp_path / 'lib'
    _pdf(root / 'C' / 'unique.pdf')
    outside = _pdf(tmp_path / 'outside' / 'unique.pdf')
    index = LibraryIndex(root)
    entry_c = LibraryEntry(title='唯一附件', folder='C', files={'pdf': 'unique.pdf'})
    index.upsert(entry_c, save=False)
    index.save()

    assert index.entry_for_path(root / 'C' / 'unique.pdf').id == entry_c.id
    assert index.entry_for_path(outside) is None
    assert index.entry_for_path('unique.pdf').id == entry_c.id


def test_entry_for_path_same_name_supplement_differs_from_primary(tmp_path: Path):
    root = tmp_path / 'lib'
    _pdf(root / 'A' / 'paper.pdf')
    _pdf(root / 'B' / 'paper.pdf')
    index = LibraryIndex(root)
    entry_a = LibraryEntry(title='论文 A', folder='A', files={'pdf': 'paper.pdf'})
    entry_b = LibraryEntry(
        title='论文 B', folder='B', files={'pdf': 'paper.pdf'},
        attachments=[{'path': 'paper.pdf', 'role': 'supplement'}],
    )
    index.upsert(entry_a, save=False)
    index.upsert(entry_b, save=False)
    index.save()
    assert index.entry_for_path(root / 'B' / 'paper.pdf').id == entry_b.id


def test_creator_roles_survive_dict_roundtrip():
    entry = LibraryEntry(
        title='合集',
        creators=[
            Creator(family='王', given='一'),
            Creator(family='李', given='二', creator_type='editor'),
            Creator(family='赵', given='三', creator_type='translator'),
        ],
    )
    clone = LibraryEntry.from_dict(entry.to_dict())
    assert [(c.family, c.creator_type) for c in clone.creators] == [
        ('王', 'author'), ('李', 'editor'), ('赵', 'translator'),
    ]
    assert clone.editors[0].family == '李'


def test_legacy_authors_and_editors_load_without_duplicates():
    legacy = {
        'title': '旧索引条目',
        'authors': [{'family': '王', 'given': '一'}],
        'editors': [{'family': '李', 'given': '二'}],
    }
    entry = LibraryEntry.from_dict(legacy)
    assert [(c.family, c.creator_type) for c in entry.creators] == [('王', 'author'), ('李', 'editor')]
    legacy_dup = {
        'title': '旧索引条目',
        'authors': [{'family': '王', 'given': '一'}, {'family': '王', 'given': '一'}],
        'editors': [{'family': '李', 'given': '二'}],
    }
    assert len(LibraryEntry.from_dict(legacy_dup).creators) == 2


def test_bibtex_exports_editor_and_translator():
    entry = LibraryEntry(
        title='编著示例',
        year=2020,
        creators=[
            Creator(family='Wang', given='Yi'),
            Creator(family='Li', given='Ming', creator_type='editor'),
            Creator(family='Zhao', given='San', creator_type='translator'),
        ],
    )
    bib = export_bibtex([entry])
    assert 'author = {Wang, Yi}' in bib
    assert 'editor = {Li, Ming}' in bib
    assert 'translator = {Zhao, San}' in bib


def test_remove_folder_prefix_persists_mapping_only_changes(tmp_path: Path):
    root = tmp_path / 'lib'
    root.mkdir()
    index = LibraryIndex(root)
    index.mark_failed('bad/x.pdf', '识别失败')
    assert 'bad/x.pdf' in index.data['mappings']
    index.remove_folder_prefix('bad')
    assert 'bad/x.pdf' not in index.data['mappings']

    reloaded = LibraryIndex(root)
    assert 'bad/x.pdf' not in reloaded.data['mappings']


def test_scan_treats_supplement_as_archived(tmp_path: Path):
    root = tmp_path / 'lib'
    _pdf(root / '论文甲' / '论文甲 - Supporting Information.pdf')
    index = LibraryIndex(root)
    entry = LibraryEntry(title='论文甲', folder='论文甲', files={'pdf': '论文甲.pdf'})
    index.upsert(entry, save=False)
    index.record_mapping(
        '论文甲/论文甲 - Supporting Information.pdf',
        entry=entry,
        original_name='si.pdf',
        folder='论文甲',
        status='supplement',
        save=True,
    )
    index.record_mapping(
        '论文甲/论文甲 - Supplement 2.pdf',
        entry=entry,
        original_name='si2.pdf',
        folder='论文甲',
        status='supplement',
        save=True,
    )

    result = scan_project(root, index)
    names = [p.name for p in result.organized]
    assert '论文甲 - Supporting Information.pdf' in names
    assert not [p for p in result.raw if 'Supporting' in p.name]
    assert '论文甲/论文甲 - Supplement 2.pdf' in result.missing


def test_scan_accepts_mixed_case_pdf_files_and_skips_pdf_directories(tmp_path: Path):
    fixture = tmp_path / 'source.PdF'
    fixture.write_bytes(b'%PDF-1.7')
    (tmp_path / 'folder.pdf').mkdir()
    parsed = tmp_path / 'parsed'
    parsed.mkdir()
    (parsed / 'output.PDF').write_bytes(b'%PDF-1.7')

    assert scan_project(tmp_path).raw == [fixture]


def test_find_duplicate_prefers_doi_and_arxiv_identity(tmp_path: Path):
    root = tmp_path / 'lib'
    root.mkdir()
    index = LibraryIndex(root)
    index.upsert(LibraryEntry(title='深度学习综述', doi='10.1000/abc',
                              creators=[Creator(family='张')], year=2020), save=False)
    index.upsert(LibraryEntry(title='量子光学进展', arxiv_id='2301.00001',
                              creators=[Creator(family='李')], year=2023), save=True)

    dup, reason, _ = index.find_duplicate(LibraryEntry(title='题名不同', doi='https://doi.org/10.1000/ABC'))
    assert dup is not None and reason == 'doi'
    dup2, reason2, _ = index.find_duplicate(LibraryEntry(title='题名不同', arxiv_id='2301.00001v3'))
    assert dup2 is not None and reason2 == 'arxiv'


def test_find_duplicate_title_only_needs_author_or_year_evidence(tmp_path: Path):
    root = tmp_path / 'lib'
    root.mkdir()
    index = LibraryIndex(root)
    index.upsert(LibraryEntry(title='城市历史研究', creators=[Creator(family='李浩')], year=2019),
                 save=True)

    dup, reason, score = index.find_duplicate(
        LibraryEntry(title='城市历史研究', creators=[Creator(family='王五')], year=2019))
    assert dup is None and reason == 'ambiguous' and score >= 0.92
    dup2, reason2, _ = index.find_duplicate(
        LibraryEntry(title='城市历史研究', creators=[Creator(family='李浩')]))
    assert dup2 is not None and reason2 == 'title'


def test_entry_meta_keeps_old_style_arxiv_id_and_version():
    xml = (
        '<?xml version="1.0"?>'
        '<entry xmlns="http://www.w3.org/2005/Atom">'
        '<id>http://arxiv.org/abs/hep-th/9901001v2</id>'
        '<title>An Old Style Paper</title>'
        '<author><name>Alice Smith</name></author>'
        '<published>1999-01-05T00:00:00Z</published>'
        '</entry>'
    )
    meta = _entry_meta(ET.fromstring(xml), {'atom': 'http://www.w3.org/2005/Atom'})
    assert meta['id'] == 'hep-th/9901001'
    assert meta['version'] == 'v2'
    assert meta['year'] == 1999
    assert _parse_arxiv_ident('http://arxiv.org/abs/2301.12345v3') == ('2301.12345', 'v3')
    assert _parse_arxiv_ident('http://arxiv.org/abs/2301.12345') == ('2301.12345', '')


def test_verify_candidate_uses_year_evidence():
    meta = {'title': 'Quantum Optics in Curved Space', 'authors': ['Alice Smith'], 'year': 1999}
    assert not _verify_candidate(meta, 'Quantum Optics in Curved Space', None, 2020)
    assert _verify_candidate(meta, 'Quantum Optics in Curved Space', ['Smith'], 2001)
    assert _verify_candidate(meta, 'Quantum Optics in Curved Space')


def test_reference_section_identifiers_are_excluded():
    text = 'A Paper Title\nDOI: 10.1234/current.1\nAbstract\nbody\nReferences\n[1] Other work 10.9999/other.9'
    evidence = _strip_reference_section(text)
    assert '10.9999/other.9' not in evidence
    assert extract_doi(evidence) == '10.1234/current.1'


def test_resolve_arxiv_id_keeps_version(monkeypatch, tmp_path: Path):
    from app.library import operations

    monkeypatch.setattr(operations, 'arxiv_id_for_title', lambda *a, **k: '2301.12345v2')
    source = tmp_path / 'paper.md'
    source.write_text('x', encoding='utf-8')
    resolved = operations._resolve_arxiv_id(None, source, title='Some English Title')
    assert resolved == '2301.12345v2'


class _FakeFetcher:
    def __init__(self, crossref=None, openalex=None, arxiv=None, title_hit=None):
        self._crossref = crossref
        self._openalex = openalex
        self._arxiv = arxiv
        self._title_hit = title_hit
        self.calls: list[str] = []

    def crossref_by_doi(self, doi):
        self.calls.append('crossref_by_doi')
        return self._crossref

    def openalex_by_doi(self, doi):
        self.calls.append('openalex_by_doi')
        return self._openalex

    def arxiv_by_id(self, arxiv_id):
        self.calls.append('arxiv_by_id')
        return self._arxiv

    def crossref_search(self, title, authors):
        self.calls.append('crossref_search')
        return self._title_hit

    def openalex_search(self, title, authors):
        self.calls.append('openalex_search')
        return None


class _FakeAgent:
    def __init__(self, output: str = ''):
        self.output = output

    def run_automatic(self, prompt, task_kind=''):
        return type('Run', (), {'output': self.output})()


def _service(tmp_path: Path, fetcher, agent=None) -> MetadataRecoveryService:
    service = MetadataRecoveryService(tmp_path, fetcher=fetcher, agent=agent or _FakeAgent())
    return service


def test_recovery_searches_doi_across_providers(tmp_path: Path):
    fetcher = _FakeFetcher(
        crossref=LibraryEntry(title='Crossref 标题', doi='10.5555/xyz'),
        openalex=LibraryEntry(title='OpenAlex 标题', doi='10.5555/xyz'),
    )
    service = _service(tmp_path, fetcher)
    local = LibraryEntry(title='首页标题')
    candidates, warnings = service._search_candidates(local, 'DOI: 10.5555/xyz')
    assert 'crossref_by_doi' in fetcher.calls and 'openalex_by_doi' in fetcher.calls
    merged = [c for c in candidates if 'Crossref · DOI' in c.source and 'OpenAlex · DOI' in c.source]
    assert merged, [c.source for c in candidates]
    assert 'arxiv_by_id' not in fetcher.calls
    assert not warnings


def test_recovery_isbn_only_reports_missing_adapter(tmp_path: Path):
    fetcher = _FakeFetcher()
    service = _service(tmp_path, fetcher)
    local = LibraryEntry()
    candidates, warnings = service._search_candidates(local, 'ISBN 978-7-114-12345-0')
    assert candidates == []
    assert any('ISBN' in w for w in warnings)
    report = RecoveryReport(local_entry=local, preview_text='', preview_source='', scan_likely=False,
                            candidates=candidates)
    assert report.needs_manual_metadata is True


def test_recovery_falls_back_to_title_search(tmp_path: Path):
    fetcher = _FakeFetcher(title_hit=LibraryEntry(title='题名命中', doi='10.7777/t'))
    service = _service(tmp_path, fetcher)
    local = LibraryEntry(title='题名命中')
    candidates, _ = service._search_candidates(local, '没有标识符的首页文本')
    assert candidates and candidates[0].source == 'Crossref · 题名'
    assert 'crossref_search' in fetcher.calls


def test_ai_adjudication_rejects_bool_index_and_nonfinite_confidence(tmp_path: Path):
    agent = _FakeAgent('{"recommended": true, "confidence": NaN, "warnings": "oops"}')
    service = _service(tmp_path, _FakeFetcher(), agent)
    candidate = RecoveryCandidate(source='Crossref · DOI', entry=LibraryEntry(title='命中'), score=0.9)
    report = RecoveryReport(local_entry=LibraryEntry(title='本地'), preview_text='', preview_source='',
                            scan_likely=False, candidates=[candidate], recommended_index=0)
    service._ai_adjudicate(report)
    assert report.recommended_index == -1
    assert report.ai_confidence == 0.0
    assert all('AI核对' not in w for w in report.warnings)


def test_ai_adjudication_malformed_json_is_not_success(tmp_path: Path):
    agent = _FakeAgent('这不是 JSON')
    service = _service(tmp_path, _FakeFetcher(), agent)
    candidate = RecoveryCandidate(source='Crossref · DOI', entry=LibraryEntry(title='命中'), score=0.9)
    report = RecoveryReport(local_entry=LibraryEntry(title='本地'), preview_text='', preview_source='',
                            scan_likely=False, candidates=[candidate], recommended_index=0)
    service._ai_adjudicate(report)
    assert report.ai_used is False
    assert report.recommended_index == 0
    assert any('AI' in w for w in report.warnings)


def _crossref_payload(title: str, family: str) -> str:
    items = [{
        'title': [title], 'author': [{'family': family}],
        'container-title': ['测试学报'], 'issued': {'date-parts': [[2020]]}, 'DOI': '10.1/x',
    }]
    return json.dumps({'message': {'items': items}}, ensure_ascii=False)


def test_short_substring_title_not_accepted_without_author_evidence():
    payload = _crossref_payload('非线性光学中的量子信息处理与多体相互作用理论', '王五')
    assert search_crossref('光学', [], lambda url: payload) is None
    assert search_crossref('光学', ['王五'], lambda url: payload) is None


def test_substring_recall_requires_matching_authors():
    payload = _crossref_payload('非线性光学中的量子信息处理与多体相互作用理论', '王五')
    assert search_crossref('非线性光学', ['李四'], lambda url: payload) is None
    entry = search_crossref('非线性光学', ['王五'], lambda url: payload)
    assert entry is not None and entry.title.startswith('非线性光学')


def test_openalex_search_uses_author_constraint():
    hit = {'title': '非线性光学中的量子信息处理', 'publication_year': 2020,
           'authorships': [{'author': {'display_name': '王五'}}],
           'primary_location': {'source': {}}, 'biblio': {}}
    payload = json.dumps({'results': [hit]}, ensure_ascii=False)
    assert search_openalex('非线性光学', ['李四'], lambda url: payload) is None
    entry = search_openalex('非线性光学', ['王五'], lambda url: payload)
    assert entry is not None


def test_crossref_adapter_keeps_type_editor_pages_and_relation():
    entry = entry_from_crossref({
        'title': ['编著测试'],
        'type': 'book',
        'editor': [{'family': '李', 'given': '明'}],
        'author': [{'name': '某某学会'}],
        'publisher': '某出版社',
        'page': '10-20',
        'ISBN': ['9787114123450'],
        'DOI': '10.1234/book',
        'relation': {'is-supplement-to': [{'id-type': 'doi', 'id': '10.1234/parent'}]},
    })
    assert entry.item_type == 'book'
    assert entry.publisher == '某出版社'
    assert entry.pages == '10-20'
    assert entry.isbn == '9787114123450'
    assert [c.creator_type for c in entry.creators] == ['author', 'editor']
    assert entry.creators[0].family == '某某学会'
    detection = detect_supplement('', filename='x.pdf', metadata=entry.extra)
    assert detection.parent_doi == '10.1234/parent'
    assert detection.parent_doi_verified is True


def test_openalex_adapter_maps_document_type():
    entry = entry_from_openalex({'title': 'A Book', 'type': 'book', 'publication_year': 2018,
                                 'authorships': [], 'primary_location': {'source': {}}, 'biblio': {}})
    assert entry.item_type == 'book'


def test_merge_network_metadata_refuses_conflicting_doi():
    local = LibraryEntry(title='本地文献', doi='10.1000/one')
    net = LibraryEntry(title='另一篇文献', doi='10.2000/two', publication_title='某刊', year=2021)
    filled = merge_network_metadata(local, net)
    assert filled == []
    assert local.publication_title == '' and local.year is None


def test_supplement_archives_into_existing_mother_by_parent_doi(tmp_path: Path):
    root = tmp_path / 'lib'
    root.mkdir()
    index = LibraryIndex(root)
    mother = LibraryEntry(title='母文章标题', doi='10.1234/parent')
    index.upsert(mother, save=True)

    si = _pdf(root / 'si.pdf')
    si_entry = LibraryEntry(title='Supporting Information', doi='10.1234/si')
    result = archive_supplement(root, si, si_entry, index=index,
                                parent_doi='10.1234/parent', supplement_doi='10.1234/si')

    assert result.entry.id == mother.id
    assert result.entry.doi == '10.1234/parent'
    assert result.entry.title == '母文章标题'
    attachment = result.entry.supplementary_attachments[0]
    assert attachment.doi == '10.1234/si'
    assert attachment.relation_target == '10.1234/parent'


def test_supplement_first_binds_verified_parent_doi(tmp_path: Path):
    root = tmp_path / 'lib'
    root.mkdir()
    index = LibraryIndex(root)
    si = _pdf(root / 'si.pdf')
    si_entry = LibraryEntry(
        title='Supporting Information for Study',
        doi='10.1234/si',
        extra={'relation': {'is-supplement-to': [{'id-type': 'doi', 'id': '10.1234/parent'}]}},
    )
    result = archive_supplement(root, si, si_entry, index=index,
                                parent_doi='10.1234/parent', supplement_doi='10.1234/si')
    assert result.entry.doi == '10.1234/parent'
    assert result.entry.extra.get('supplementDoi') == '10.1234/si'

    later = LibraryEntry(title='The Real Mother Title', doi='10.1234/parent')
    duplicate, reason, _ = index.find_duplicate(later)
    assert duplicate is not None and reason == 'doi'
    assert duplicate.id == result.entry.id


def test_supplement_unverified_parent_doi_stays_pending(tmp_path: Path):
    root = tmp_path / 'lib'
    root.mkdir()
    index = LibraryIndex(root)
    si = _pdf(root / 'si.pdf')
    si_entry = LibraryEntry(title='SI 未知关系', doi='10.1234/si')
    result = archive_supplement(root, si, si_entry, index=index,
                                parent_doi='10.1234/parent', supplement_doi='10.1234/si')
    assert result.entry.doi == '10.1234/si'
    assert result.entry.extra.get('supplementPending') is True
    assert result.entry.extra.get('supplementPendingDoi') == '10.1234/parent'


def test_supplement_does_not_take_folder_owned_by_other_entry(tmp_path: Path):
    root = tmp_path / 'lib'
    root.mkdir()
    index = LibraryIndex(root)
    entry = LibraryEntry(title='占用测试')
    base = build_name(entry, index.rename_template, root=root)
    other = LibraryEntry(title='别的文献', folder=base)
    index.upsert(other, save=False)
    index.save()
    _pdf(root / base / '别的文献.pdf')

    si = _pdf(root / 'si.pdf')
    result = archive_supplement(root, si, entry, index=index)
    assert result.folder.name == base + ' (2)'


def test_normalize_doi_keeps_balanced_suffix():
    assert normalize_doi('10.1234/item(1)') == '10.1234/item(1)'
    assert normalize_doi('10.1234/item(1)') != normalize_doi('10.1234/item(1')
    assert normalize_doi('https://doi.org/10.1234/Item(1)') == '10.1234/item(1)'


def test_prose_doi_strips_sentence_punctuation_only():
    assert strip_identifier_prose_tail('10.1234/item(1).') == '10.1234/item(1)'
    assert strip_identifier_prose_tail('10.1234/plain).') == '10.1234/plain'
    assert extract_doi('cited as doi 10.1234/item(1). Next sentence') == '10.1234/item(1)'
    assert extract_doi('see 10.1234/plain).') == '10.1234/plain'


def test_isbn_checksum_validation():
    assert is_valid_isbn('9787114123450') is True
    assert is_valid_isbn('978-7-114-12345-0') is True
    assert is_valid_isbn('9787114123456') is False
    assert is_valid_isbn('0306406152') is True
    assert is_valid_isbn('0306406153') is False
    assert extract_isbn('ISBN 978-7-114-12345-6') == ''
    assert extract_isbn('ISBN 0306406152') == '0306406152'


def test_latex_english_title_with_texorpdfstring_and_nested_emphasis():
    tex = r'''
\documentclass{article}
\title{\texorpdfstring{Quantum \emph{Optics} in $\mathbb{R}^3$}{Quantum Optics}}
\author{Alice Smith \and Bob Jones}
\author{Carol Lee}
\date{2021}
\begin{document}
\maketitle
\begin{abstract}Body text.\end{abstract}
\end{document}
'''
    entry = metadata_from_latex(tex, filename='x')
    assert entry.title.startswith('Quantum')
    assert 'Optics' in entry.title
    assert entry.language == 'en'
    assert '\\emph' in entry.extra.get('titleLatex', '')
    assert [c.family for c in entry.creators] == ['Smith', 'Jones', 'Lee']
    assert entry.year == 2021


def test_latex_multiple_authors_with_semicolon_and_chinese_title():
    tex = r'''
\documentclass{ctexart}
\title{北京——都市计划的无比杰作}
\author{梁思成；林徽因}
\date{2020}
\begin{document}
\maketitle
\end{document}
'''
    entry = metadata_from_latex(tex, filename='x')
    assert entry.title == '北京——都市计划的无比杰作'
    assert entry.language == 'zh'
    assert [c.family for c in entry.creators] == ['梁思成', '林徽因']
