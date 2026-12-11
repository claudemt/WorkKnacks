from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from app.core.config import Config, ConfigError
from app.core.progress import ProgressManager
from app.core.usage import UsageLedger
from app.core.workspace import (
    WORKSPACE_SCHEMA_VERSION,
    ProjectWorkspace,
    WorkspaceSchemaError,
)
from app.library.entry import LibraryEntry
from app.library.index import INDEX_VERSION, IndexSchemaError, LibraryIndex


@pytest.fixture
def env_guard():
    before = dict(os.environ)
    try:
        yield
    finally:
        for key in list(os.environ):
            if key not in before:
                os.environ.pop(key, None)
        for key, value in before.items():
            if os.environ.get(key) != value:
                os.environ[key] = value


def test_progress_two_instances_merge_without_losing_chunks(tmp_path):
    source_a = tmp_path / 'a.md'
    source_b = tmp_path / 'b.md'
    source_a.write_text('alpha', encoding='utf-8')
    source_b.write_text('beta', encoding='utf-8')
    state = tmp_path / 'state' / 'progress.json'

    first = ProgressManager(str(state))
    second = ProgressManager(str(state))
    first.set_chunk(str(source_a), 0, 'A0')
    second.set_chunk(str(source_b), 0, 'B0')
    first.flush()
    second.flush()

    reader = ProgressManager(str(state))
    assert reader.get_chunk(str(source_a), 0) == 'A0'
    assert reader.get_chunk(str(source_b), 0) == 'B0'
    assert reader.total_cached(str(source_a)) == 1


def test_progress_invalidate_removal_survives_other_instance_flush(tmp_path):
    source = tmp_path / 'doc.md'
    source.write_text('content', encoding='utf-8')
    state = tmp_path / 'progress.json'

    first = ProgressManager(str(state))
    second = ProgressManager(str(state))
    first.set_chunk(str(source), 0, 'x')
    first.flush()
    second.set_chunk(str(source), 1, 'y')
    second.flush()
    assert ProgressManager(str(state)).total_cached(str(source)) == 2

    first.invalidate(str(source))
    second.flush()
    fresh = ProgressManager(str(state))
    assert fresh.get_chunk(str(source), 0) is None
    assert fresh.get_chunk(str(source), 1) is None


def test_progress_threaded_workers_keep_all_chunks(tmp_path):
    sources = []
    for index in range(8):
        path = tmp_path / f'doc{index}.md'
        path.write_text(f'content-{index}', encoding='utf-8')
        sources.append(path)
    state = tmp_path / 'progress.json'
    errors: list[BaseException] = []

    def work(path: Path):
        try:
            manager = ProgressManager(str(state), save_every=100)
            for chunk in range(3):
                manager.set_chunk(str(path), chunk, f'{path.stem}-{chunk}')
            manager.flush()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(path,)) for path in sources]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    reader = ProgressManager(str(state))
    for path in sources:
        assert reader.total_cached(str(path)) == 3


def test_progress_corrupt_state_is_quarantined_not_dropped(tmp_path):
    state = tmp_path / 'progress.json'
    raw = b'{not valid json'
    state.write_bytes(raw)

    manager = ProgressManager(str(state))
    assert manager.load_error
    backups = list(tmp_path.glob('progress.json.corrupt-*'))
    assert backups and backups[0].read_bytes() == raw

    source = tmp_path / 'a.md'
    source.write_text('x', encoding='utf-8')
    manager.set_chunk(str(source), 0, 'A')
    manager.flush()
    assert ProgressManager(str(state)).get_chunk(str(source), 0) == 'A'


def test_usage_two_instances_accumulate_instead_of_overwrite(tmp_path):
    path = tmp_path / 'usage.json'
    first = UsageLedger(path)
    second = UsageLedger(path)

    first.record('deepl', 10)
    second.record('deepl', 15)

    assert UsageLedger(path).month_total('deepl') == 25
    assert first.month_total('deepl') == 25


def test_index_stale_instances_merge_new_entries(tmp_path):
    root = tmp_path / 'proj'
    root.mkdir()

    first = LibraryIndex(root)
    first.upsert(LibraryEntry(title='A', year=2020))
    second = LibraryIndex(root)

    first.upsert(LibraryEntry(title='B', year=2021))
    second.upsert(LibraryEntry(title='C', year=2022))

    titles = {entry.title for entry in LibraryIndex(root).entries()}
    assert {'A', 'B', 'C'} <= titles


