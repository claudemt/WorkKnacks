from __future__ import annotations

import json
import threading
import time
import urllib.request
import uuid

from app.core.netpolicy import require_network
from .base import TranslationProvider, ProviderMeta, ProviderRegistry


class DeepLContractError(RuntimeError):
    pass


_APP_STORE_LOOKUP_URL = (
    'https://itunes.apple.com/lookup?id=1552407475&country=us'
)
_APP_STORE_TRACK_ID = 1552407475
_APP_STORE_BUNDLE_ID = 'com.linguee.DeepLMobileTranslator'
_APP_STORE_SELLER = 'DeepL SE'
_APP_VERSION_TTL = 24 * 3600
_APP_VERSION_RETRY_BACKOFF = 15 * 60
_APP_VERSION_LOOKUP_TIMEOUT = 3
_FALLBACK_IOS_APP_VERSION = '26.61'
_IOS_OS_VERSION = '26.0'
_IOS_CFNETWORK_VERSION = '3826.600.41'
_IOS_DARWIN_VERSION = '25.0.0'
_DEFAULT_IOS_APP_BUILD = '5443737'
_IMPERSONATE_CANDIDATES = ('safari2601', 'safari260', 'safari18_0', 'safari180')

_TARGET_LANG_MAP = {
    'AR': 'ar', 'BG': 'bg', 'CS': 'cs', 'DA': 'da', 'DE': 'de',
    'DE-CH': 'de-CH', 'EL': 'el', 'EN-GB': 'en-GB', 'EN-US': 'en-US',
    'ES': 'es', 'ES-419': 'es-419', 'ET': 'et', 'FI': 'fi', 'FR': 'fr',
    'FR-CA': 'fr-CA', 'HE': 'he', 'HU': 'hu', 'ID': 'id', 'IT': 'it',
    'JA': 'ja', 'KO': 'ko', 'LT': 'lt', 'LV': 'lv', 'NB': 'nb',
    'NL': 'nl', 'PL': 'pl', 'PT-BR': 'pt-BR', 'PT-PT': 'pt-PT',
    'RO': 'ro', 'RU': 'ru', 'SK': 'sk', 'SL': 'sl', 'SV': 'sv',
    'TR': 'tr', 'UK': 'uk', 'VI': 'vi', 'ZH': 'zh-Hans',
    'ZH-HANS': 'zh-Hans', 'ZH-HANT': 'zh-Hant',
    'EN': 'en-US', 'PT': 'pt-BR',
}
_SOURCE_LANG_MAP = dict(_TARGET_LANG_MAP)
_SOURCE_LANG_MAP.update({
    'EN': 'en', 'PT': 'pt',
    'ZH': 'zh', 'ZH-HANS': 'zh', 'ZH-HANT': 'zh',
})

_VERSION_LOCK = threading.Lock()
_VERSION_STATE = {'version': '', 'fetched_at': 0.0, 'attempted_at': 0.0}


def _is_valid_app_version(version: str) -> bool:
    parts = str(version or '').split('.')
    return (
        2 <= len(parts) <= 4
        and all(part.isdigit() for part in parts)
    )


def _fetch_latest_ios_app_version() -> str:
    request = urllib.request.Request(
        _APP_STORE_LOOKUP_URL,
        headers={'User-Agent': 'WorkKnacks/1.0'},
    )
    with urllib.request.urlopen(
        request, timeout=_APP_VERSION_LOOKUP_TIMEOUT
    ) as response:
        if response.status != 200:
            raise RuntimeError(f'App Store lookup HTTP {response.status}')
        payload = json.loads(response.read(1 << 20).decode('utf-8'))
    results = payload.get('results') if isinstance(payload, dict) else None
    if not isinstance(results, list) or len(results) != 1:
        raise RuntimeError('App Store lookup returned unexpected results')
    result = results[0] if isinstance(results[0], dict) else {}
    if (
        result.get('trackId') != _APP_STORE_TRACK_ID
        or result.get('bundleId') != _APP_STORE_BUNDLE_ID
        or result.get('artistName') != _APP_STORE_SELLER
    ):
        raise RuntimeError('App Store lookup returned a different app')
    version = str(result.get('version') or '')
    if not _is_valid_app_version(version):
        raise RuntimeError(f'App Store lookup returned implausible version {version!r}')
    return version


def _current_ios_app_version() -> str:
    now = time.monotonic()
    with _VERSION_LOCK:
        version = _VERSION_STATE['version']
        if (
            version
            and now - _VERSION_STATE['fetched_at'] < _APP_VERSION_TTL
        ):
            return version
        attempted_at = _VERSION_STATE['attempted_at']
        if attempted_at and now - attempted_at < _APP_VERSION_RETRY_BACKOFF:
            return version or _FALLBACK_IOS_APP_VERSION
        _VERSION_STATE['attempted_at'] = now
        try:
            resolved = _fetch_latest_ios_app_version()
        except Exception:
            return version or _FALLBACK_IOS_APP_VERSION
        _VERSION_STATE['version'] = resolved
        _VERSION_STATE['fetched_at'] = now
        return resolved


