import hashlib
import json
import os
import tempfile
import time

from .progress import ProgressManager
from .tokenizer import GLOSSARY
from .chunker import TextChunker
from .academic_translation import AcademicLatexPlan, AcademicMarkdownPlan, translate_segment_preserving_tokens

MD_FORMATS = ('.md', '.markdown')
PLAN_VERSION = 'v2'
_GLOSSARY_VERSION = hashlib.sha256(
    json.dumps(GLOSSARY, ensure_ascii=False, sort_keys=True).encode('utf-8')
).hexdigest()[:8]
_TRANSIENT_HINTS = (
    '429', 'rate limit', 'too many requests', 'timeout', 'timed out',
    'temporarily', 'connection', 'network', 'unreachable', 'bad gateway',
    'service unavailable', 'gateway timeout',
)


def translate_file(file_path: str, provider, target_lang: str = 'zh-Hans',
                   source_lang: str = 'en', output_path: str = None,
                   resume: bool = True, progress_cb=None, cancel_flag=None,
                   progress_path: str = None, usage_cb=None) -> str:

    raw = _read_source_bytes(file_path)
    try:
        content = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError(f'源文件不是可解码的 UTF-8 文本：{file_path}') from exc

    if output_path is None:
        base, ext = os.path.splitext(file_path)
        output_path = f'{base}-翻译{ext}'
    _reject_output_conflict(file_path, output_path)

    suffix = os.path.splitext(file_path)[1].lower()
    max_chars = _chunk_limit(provider)
    provider_fp = _provider_fingerprint(provider)
    progress_namespace = (
        f'translation:{PLAN_VERSION}:{suffix}:{provider_fp}:{source_lang}:{target_lang}'
        f':{_GLOSSARY_VERSION}:{max_chars}'
    )
    progress = ProgressManager(progress_path, namespace=progress_namespace) if resume else None
    if progress is not None:
        progress.bind_snapshot(file_path, raw)

    try:
        if suffix == '.tex':
            result = _translate_academic_latex(
                file_path, content, provider, target_lang, source_lang, progress,
                progress_cb, cancel_flag, usage_cb, max_chars)
        elif suffix in MD_FORMATS:
            result = _translate_academic_markdown(
                file_path, content, provider, target_lang, source_lang, progress,
                progress_cb, cancel_flag, usage_cb, max_chars)
        else:
            result = _translate_plain(
                file_path, content, provider, target_lang, source_lang,
                progress, progress_cb, cancel_flag, usage_cb, max_chars)
    finally:
        if progress:
            progress.flush()

    _assert_source_unchanged(file_path, raw)
    _atomic_write(output_path, result)

    if progress:
        progress.invalidate(file_path)
    return output_path


def _read_source_bytes(file_path: str) -> bytes:
    try:
        with open(file_path, 'rb') as handle:
            return handle.read()
    except FileNotFoundError as exc:
        raise FileNotFoundError(f'找不到翻译源文件：{file_path}') from exc


def _reject_output_conflict(input_path: str, output_path: str) -> None:
    out = os.path.abspath(str(output_path))
    if os.path.isdir(out):
        raise ValueError(f'翻译输出路径是目录，拒绝写入：{output_path}')
    in_real = os.path.normcase(os.path.realpath(str(input_path)))
    out_real = os.path.normcase(os.path.realpath(out))
    if in_real == out_real:
        raise ValueError(f'翻译输出路径与输入文件相同，拒绝覆盖原始文献：{output_path}')
    if os.path.exists(out) and os.path.exists(input_path):
        try:
            if os.path.samefile(input_path, out):
                raise ValueError(f'翻译输出与输入指向同一文件（硬链接/符号链接），拒绝覆盖：{output_path}')
        except OSError:
            pass


def _assert_source_unchanged(file_path: str, raw: bytes) -> None:
    current = _read_source_bytes(file_path)
    if hashlib.sha256(current).digest() != hashlib.sha256(raw).digest():
        raise RuntimeError(
            '源文件在翻译过程中被修改，已放弃提交本次译文（旧译文保持原样）；请重新开始翻译。'
        )


def _atomic_write(output_path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(output_path)) or '.'
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        prefix=f'.{os.path.basename(output_path)}.tmp-', dir=directory,
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, output_path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _chunk_limit(provider) -> int:
    value = getattr(getattr(provider, 'meta', None), 'max_chunk_chars', 0) or 1350
    try:
        value = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'翻译服务的分块上限不是整数：{value!r}') from exc
    if value <= 0:
        raise ValueError(f'翻译服务的分块上限必须为正整数：{value!r}')
    return value


def _provider_fingerprint(provider) -> str:
    meta = getattr(provider, 'meta', None)
    provider_id = getattr(meta, 'provider_id', provider.__class__.__name__)
    return f'{provider_id}:{getattr(meta, "max_chunk_chars", 0) or 0}'


def _make_request(provider, target_lang, source_lang, cancel_flag, usage_cb):
    def request(text: str) -> str:
        translated = _call_with_retry(
            provider, text, target_lang, source_lang, cancel_flag=cancel_flag,
        )
        if usage_cb:
            usage_cb(len(text))
        _pace(provider, cancel_flag)
        return translated
    return request