def test_index_rename_template_change_merges_across_instances(tmp_path):
    root = tmp_path / 'proj'
    root.mkdir()

    first = LibraryIndex(root)
    first.upsert(LibraryEntry(title='A', year=2020))
    second = LibraryIndex(root)

    first.rename_template = '{title}'
    first.save()
    second.rename_template = '{year}-{title}'
    second.save()

    assert LibraryIndex(root).rename_template == '{year}-{title}'
    assert first.reload().rename_template == '{year}-{title}'


def test_index_corrupt_disk_quarantined_before_rebuild(tmp_path):
    from app.core.project_paths import ProjectPaths

    root = tmp_path / 'proj'
    root.mkdir()
    paths = ProjectPaths.for_root(root)
    paths.ensure()
    raw = b'{broken index'
    paths.index.write_bytes(raw)

    index = LibraryIndex(root)
    index.upsert(LibraryEntry(title='X', year=2020))

    backups = list(paths.backups.glob('index.corrupt-*.json'))
    assert backups and backups[0].read_bytes() == raw
    assert paths.index.with_suffix('.json.bak').read_bytes() == raw
    rebuilt = json.loads(paths.index.read_text(encoding='utf-8'))
    assert rebuilt['version'] == INDEX_VERSION
    assert {entry.title for entry in LibraryIndex(root).entries()} == {'X'}


def test_index_future_version_refused_without_overwrite(tmp_path):
    from app.core.project_paths import ProjectPaths

    root = tmp_path / 'proj'
    root.mkdir()
    paths = ProjectPaths.for_root(root)
    paths.ensure()
    raw = json.dumps({'version': 999, 'entries': {}, 'mappings': {}}).encode('utf-8')
    paths.index.write_bytes(raw)

    index = LibraryIndex(root)
    with pytest.raises(IndexSchemaError):
        index.upsert(LibraryEntry(title='X', year=2020))
    assert paths.index.read_bytes() == raw


def test_workspace_second_instance_sees_new_records(tmp_path):
    root = tmp_path / 'proj'
    (root / 'docs').mkdir(parents=True)
    source = root / 'docs' / 'a.md'
    source.write_text('doc', encoding='utf-8')

    first = ProjectWorkspace(root)
    first.ensure()
    second = ProjectWorkspace(root)
    assert second.category_status(source, 'translate') == '未处理'

    first.record_action(source, 'translate', 'running')
    assert second.category_status(source, 'translate') == '处理中'


@pytest.mark.parametrize(
    ('raw', 'reason'),
    [
        (b'{oops', 'corrupt'),
        (b'[]', 'corrupt'),
        (json.dumps({'version': 'x'}).encode('utf-8'), 'corrupt'),
        (json.dumps({'version': WORKSPACE_SCHEMA_VERSION + 1, 'files': {}}).encode('utf-8'), 'future'),
        (json.dumps({'version': WORKSPACE_SCHEMA_VERSION, 'files': []}).encode('utf-8'), 'corrupt'),
        (
            json.dumps(
                {'version': WORKSPACE_SCHEMA_VERSION, 'files': {'a.md': {'translate': {'status': 3}}}}
            ).encode('utf-8'),
            'corrupt',
        ),
    ],
)
def test_workspace_schema_errors_are_explicit_and_preserve_bytes(tmp_path, raw, reason):
    root = tmp_path / 'proj'
    state = root / '.workknacks' / 'state' / 'workspace.json'
    state.parent.mkdir(parents=True)
    state.write_bytes(raw)

    with pytest.raises(WorkspaceSchemaError) as info:
        ProjectWorkspace(root)

    assert info.value.reason == reason
    assert state.read_bytes() == raw
    if reason == 'corrupt':
        backups = list((root / '.workknacks' / 'backups').glob('workspace.corrupt-*.json'))
        assert backups and any(backup.read_bytes() == raw for backup in backups)