def _normalize_target_lang(code: str) -> str:
    raw = str(code or '').strip()
    if not raw or raw.lower() == 'auto':
        return 'zh-Hans'
    return _TARGET_LANG_MAP.get(raw.upper(), raw)


def _normalize_source_lang(code: str) -> str | None:
    raw = str(code or '').strip()
    if not raw or raw.lower() == 'auto':
        return None
    return _SOURCE_LANG_MAP.get(raw.upper(), raw)


class DeepLTranslateProvider(TranslationProvider):
    meta = ProviderMeta(
        provider_id='deepl_oneshot',
        name='DeepL',
        category='translate',
        description='免密钥；使用 DeepL 移动端非公开端点，响应按严格契约校验',
        max_chunk_chars=1350,
        max_chunks_per_sec=1.0,
        requires_auth=False,
        required_keys=[],
        supported_formats=['.txt', '.md', '.markdown', '.tex'],
    )

    def __init__(self):
        super().__init__()
        self._session = None
        self._ios_app_version = ''
        self._instance_id = str(uuid.uuid4())
        self._session_id = str(uuid.uuid4())

    def _get_session(self):
        if self._session is None:
            from curl_cffi import requests as creq
            session = None
            last_error = None
            for impersonate in _IMPERSONATE_CANDIDATES:
                try:
                    session = creq.Session(impersonate=impersonate)
                    break
                except Exception as exc:
                    last_error = exc
            if session is None:
                raise RuntimeError(
                    f'当前 curl_cffi 不支持可用的 Safari 指纹: {last_error}'
                )
            session.get('https://www.deepl.com/translator', timeout=8)
            self._session = session
        self._ios_app_version = _current_ios_app_version()
        return self._session

    def validate_auth(self) -> tuple[bool, str]:
        try:
            from curl_cffi import requests as creq
            if not hasattr(creq, 'Session'):
                raise ImportError('curl_cffi.requests 缺少 Session')
            return True, 'curl_cffi 可用（未验证端点，请用「检测接口」确认连通性）'
        except ImportError:
            return False, '需要安装 curl_cffi: pip install curl_cffi'

    def check_connectivity(self) -> tuple[bool, str]:
        ok, msg = self.validate_auth()
        if not ok:
            return False, msg
        try:
            out = self._translate('connectivity test', 'zh-Hans', 'en')
            if out is None:
                return False, '触发限流（HTTP 429），请稍后重试'
            if not out or not out.strip():
                return False, 'API 返回为空'
            return True, f'连通正常（返回：{out[:40]}）'
        except Exception as exc:
            return False, f'连接失败：{exc}'

    def _translate(self, text: str, target_lang: str = 'zh-Hans',
                   source_lang: str = 'en') -> str:

        require_network('DeepL 翻译')
        session = self._get_session()
        app_version = self._ios_app_version or _FALLBACK_IOS_APP_VERSION
        app_build = self.config.get('DEEPL_IOS_APP_BUILD', _DEFAULT_IOS_APP_BUILD)
        target = _normalize_target_lang(target_lang)
        source = _normalize_source_lang(source_lang)

        body = {
            'text': [text],
            'target_lang': target,
        }
        if source:
            body['source_lang'] = source
        body['usage_type'] = 'translate'
        body['app_information'] = {
            'os': 'iOS',
            'os_version': _IOS_OS_VERSION,
            'app_version': app_version,
            'app_build': str(app_build or _DEFAULT_IOS_APP_BUILD),
            'instance_id': self._instance_id,
        }
        headers = {
            'Content-Type': 'application/json',
            'Authorization': 'None',
            'x-app-os-version': _IOS_OS_VERSION,
            'x-app-instance-id': self._instance_id,
            'x-app-session-id': self._session_id,
            'User-Agent': (
                f'DeepL/{app_version} CFNetwork/{_IOS_CFNETWORK_VERSION} '
                f'Darwin/{_IOS_DARWIN_VERSION}'
            ),
            'Accept': '*/*',
            'Accept-Encoding': 'gzip, deflate, br',
            'Accept-Language': 'en-US,en;q=0.9',
        }

        resp = session.post(
            'https://oneshot-free.www.deepl.com/v1/translate',
            json=body, headers=headers, timeout=30
        )

        if resp.status_code == 429:
            return None

        if resp.status_code != 200:
            raise RuntimeError(f'DeepL HTTP {resp.status_code}: {resp.text[:200]}')

        try:
            data = resp.json()
        except ValueError as exc:
            raise DeepLContractError(f'DeepL 响应不是合法 JSON: {resp.text[:200]}') from exc
        if not isinstance(data, dict):
            raise DeepLContractError(f'DeepL 响应顶层不是对象: {resp.text[:200]}')
        translations = data.get('translations')
        if not isinstance(translations, list) or not translations:
            raise DeepLContractError(f'DeepL 响应缺少 translations: {resp.text[:200]}')
        first = translations[0]
        if not isinstance(first, dict):
            raise DeepLContractError(f'DeepL translations[0] 不是对象: {resp.text[:200]}')
        translated = first.get('text')
        if not isinstance(translated, str) or not translated.strip():
            raise DeepLContractError(f'DeepL 返回空译文: {resp.text[:200]}')
        return translated


ProviderRegistry.register(DeepLTranslateProvider)