def _translate_academic_latex(file_path: str, content: str, provider, target_lang,
                              source_lang, progress, progress_cb, cancel_flag,
                              usage_cb, max_chars) -> str:

    plan = AcademicLatexPlan.build(content, max_chars=max_chars)
    units = plan.translatable_segments
    total = len(units)
    translated_units: list[str] = []
    request = _make_request(provider, target_lang, source_lang, cancel_flag, usage_cb)
    for i, segment in enumerate(units):
        if cancel_flag and cancel_flag():
            raise InterruptedError('用户取消')
        cached = progress.get_chunk(file_path, i) if progress else None
        if cached is not None:
            translated = cached
        else:
            translated = translate_segment_preserving_tokens(segment, request)
            if progress:
                progress.set_chunk(file_path, i, translated)
        translated_units.append(_apply_glossary(translated, target_lang))
        if progress_cb:
            progress_cb(i + 1, total, f'学术段落 {i + 1}/{total}')
    return plan.render(translated_units)


def _translate_academic_markdown(file_path: str, content: str, provider, target_lang,
                                 source_lang, progress, progress_cb, cancel_flag,
                                 usage_cb, max_chars) -> str:

    plan = AcademicMarkdownPlan.build(content, max_chars=max_chars)
    units = plan.translatable_segments
    total = len(units)
    translated_units: list[str] = []
    request = _make_request(provider, target_lang, source_lang, cancel_flag, usage_cb)

    for i, segment in enumerate(units):
        if cancel_flag and cancel_flag():
            raise InterruptedError('用户取消')
        cached = progress.get_chunk(file_path, i) if progress else None
        if cached is not None:
            translated = cached
        else:
            translated = translate_segment_preserving_tokens(segment, request)
            if progress:
                progress.set_chunk(file_path, i, translated)
        translated_units.append(_apply_glossary(translated, target_lang))
        if progress_cb:
            progress_cb(i + 1, total, f'学术段落 {i + 1}/{total}')

    return plan.render(translated_units)


def _translate_plain(file_path: str, content: str, provider, target_lang,
                     source_lang, progress, progress_cb, cancel_flag,
                     usage_cb, max_chars) -> str:

    chunker = TextChunker(max_chars)
    chunks = chunker.chunk(content)
    total = len(chunks)
    results = []
    request = _make_request(provider, target_lang, source_lang, cancel_flag, usage_cb)

    for i, ch in enumerate(chunks):
        if cancel_flag and cancel_flag():
            raise InterruptedError('用户取消')
        cached = progress.get_chunk(file_path, i) if progress else None
        if cached is not None:
            results.append(cached)
        else:
            translated = request(ch)
            results.append(translated)
            if progress:
                progress.set_chunk(file_path, i, translated)
        if progress_cb:
            progress_cb(i + 1, total, f'块 {i + 1}/{total}')

    return _apply_glossary('\n\n'.join(results), target_lang)


def _apply_glossary(text: str, target_lang: str) -> str:
    if not str(target_lang or '').lower().startswith('zh'):
        return text
    for a, b in GLOSSARY:
        text = text.replace(a, b)
    return text


def estimate_job(file_path: str, provider) -> dict:


    with open(file_path, encoding='utf-8') as f:
        content = f.read()

    suffix = os.path.splitext(file_path)[1].lower()
    max_chars = _chunk_limit(provider)
    if suffix == '.tex':
        plan = AcademicLatexPlan.build(content, max_chars=max_chars)
        chunks = plan.translatable_segments
        chars = sum(segment.chars for segment in chunks)
    elif suffix in MD_FORMATS:
        plan = AcademicMarkdownPlan.build(content, max_chars=max_chars)
        chunks = plan.translatable_segments
        chars = sum(segment.chars for segment in chunks)
    else:
        plain = TextChunker(max_chars).chunk(content)
        chunks = [{'pieces': [(i, ch)]} for i, ch in enumerate(plain)]
        chars = sum(len(ch) for ch in plain)

    rps = provider.meta.max_chunks_per_sec or 1.0
    return {
        'chunks': len(chunks),
        'chars': chars,
        'seconds': len(chunks) / rps,
    }


def _is_transient_error(exc: Exception) -> bool:
    if isinstance(exc, InterruptedError):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    status = getattr(exc, 'status_code', None)
    if status is None:
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None)
    if isinstance(status, int):
        return status == 429 or status >= 500
    if isinstance(exc, OSError):
        return True
    text = f'{type(exc).__name__}: {exc}'.casefold()
    return any(hint in text for hint in _TRANSIENT_HINTS)


def _sleep_cancellable(seconds: float, cancel_flag) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 0:
        if cancel_flag and cancel_flag():
            raise InterruptedError('用户取消')
        step = min(0.2, remaining)
        time.sleep(step)
        remaining -= step


def _call_with_retry(provider, text: str, target_lang: str,
                     source_lang: str = 'en', max_retries: int = 5,
                     cooldown_base: float = 60.0, cancel_flag=None):

    cooldown = cooldown_base
    last_error = None
    for attempt in range(max_retries):
        if cancel_flag and cancel_flag():
            raise InterruptedError('用户取消')
        try:
            translated = provider._translate(text, target_lang, source_lang)
        except InterruptedError:
            raise
        except Exception as exc:
            if not _is_transient_error(exc):
                raise
            translated = None
            last_error = exc

        if translated is not None:
            return translated
        if attempt == max_retries - 1:
            break
        _sleep_cancellable(cooldown, cancel_flag)
        cooldown = min(cooldown * 1.4, 15 * 60)

    detail = f'（最后一次错误：{last_error}）' if last_error else ''
    raise RuntimeError(f'翻译服务连续限流或暂时不可用，已放弃本次重试{detail}')


def _pace(provider, cancel_flag=None):
    rps = provider.meta.max_chunks_per_sec or 1.0
    if rps > 0:
        _sleep_cancellable(1.0 / rps, cancel_flag)