def test_workspace_write_refuses_corrupt_disk_state(tmp_path):
    root = tmp_path / 'proj'
    (root / 'docs').mkdir(parents=True)
    source = root / 'docs' / 'a.md'
    source.write_text('doc', encoding='utf-8')
    workspace = ProjectWorkspace(root)
    workspace.ensure()
    workspace.record_action(source, 'translate', 'running')

    raw = b'{corrupted after open'
    workspace.state_path.write_bytes(raw)
    with pytest.raises(WorkspaceSchemaError):
        workspace.record_action(source, 'translate', 'done')
    assert workspace.state_path.read_bytes() == raw


def test_workspace_legacy_state_migrates_once_with_backup(tmp_path):
    root = tmp_path / 'proj'
    docs = root / 'docs'
    docs.mkdir(parents=True)
    source = docs / 'a.md'
    source.write_text('doc', encoding='utf-8')
    state = root / '.workknacks' / 'state' / 'workspace.json'
    state.parent.mkdir(parents=True)
    legacy = {
        'version': 2,
        'files': {
            'docs/a.md': {
                'translate': {'status': 'error', 'outputs': [], 'message': 'x', 'updated_at': 't'}
            }
        },
        'project_path': str(root),
        'updated_at': 't',
    }
    state.write_text(json.dumps(legacy), encoding='utf-8')

    workspace = ProjectWorkspace(root)
    assert workspace.migrated_from == 2
    workspace.ensure()

    disk = json.loads(state.read_text(encoding='utf-8'))
    assert disk['version'] == WORKSPACE_SCHEMA_VERSION
    assert disk['files']['docs/a.md']['translate']['status'] == 'error'
    backups = list((root / '.workknacks' / 'backups').glob('workspace.v2-migrate-*.json'))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding='utf-8')) == legacy

    workspace.ensure()
    assert len(list((root / '.workknacks' / 'backups').glob('workspace.v2-migrate-*.json'))) == 1


def test_relative_output_always_resolves_against_workspace_root(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'docs').mkdir(parents=True)
    source = root / 'docs' / 'a.tex'
    source.write_text('source', encoding='utf-8')
    output_relative = 'derived/result.tex'

    elsewhere = tmp_path / 'elsewhere'
    (elsewhere / 'derived').mkdir(parents=True)
    (elsewhere / 'derived' / 'result.tex').write_text('cwd copy', encoding='utf-8')

    workspace = ProjectWorkspace(root)
    workspace.ensure()
    monkeypatch.chdir(elsewhere)

    expected = (root / 'derived' / 'result.tex').resolve()
    assert workspace.resolve_output(output_relative) == expected

    workspace.record_action(source, 'translate', 'done', outputs=[output_relative])
    assert workspace.category_status(source, 'translate') == '待更新'

    (root / 'derived').mkdir()
    expected.write_text('real output', encoding='utf-8')
    assert workspace.category_status(source, 'translate') == '已完成'
    documents = [path.resolve() for path in workspace.iter_documents()]
    assert source.resolve() in documents
    assert expected not in documents


def test_done_flag_invalidated_when_source_content_changes(tmp_path):
    root = tmp_path / 'proj'
    (root / 'docs').mkdir(parents=True)
    source = root / 'docs' / 'a.md'
    source.write_text('version one', encoding='utf-8')
    output = root / 'out.md'
    output.write_text('out', encoding='utf-8')

    workspace = ProjectWorkspace(root)
    workspace.ensure()
    workspace.record_action(source, 'translate', 'done', outputs=[str(output)])
    assert workspace.file_state(source)['translate']['source_hash']
    assert workspace.category_status(source, 'translate') == '已完成'

    stamp = time.time() + 60
    os.utime(source, (stamp, stamp))
    assert workspace.category_status(source, 'translate') == '已完成'

    source.write_text('version two', encoding='utf-8')
    assert workspace.category_status(source, 'translate') == '待更新'


def test_completed_work_uses_source_hash_captured_before_processing(tmp_path):
    source = tmp_path / 'source.md'
    source.write_text('old', encoding='utf-8')
    output = tmp_path / 'translated.md'
    output.write_text('translation of old', encoding='utf-8')
    workspace = ProjectWorkspace(tmp_path)
    workspace.ensure()
    source_hash = workspace.source_fingerprint(source)

    source.write_text('new', encoding='utf-8')
    workspace.record_action(source, 'translate', 'done', outputs=[str(output)], source_hash=source_hash)

    assert workspace.category_status(source, 'translate') == '待更新'
    assert workspace.file_state(source)['translate']['source_hash'] == source_hash
    assert output.read_text(encoding='utf-8') == 'translation of old'


