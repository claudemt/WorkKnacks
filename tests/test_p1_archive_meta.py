from __future__ import annotations

from pathlib import Path

import pytest

from app.core.project_paths import ProjectPaths
from app.library.artifacts import ArtifactLayout, create_manual_note
from app.library.entry import Attachment, LibraryEntry


def _enable(monkeypatch):
    monkeypatch.setenv('REALTIME_BACKUP', '1')


def _pdf(path: Path, marker: str = 'PDF') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f'%PDF-1.4 {marker}'.encode())
    return path


def _entry(title='测试', year=2020, folder=''):
    entry = LibraryEntry(title=title)
    entry.folder = folder
    return entry


def test_archive_publishes_index_only_after_citation(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library import archive as archive_mod
    from app.library.archive import archive_pdf
    from app.library.history import HistoryStore
    from app.library.index import LibraryIndex

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    source = _pdf(root / 'draft.pdf')

    def boom(folder, entry):
        raise OSError('citation disk full')

    monkeypatch.setattr(archive_mod, 'write_citation_bundle', boom)
    entry = _entry(title='Paper')
    with pytest.raises(OSError):
        archive_pdf(root, source, entry)

    assert LibraryIndex(root).get(entry.id) is None
    store = HistoryStore(root)
    assert store.can_undo() is True
    store.undo(None)
    assert source.exists()


def test_archive_rejects_corrupt_target_before_index(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library import archive as archive_mod
    from app.library.archive import archive_pdf
    from app.library.index import LibraryIndex

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    source = _pdf(root / 'draft.pdf')
    real = archive_mod.ensure_pdf_openable

    def check(path, *, label='PDF'):
        if label == '归档后的 PDF':
            raise RuntimeError('corrupt payload')
        return real(path, label=label)

    monkeypatch.setattr(archive_mod, 'ensure_pdf_openable', check)
    entry = _entry(title='Paper')
    with pytest.raises(RuntimeError):
        archive_pdf(root, source, entry)
    assert LibraryIndex(root).get(entry.id) is None


def test_archive_part_merge_keeps_source_outside_old_folder(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.archive import archive_part_merge
    from app.library.index import LibraryIndex
    from app.library.parts import parse_part

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    folder = root / 'Optics'
    _pdf(folder / 'Optics.pdf', 'MAIN')
    entry = _entry(title='Optics', folder='Optics')
    entry.files['pdf'] = 'Optics.pdf'
    entry.add_attachment(Attachment(path='Optics.pdf', role='primary'))
    index = LibraryIndex(root)
    index.upsert(entry)

    source = _pdf(root / 'Optics Part II.pdf', 'PART2')
    part = parse_part('Optics Part II')
    result = archive_part_merge(root, source, entry, index=index, part=part)

    assert result.pdf.name == 'Optics Part II.pdf'
    assert result.pdf.is_file()
    assert not source.exists()
    assert parse_part(result.pdf.stem).order == 2
    saved = LibraryIndex(root).get(entry.id)
    assert 'Optics Part II.pdf' in saved.files['parts']

    with pytest.raises(ValueError):
        archive_part_merge(root, _pdf(root / 'duplicate.pdf', 'PART2B'), entry, index=index, part=parse_part('Optics Part 2'))


def test_archive_part_merge_moves_part_sidecars(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.archive import archive_part_merge
    from app.library.index import LibraryIndex
    from app.library.parts import parse_part

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    folder = root / 'Optics'
    _pdf(folder / 'Optics.pdf', 'MAIN')
    translation = root / 'translations' / 'Optics Part II.zh-Hans.tex'
    translation.parent.mkdir(parents=True)
    translation.write_text('translated', encoding='utf-8')
    entry = _entry(title='Optics', folder='Optics')
    entry.files['pdf'] = 'Optics.pdf'
    entry.add_attachment(Attachment(path='Optics.pdf', role='primary'))
    index = LibraryIndex(root)
    index.upsert(entry)

    source = _pdf(root / 'Optics Part II.pdf', 'PART2')
    result = archive_part_merge(root, source, entry, index=index, part=parse_part('Optics Part II'))

    assert not translation.exists()
    moved = folder / 'translations' / 'Optics Part II.zh-Hans.tex'
    assert moved.is_file()
    part = next(a for a in result.entry.attachments if a.role == 'part')
    assert part.artifacts.get('translations') == ['translations/Optics Part II.zh-Hans.tex']


def test_archive_part_merge_relocates_source_from_renamed_folder(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.archive import archive_part_merge
    from app.library.index import LibraryIndex
    from app.library.parts import parse_part

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    old_folder = root / 'Old title'
    _pdf(old_folder / 'Old title.pdf', 'MAIN')
    source = _pdf(old_folder / 'Optics Part II.pdf', 'PART2')
    entry = _entry(title='Old title', folder='Old title')
    entry.files['pdf'] = 'Old title.pdf'
    entry.add_attachment(Attachment(path='Old title.pdf', role='primary'))
    index = LibraryIndex(root)
    index.upsert(entry)

    entry.title = 'Optics'
    result = archive_part_merge(root, source, entry, index=index, part=parse_part('Optics Part II'))

    assert result.folder.name == 'Optics'
    assert not old_folder.exists()
    assert (result.folder / 'Optics Part II.pdf').is_file()
    assert (result.folder / 'Optics.pdf').is_file()
    assert parse_part(result.pdf.stem).order == 2


def test_history_groups_are_isolated_per_project(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.history import HistoryStore

    project_a = tmp_path / 'a'
    project_b = tmp_path / 'b'
    for project in (project_a, project_b):
        project.mkdir()
        (project / 'doc.md').write_text('original', encoding='utf-8')
    store_a = HistoryStore(project_a)
    store_b = HistoryStore(project_b)

    store_a.begin_group()
    store_b.begin_group()
    try:
        entry_a = store_a.before_mutation([project_a / 'doc.md'])
        (project_a / 'doc.md').write_text('changed-a', encoding='utf-8')
        entry_b = store_b.before_mutation([project_b / 'doc.md'])
        (project_b / 'doc.md').write_text('changed-b', encoding='utf-8')
    finally:
        store_a.end_group()
        store_b.end_group()

    assert entry_a['group_id'] and entry_b['group_id']
    store_a.undo(None)
    assert (project_a / 'doc.md').read_text(encoding='utf-8') == 'original'
    assert (project_b / 'doc.md').read_text(encoding='utf-8') == 'changed-b'
    store_b.undo(None)
    assert (project_b / 'doc.md').read_text(encoding='utf-8') == 'original'


def test_history_backup_failure_propagates(tmp_path, monkeypatch):
    _enable(monkeypatch)
    import app.library.history as history_mod
    from app.library.history import HistoryStore

    root = tmp_path
    (root / 'parsed' / 'parsed_en.tex').parent.mkdir()
    (root / 'parsed' / 'parsed_en.tex').write_text('tex', encoding='utf-8')

    def boom(*args, **kwargs):
        raise PermissionError('no backup access')

    monkeypatch.setattr(history_mod.shutil, 'copytree', boom)
    store = HistoryStore(root)
    with pytest.raises(PermissionError):
        store.before_mutation([root / 'parsed'])
    assert HistoryStore(root).can_undo() is False


def test_can_undo_sees_history_from_other_instance(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.history import HistoryStore

    root = tmp_path
    (root / 'doc.md').write_text('original', encoding='utf-8')
    gui_store = HistoryStore(root)
    assert gui_store.can_undo() is False

    writer = HistoryStore(root)
    writer.before_mutation([root / 'doc.md'])
    (root / 'doc.md').write_text('changed', encoding='utf-8')

    assert gui_store.can_undo() is True
    assert 'doc.md' in gui_store.describe_top()
    gui_store.undo(None)
    assert gui_store.can_undo() is False
    assert (root / 'doc.md').read_text(encoding='utf-8') == 'original'


def test_user_index_json_and_state_index_are_distinct(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.history import HistoryStore
    from app.library.index import LibraryIndex

    root = tmp_path
    user_file = root / 'index.json'
    user_file.write_text('{"user": "original"}', encoding='utf-8')
    index = LibraryIndex(root)
    index.upsert(_entry(title='Existing'))
    internal_bytes = index.path.read_bytes()

    store = HistoryStore(root)
    store.before_mutation([user_file], index)
    user_file.write_text('{"user": "edited"}', encoding='utf-8')
    index.data['renameTemplate'] = 'changed'
    index.save()
    assert index.path.read_bytes() != internal_bytes

    store.undo(None)
    assert user_file.read_text(encoding='utf-8') == '{"user": "original"}'
    assert index.path.read_bytes() == internal_bytes


def test_supplement_only_entry_rename_is_undoable(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.archive import rename_archived_entry
    from app.library.history import HistoryStore
    from app.library.index import LibraryIndex

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    folder = root / 'Paper'
    si_name = 'Paper - Supporting Information.pdf'
    _pdf(folder / si_name, 'SI')
    entry = _entry(title='Paper', folder='Paper')
    entry.files['supplements'] = [si_name]
    entry.add_attachment(Attachment(path=si_name, role='supplement', title='SI'))
    index = LibraryIndex(root)
    index.upsert(entry)

    entry.title = '新标题'
    index.upsert(entry)
    result = rename_archived_entry(root, entry, index=index)

    assert result.folder.name == '新标题'
    assert (result.folder / '新标题 - Supporting Information.pdf').is_file()
    assert not folder.exists()

    store = HistoryStore(root)
    assert store.can_undo() is True
    store.undo(None)
    assert folder.is_dir()
    assert (folder / si_name).is_file()
    assert not (root / '新标题').exists()


@pytest.mark.parametrize('name', ['CON.txt', 'nul.dat', 'Aux.tar.gz', 'COM1.pdf'])
def test_reserved_names_with_extension_are_sanitized(name):
    from app.library.rename import get_valid_file_name, validate_windows_file_name

    cleaned = get_valid_file_name(name)
    assert cleaned != name
    assert not cleaned.casefold().startswith(('con.', 'nul.', 'aux.', 'com1.'))
    with pytest.raises(ValueError):
        validate_windows_file_name(name)


def test_build_name_refuses_impossible_root_budget(tmp_path, monkeypatch):
    import app.library.rename as rename_mod
    from app.library.rename import build_name

    monkeypatch.setattr(rename_mod, 'WINDOWS_SHELL_PATH_LIMIT', 40)
    root = tmp_path / ('x' * 30)
    root.mkdir()
    with pytest.raises(ValueError):
        build_name(_entry(title='Some long title'), root=root)


def test_translation_paths_differ_for_same_stem(tmp_path):
    pdf = ArtifactLayout.for_source(tmp_path / 'paper.pdf')
    tex = ArtifactLayout.for_source(tmp_path / 'paper.tex')
    assert pdf.translation_path('zh-Hans', '.tex') == tmp_path / 'parsed' / 'parsed_zh.tex'
    assert tex.translation_path('zh-Hans', '.tex') != pdf.translation_path('zh-Hans', '.tex')
    assert tex.translation_path('zh-Hans', '.tex').name.startswith('paper_tex.')


def test_remap_folder_prefix_conflict_is_rejected(tmp_path):
    from app.library.index import LibraryIndex

    root = tmp_path
    index = LibraryIndex(root)
    entry_a = _entry(title='A', folder='A')
    entry_b = _entry(title='B', folder='B')
    index.upsert(entry_a, save=False)
    index.upsert(entry_b, save=False)
    index.record_mapping('A/x.pdf', entry=entry_a, original_name='x.pdf', folder='A', save=False)
    index.record_mapping('B/x.pdf', entry=entry_b, original_name='x.pdf', folder='B', save=False)
    index.save()

    with pytest.raises(ValueError):
        index.remap_folder_prefix('A', 'B')

    reloaded = LibraryIndex(root)
    assert reloaded.get(entry_a.id).folder == 'A'
    assert reloaded.get(entry_b.id).folder == 'B'
    assert reloaded.mapping_for('A/x.pdf')['entryId'] == entry_a.id
    assert reloaded.mapping_for('B/x.pdf')['entryId'] == entry_b.id


def test_manual_note_allocation_preserves_existing(tmp_path):
    folder = tmp_path / 'Paper'
    notes = folder / 'notes'
    notes.mkdir(parents=True)
    (notes / 'note01.md').write_text('user content', encoding='utf-8')

    note = create_manual_note(folder)
    assert note.name == 'note02.md'
    assert (notes / 'note01.md').read_text(encoding='utf-8') == 'user content'


def test_manual_note_concurrent_creates_are_distinct(tmp_path):
    import threading

    folder = tmp_path / 'Paper'
    results = []
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        results.append(create_manual_note(folder))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == len(set(results)) == 4
    for path in results:
        assert path.is_file()
        assert path.read_text(encoding='utf-8') == '# 笔记\n\n'


def test_archive_keeps_supplement_and_failed_mappings(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.archive import archive_pdf
    from app.library.index import LibraryIndex

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    index = LibraryIndex(root)
    parent = _entry(title='Parent', folder='Parent')
    index.upsert(parent, save=False)
    _pdf(root / 'Parent' / 'SI.pdf', 'SI')
    _pdf(root / 'other' / 'paper.pdf', 'FAILED')
    index.record_mapping('Parent/SI.pdf', entry=parent, original_name='SI-orig.pdf', folder='Parent', status='supplement', save=False)
    index.mark_failed('other/paper.pdf', 'old failure')
    index.save()

    source = _pdf(root / 'paper.pdf', 'NEW')
    result = archive_pdf(root, source, _entry(title='Paper'), index=index)

    saved = LibraryIndex(root)
    si = saved.mapping_for('Parent/SI.pdf')
    assert si and si['entryId'] == parent.id and si['originalName'] == 'SI-orig.pdf'
    failed = saved.mapping_for('other/paper.pdf')
    assert failed and failed['status'] == 'failed'
    primary = saved.mapping_for(Path(result.entry.folder) / result.pdf.name)
    assert primary and primary['entryId'] == result.entry.id
    assert primary['originalName'] == 'paper.pdf'


def test_rename_keeps_supplement_mapping_in_sync(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.archive import archive_pdf, archive_supplement, rename_archived_entry
    from app.library.index import LibraryIndex

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    index = LibraryIndex(root)
    entry = _entry(title='Paper')
    first = archive_pdf(root, _pdf(root / 'draft.pdf', 'MAIN'), entry, index=index)
    archive_supplement(root, _pdf(root / 'si.pdf', 'SI'), first.entry, index=index)

    saved = LibraryIndex(root)
    supplement_keys = [k for k, v in saved.data['mappings'].items() if v.get('status') == 'supplement']
    assert len(supplement_keys) == 1
    old_key = supplement_keys[0]

    saved_entry = saved.get(first.entry.id)
    saved_entry.title = 'Renamed'
    saved.upsert(saved_entry)
    result = rename_archived_entry(root, saved_entry, index=saved)

    saved2 = LibraryIndex(root)
    si_name = saved_entry.files['supplements'][0]
    assert si_name == 'Renamed - Supporting Information.pdf'
    new_key = (Path(result.folder.name) / si_name).as_posix()
    assert saved2.mapping_for(new_key)['entryId'] == first.entry.id
    assert saved2.mapping_for(old_key) is None
    assert (result.folder / si_name).is_file()
    assert saved2.get(first.entry.id).files.get('supplements') == [si_name]


def test_remove_attachment_keeps_parts_and_supplements():
    entry = _entry(title='Paper')
    entry.files['pdf'] = 'Paper.pdf'
    entry.add_attachment(Attachment(path='Paper.pdf', role='primary'))
    entry.add_attachment(Attachment(path='Paper Part II.pdf', role='part'))
    entry.add_attachment(Attachment(path='Paper - SI.pdf', role='supplement'))

    removed = entry.remove_attachment('Paper.pdf')

    assert [a.role for a in removed] == ['primary']
    assert 'pdf' not in entry.files
    assert entry.files['parts'] == ['Paper Part II.pdf']
    assert entry.files['supplements'] == ['Paper - SI.pdf']
    assert entry.primary_attachment is None

    entry.remove_attachment('Paper Part II.pdf')
    assert entry.files['parts'] == []
    assert entry.files['supplements'] == ['Paper - SI.pdf']


def test_part_marker_survives_archive_naming():
    from app.library.parts import parse_part

    parsed = parse_part('Optics Part II')
    assert parsed.order == 2
    assert parsed.display_suffix == ' Part II'
    renamed = 'Optics' + parsed.display_suffix
    again = parse_part(renamed)
    assert again is not None and again.order == 2

    assert parse_part('Optics 第十一卷').order == 11
    assert parse_part('Optics 第二十卷').order == 20
    assert parse_part('Optics Part 2').order == parsed.order


def test_attachment_path_only_preserves_role_and_mime():
    entry = _entry(title='Paper')
    entry.add_attachment(Attachment(path='main.pdf', role='primary', title='Main'))
    entry.attachments[0].content_type = 'application/x-custom'

    entry.add_attachment('main.pdf')

    attachment = entry.primary_attachment
    assert attachment is not None
    assert attachment.content_type == 'application/x-custom'

    entry.add_attachment({'path': 'main.pdf', 'role': 'supplement'})
    assert entry.attachments[0].role == 'supplement'
    assert entry.attachments[0].content_type == 'application/x-custom'

    entry.add_attachment({'path': 'main.pdf', 'content_type': 'text/html'})
    assert entry.attachments[0].content_type == 'text/html'


def test_rename_archived_entry_refuses_overwriting_foreign_pdf(tmp_path, monkeypatch):
    _enable(monkeypatch)
    from app.library.archive import rename_archived_entry
    from app.library.index import LibraryIndex

    root = tmp_path / 'project'
    root.mkdir()
    ProjectPaths.for_root(root).ensure()
    index = LibraryIndex(root)
    folder = root / 'Paper'
    _pdf(folder / 'old.pdf', 'MAIN')
    foreign = _pdf(folder / 'Paper.pdf', 'FOREIGN')
    entry = _entry(title='Paper', folder='Paper')
    entry.files['pdf'] = 'old.pdf'
    entry.add_attachment(Attachment(path='old.pdf', role='primary'))
    index.upsert(entry)

    with pytest.raises(FileExistsError):
        rename_archived_entry(root, entry, index=index)
    assert b'FOREIGN' in foreign.read_bytes()
    assert (folder / 'old.pdf').is_file()
    assert index.get(entry.id).files['pdf'] == 'old.pdf'