def test_done_flag_missing_output_or_legacy_record_is_stale(tmp_path):
    root = tmp_path / 'proj'
    (root / 'docs').mkdir(parents=True)
    source = root / 'docs' / 'a.md'
    source.write_text('content', encoding='utf-8')
    output = root / 'out.md'
    output.write_text('out', encoding='utf-8')

    workspace = ProjectWorkspace(root)
    workspace.ensure()
    workspace.record_action(source, 'translate', 'done', outputs=[str(output)])
    assert workspace.category_status(source, 'translate') == '已完成'

    output.unlink()
    assert workspace.category_status(source, 'translate') == '待更新'

    output.write_text('out again', encoding='utf-8')
    disk = json.loads(workspace.state_path.read_text(encoding='utf-8'))
    disk['files']['docs/a.md']['translate'].pop('source_hash')
    disk['files']['docs/a.md']['translate'].pop('source_size', None)
    disk['files']['docs/a.md']['translate'].pop('source_mtime_ns', None)
    workspace.state_path.write_text(json.dumps(disk), encoding='utf-8')

    assert ProjectWorkspace(root).category_status(source, 'translate') == '待更新'


def test_net_failure_flag_is_thread_isolated():
    from app.library.fetch import MetadataFetcher

    fetcher = MetadataFetcher()
    fetcher._net_failed = False
    seen: list[bool] = []

    def worker():
        seen.append(fetcher._net_failed)
        fetcher._net_failed = True

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert seen == [False]
    assert fetcher._net_failed is False


def test_request_text_cache_hit_resets_network_failure(tmp_path):
    from app.library.fetch import MetadataFetcher

    fetcher = MetadataFetcher(cache_dir=tmp_path / 'cache')
    url = 'https://example.invalid/workknacks.xml'
    cache_file = fetcher._cache_path(url, '.xml')
    assert cache_file is not None
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text('<root/>', encoding='utf-8')

    fetcher._net_failed = True
    assert fetcher._request_text(url) == '<root/>'
    assert fetcher._net_failed is False


def test_offline_mode_skips_network_and_reports_attempts(tmp_path, monkeypatch):
    from app.library.fetch import MetadataFetcher

    monkeypatch.setenv('WORKKNACKS_OFFLINE', '1')
    pdf = tmp_path / 'paper.pdf'
    pdf.write_text(
        '%PDF-1.4\nDOI 10.1234/workknacks.offline\nTitle: Offline Paper\n',
        encoding='utf-8',
    )

    def forbidden(*args, **kwargs):
        raise AssertionError('offline mode must not perform network requests')

    monkeypatch.setattr(MetadataFetcher, '_request_text', forbidden)
    result = MetadataFetcher().fetch(pdf, allow_local_parse=True)

    assert result.attempts
    assert all('离线模式' in attempt.message for attempt in result.attempts)
    assert not any('must not' in attempt.message for attempt in result.attempts)


def test_require_network_blocks_offline_operations(monkeypatch):
    from app.core.netpolicy import NetworkDisabledError, require_network

    monkeypatch.setenv('WORKKNACKS_OFFLINE', '1')
    with pytest.raises(NetworkDisabledError):
        require_network('单元测试')


def test_offline_mode_from_config(monkeypatch):
    import app.core.config as config_module
    from app.core import netpolicy

    class FakeConfig:
        def get(self, key, default=''):
            return 'offline' if key == 'NETWORK_MODE' else default

    monkeypatch.delenv('WORKKNACKS_OFFLINE', raising=False)
    monkeypatch.setattr(config_module, 'config', FakeConfig())
    assert netpolicy.offline_enabled() is True


def test_offline_mode_blocks_deepl_before_network(monkeypatch):
    from app.core.netpolicy import NetworkDisabledError
    from app.providers.deepl import DeepLTranslateProvider

    monkeypatch.setenv('WORKKNACKS_OFFLINE', '1')
    provider = DeepLTranslateProvider()

    def forbidden():
        raise AssertionError('must not open network session in offline mode')

    monkeypatch.setattr(provider, '_get_session', forbidden)
    with pytest.raises(NetworkDisabledError):
        provider._translate('hello', 'zh-Hans', 'en')


class _FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self.text = body

    def json(self):
        return json.loads(self.text)


class _FakeSession:
    def __init__(self, response):
        self._response = response

    def post(self, *args, **kwargs):
        return self._response


def _deepl_with_response(response):
    from app.providers.deepl import DeepLTranslateProvider

    provider = DeepLTranslateProvider()
    provider._get_session = lambda: _FakeSession(response)
    return provider


@pytest.mark.parametrize(
    'body',
    [
        'not json',
        '[]',
        '{}',
        '{"translations": []}',
        '{"translations": ["x"]}',
        '{"translations": [{"text": "  "}]}',
    ],
)
def test_deepl_rejects_non_contract_responses(monkeypatch, body):
    from app.providers.deepl import DeepLContractError

    monkeypatch.delenv('WORKKNACKS_OFFLINE', raising=False)
    provider = _deepl_with_response(_FakeResponse(200, body))
    with pytest.raises(DeepLContractError):
        provider._translate('hello', 'zh-Hans', 'en')


def test_deepl_handles_rate_limit_and_valid_payload(monkeypatch):
    monkeypatch.delenv('WORKKNACKS_OFFLINE', raising=False)
    assert _deepl_with_response(_FakeResponse(429, ''))._translate(
        'hello', 'zh-Hans', 'en'
    ) is None
    assert _deepl_with_response(
        _FakeResponse(200, '{"translations": [{"text": "你好"}]}')
    )._translate('hello', 'zh-Hans', 'en') == '你好'

    with pytest.raises(RuntimeError):
        _deepl_with_response(_FakeResponse(500, 'boom'))._translate(
            'hello', 'zh-Hans', 'en'
        )


def test_deepl_request_uses_consistent_ios_profile(monkeypatch):
    monkeypatch.delenv('WORKKNACKS_OFFLINE', raising=False)
    from app.providers.deepl import DeepLTranslateProvider

    calls = []

    class CaptureSession:
        def post(self, url, json=None, headers=None, timeout=None):
            calls.append((url, json, headers))
            return _FakeResponse(200, '{"translations": [{"text": "ok"}]}')

    provider = DeepLTranslateProvider()
    provider._get_session = lambda: CaptureSession()
    provider._ios_app_version = '26.61'
    assert provider._translate('hello', 'zh-Hans', 'auto') == 'ok'
    assert provider._translate('hello', 'en', 'zh-Hans') == 'ok'

    url, body, headers = calls[0]
    assert url == 'https://oneshot-free.www.deepl.com/v1/translate'
    assert body['target_lang'] == 'zh-Hans'
    assert 'source_lang' not in body
    assert body['app_information']['app_version'] == '26.61'
    assert headers['User-Agent'].startswith('DeepL/26.61 ')
    assert headers['x-app-instance-id'] == body['app_information']['instance_id']

    _, body2, headers2 = calls[1]
    assert body2['target_lang'] == 'en-US'
    assert body2['source_lang'] == 'zh'
    assert headers2['x-app-instance-id'] == headers['x-app-instance-id']
    assert headers2['x-app-session-id'] == headers['x-app-session-id']


def test_deepl_app_version_lookup_caches_and_falls_back(monkeypatch):
    import app.providers.deepl as deepl_module

    for key, value in (
        ('version', ''), ('fetched_at', 0.0), ('attempted_at', 0.0),
    ):
        monkeypatch.setitem(deepl_module._VERSION_STATE, key, value)
    lookups = []
    monkeypatch.setattr(
        deepl_module,
        '_fetch_latest_ios_app_version',
        lambda: lookups.append('ok') or '27.01',
    )
    assert deepl_module._current_ios_app_version() == '27.01'
    assert deepl_module._current_ios_app_version() == '27.01'
    assert lookups == ['ok']

    for key, value in (
        ('version', ''), ('fetched_at', 0.0), ('attempted_at', 0.0),
    ):
        monkeypatch.setitem(deepl_module._VERSION_STATE, key, value)
    failures = []

    def fail():
        failures.append('fail')
        raise RuntimeError('offline')

    monkeypatch.setattr(deepl_module, '_fetch_latest_ios_app_version', fail)
    assert (
        deepl_module._current_ios_app_version()
        == deepl_module._FALLBACK_IOS_APP_VERSION
    )
    assert (
        deepl_module._current_ios_app_version()
        == deepl_module._FALLBACK_IOS_APP_VERSION
    )
    assert failures == ['fail']


def test_runtime_gitignore_created_and_merged(tmp_path):
    from app.core.project_paths import ProjectPaths

    root = tmp_path / 'proj'
    (root / '.workknacks').mkdir(parents=True)
    ignore = root / '.workknacks' / '.gitignore'
    ignore.write_text('custom/\nhistory/\n', encoding='utf-8')

    paths = ProjectPaths.for_root(root)
    paths.ensure()
    text = ignore.read_text(encoding='utf-8')
    assert 'custom/' in text
    for entry in ProjectPaths.RUNTIME_IGNORE_ENTRIES:
        assert text.count(entry) == 1, entry

    first_bytes = ignore.read_bytes()
    paths.ensure()
    assert ignore.read_bytes() == first_bytes


def test_runtime_gitignore_created_for_fresh_project(tmp_path):
    from app.core.project_paths import ProjectPaths

    root = tmp_path / 'fresh'
    paths = ProjectPaths.for_root(root)
    paths.ensure()
    text = (root / '.workknacks' / '.gitignore').read_text(encoding='utf-8')
    for entry in ProjectPaths.RUNTIME_IGNORE_ENTRIES:
        assert entry in text


def test_config_rejects_invalid_values_without_touching_disk(tmp_path, env_guard):
    config = Config(str(tmp_path))
    config.set('WK_VALID_KEY', 'old')
    before = config.env_path.read_bytes()

    for bad in ({'BAD KEY': 'x'}, {'WK_OK_KEY': 'line1\nline2'}, {'REALTIME_BACKUP': '2'}):
        with pytest.raises(ConfigError):
            config.set_many(bad)

    assert config.env_path.read_bytes() == before
    assert config.get('WK_VALID_KEY') == 'old'


def test_config_disk_failure_keeps_memory_and_environment(tmp_path, monkeypatch, env_guard):
    import app.core.config as config_module

    config = Config(str(tmp_path))
    config.set('WK_DISK_KEY', 'old')
    monkeypatch.delenv('WK_DISK_KEY', raising=False)

    def broken(*args, **kwargs):
        raise OSError('disk full')

    monkeypatch.setattr(config_module, 'atomic_write_text', broken)
    with pytest.raises(OSError):
        config.set('WK_DISK_KEY', 'new')

    assert config.get('WK_DISK_KEY') == 'old'
    assert 'WK_DISK_KEY' not in os.environ
    assert 'WK_DISK_KEY=old' in config.env_path.read_text(encoding='utf-8')


def test_config_instances_share_updates_and_explicit_env_wins(tmp_path, monkeypatch, env_guard):
    first = Config(str(tmp_path))
    second = Config(str(tmp_path))

    first.set('WK_SHARED_KEY', 'file-value')
    assert second.get('WK_SHARED_KEY') == 'file-value'

    monkeypatch.setenv('WK_SHARED_KEY', 'explicit')
    assert first.get('WK_SHARED_KEY') == 'explicit'

    monkeypatch.delenv('WK_SHARED_KEY', raising=False)
    assert second.get('WK_SHARED_KEY') == 'file-value'


def test_config_loader_skips_corrupt_lines(tmp_path, env_guard):
    env_file = tmp_path / 'config' / '.env.local'
    env_file.parent.mkdir(parents=True)
    env_file.write_text('BAD KEY=x\nWK_GOOD_KEY=1\nWK_BAD_KEY=bad\x01value\n', encoding='utf-8')

    config = Config(str(tmp_path))
    assert config.get('WK_GOOD_KEY') == '1'
    assert config.get('BAD KEY', '') == ''
    assert config.get('WK_BAD_KEY', '') == ''
