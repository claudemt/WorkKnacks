from __future__ import annotations

import gzip
import io
import os
import re
import shutil
import tarfile
import tempfile
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from .artifacts import write_parse_manifest

EPRINT_URL = 'https://export.arxiv.org/e-print/{id}'
API_QUERY_URL = 'https://export.arxiv.org/api/query'
USER_AGENT = 'WorkKnacks/3.0'
_MAIN_TEX = 'main.tex'

MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024
MAX_GZIP_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 2000
MAX_ARCHIVE_DEPTH = 32
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
_MAX_MEMBER_NAME = 512
_INVALID_NAME_CHARS = set('<>:"|?*')
_RESERVED_NAMES = {
    'con', 'prn', 'aux', 'nul',
    *(f'com{i}' for i in range(1, 10)),
    *(f'lpt{i}' for i in range(1, 10)),
}


class UnsafeArchiveError(RuntimeError):
    pass


def _member_parts(member: tarfile.TarInfo) -> list[str]:
    name = member.name or ''
    if not name or '\x00' in name or len(name) > _MAX_MEMBER_NAME:
        raise UnsafeArchiveError('归档包含非法成员名。')
    if '\\' in name:
        raise UnsafeArchiveError(f'归档成员包含反斜杠路径，已拒绝：{name!r}')
    if name.startswith('/') or (len(name) > 1 and name[1] == ':'):
        raise UnsafeArchiveError(f'归档成员使用绝对路径，已拒绝：{name!r}')
    parts: list[str] = []
    for part in name.split('/'):
        if part in ('', '.'):
            continue
        if part == '..':
            raise UnsafeArchiveError(f'归档成员试图跳出目标目录：{name!r}')
        if part.casefold() in _RESERVED_NAMES or set(part) & _INVALID_NAME_CHARS:
            raise UnsafeArchiveError(f'归档成员使用非法文件名：{name!r}')
        parts.append(part)
    return parts


def _safe_extract(archive: tarfile.TarFile, destination: Path) -> None:
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    seen: set[str] = set()
    total = 0
    count = 0
    for member in archive:
        count += 1
        if count > MAX_ARCHIVE_MEMBERS:
            raise UnsafeArchiveError(f'归档成员数超过安全上限（{MAX_ARCHIVE_MEMBERS} 个）。')
        if member.issym() or member.islnk():
            raise UnsafeArchiveError(f'归档包含链接成员，已拒绝：{member.name!r}')
        if not (member.isfile() or member.isdir()):
            raise UnsafeArchiveError(f'归档包含特殊文件，已拒绝：{member.name!r}')
        parts = _member_parts(member)
        if len(parts) > MAX_ARCHIVE_DEPTH:
            raise UnsafeArchiveError(f'归档目录层级超过安全上限（{MAX_ARCHIVE_DEPTH}）。')
        if member.isdir():
            if not parts:
                continue
            target = destination.joinpath(*parts)
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise UnsafeArchiveError(f'归档目录写入失败：{member.name!r}（{exc}）') from exc
            continue
        if not parts:
            raise UnsafeArchiveError(f'归档包含非法文件成员：{member.name!r}')
        key = '/'.join(part.casefold() for part in parts)
        if key in seen:
            raise UnsafeArchiveError(f'归档包含重复成员：{member.name!r}')
        seen.add(key)
        if member.size < 0 or member.size > MAX_MEMBER_BYTES:
            raise UnsafeArchiveError(f'归档成员超过单文件安全上限：{member.name!r}')
        target = destination.joinpath(*parts)
        resolved_parent = target.parent.resolve()
        if resolved_parent != root and root not in resolved_parent.parents:
            raise UnsafeArchiveError(f'归档成员路径越界：{member.name!r}')
        source = archive.extractfile(member)
        if source is None:
            raise UnsafeArchiveError(f'无法读取归档成员：{member.name!r}')
        written = 0
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with source, target.open('wb') as out:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    total += len(chunk)
                    if written > MAX_MEMBER_BYTES:
                        raise UnsafeArchiveError(f'归档成员解压超过单文件安全上限：{member.name!r}')
                    if total > MAX_TOTAL_BYTES:
                        raise UnsafeArchiveError(f'归档解压总量超过安全上限（{MAX_TOTAL_BYTES} 字节）。')
                    out.write(chunk)
        except OSError as exc:
            raise UnsafeArchiveError(f'归档成员写入失败：{member.name!r}（{exc}）') from exc


def _looks_like_container(data: bytes) -> bool:
    if data[:2] == b'\x1f\x8b':
        return True
    if len(data) >= 262 and data[257:262] == b'ustar':
        return True
    return False


def _is_pdf_source(data: bytes) -> bool:
    return data[:4] == b'%PDF'


def _is_binary(data: bytes) -> bool:
    if not data:
        return True
    head = data[:4096]
    if data[:4] in (b'%PDF', b'\x89PNG', b'PK\x03\x04'):
        return True
    if b'\x00' in head:
        return True
    return False


def _is_pdf_or_binary(data: bytes) -> bool:
    if _looks_like_container(data):
        return False
    return _is_binary(data)


def _write_plain_source(data: bytes, extract_dir: Path) -> None:


    if _looks_like_container(data) or _is_pdf_or_binary(data):
        return
    (extract_dir / _MAIN_TEX).write_bytes(data)


def _reset_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def _gunzip_limited(data: bytes, *, limit: int | None = None) -> bytes:
    cap = MAX_GZIP_BYTES if limit is None else limit
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
        content = handle.read(cap + 1)
    if len(content) > cap:
        raise UnsafeArchiveError(f'gzip 解压超过安全上限（{cap} 字节），已按压缩炸弹中止。')
    return content


def _extract_archive(data: bytes, extract_dir: Path) -> None:
    extract_dir = Path(extract_dir)
    try:
        extract_dir.mkdir(parents=True, exist_ok=True)
        _extract_archive_attempts(data, extract_dir)
    except BaseException:
        shutil.rmtree(extract_dir, ignore_errors=True)
        raise


def _extract_archive_attempts(data: bytes, extract_dir: Path) -> None:
    _reset_dir(extract_dir)
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as archive:
            _safe_extract(archive, extract_dir)
            return
    except (tarfile.TarError, EOFError):
        pass

    _reset_dir(extract_dir)
    if data[:2] == b'\x1f\x8b':
        try:
            content = _gunzip_limited(data)
        except (OSError, EOFError):
            return
        try:
            with tarfile.open(fileobj=io.BytesIO(content), mode='r:*') as archive:
                _safe_extract(archive, extract_dir)
                return
        except (tarfile.TarError, EOFError):
            pass
        _reset_dir(extract_dir)
        _write_plain_source(content, extract_dir)
        return

    _write_plain_source(data, extract_dir)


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


def _has_documentclass(path: Path) -> bool:
    try:
        with path.open('rb') as fh:
            head = fh.read(4096)
    except OSError:
        return False
    return b'\\documentclass' in head


def _is_text_latex(path: Path) -> bool:
    try:
        with path.open('rb') as fh:
            head = fh.read(2048)
    except OSError:
        return False
    if not head:
        return False
    if head[:4] == b'%PDF' or b'\x00' in head:
        return False
    return True


def _find_main_tex(root: Path) -> Path | None:
    tex_files = [
        p for p in root.rglob('*.tex')
        if p.is_file() and not p.name.startswith('.') and _is_text_latex(p)
    ]
    if not tex_files:
        return None
    documents = [p for p in tex_files if _has_documentclass(p)]
    pool = documents or tex_files

    def score(path: Path) -> tuple[int, int]:
        depth = len(path.relative_to(root).parts)
        return (depth, -path.stat().st_size)

    return min(pool, key=score)


_STOPWORDS = {
    'the', 'a', 'an', 'and', 'or', 'of', 'to', 'in', 'for', 'on', 'with',
    'by', 'at', 'from', 'as', 'is', 'are', 'via', 'into', 'using', 'between',
    'its', 'their', 'his', 'her', 'this', 'that', 'these', 'those', 'we',
}


def _title_tokens(title: str) -> list[str]:
    words = re.findall(r'[A-Za-z][A-Za-z0-9]{1,}', str(title or ''))
    return [w.casefold() for w in words if len(w) >= 3 and w.casefold() not in _STOPWORDS]


def _title_similarity(left: str, right: str) -> float:
    a = set(_title_tokens(left))
    b = set(_title_tokens(right))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _family(name: str) -> str:
    name = re.sub(r'[^A-Za-z]+', ' ', str(name)).strip()
    return name.split()[-1].casefold() if name else ''


def _author_overlap(query_names, meta_names) -> int:
    q = {_family(n) for n in (query_names or []) if _family(n)}
    m = {_family(n) for n in (meta_names or []) if _family(n)}
    return len(q & m)


def _parse_arxiv_ident(value: str) -> tuple[str, str]:
    ident = str(value or '').strip()
    match = re.search(r'/abs/(.+?)/?$', ident)
    raw = match.group(1) if match else ident.rsplit('/', 1)[-1]
    version = ''
    vm = re.search(r'(v\d+)$', raw, flags=re.I)
    if vm:
        version = vm.group(1).lower()
        raw = raw[:vm.start()]
    return raw.strip('/'), version


def _entry_meta(entry, ns: dict) -> dict:
    ident = entry.findtext('atom:id', default='', namespaces=ns) or ''
    arxiv_id, version = _parse_arxiv_ident(ident)
    title = ' '.join((entry.findtext('atom:title', default='', namespaces=ns) or '').split())
    authors = []
    for author in entry.findall('atom:author', ns):
        name = ' '.join((author.findtext('atom:name', default='', namespaces=ns) or '').split())
        if name:
            authors.append(name)
    published = entry.findtext('atom:published', default='', namespaces=ns) or ''
    match = re.search(r'(\d{4})', published)
    return {
        'id': arxiv_id,
        'version': version,
        'title': title,
        'authors': authors,
        'year': int(match.group(1)) if match else 0,
    }


def _search_arxiv(query: str, *, timeout: int, max_results: int = 5) -> list[dict]:
    params = urllib.parse.urlencode({'search_query': query, 'start': 0, 'max_results': max_results})
    url = API_QUERY_URL + '?' + params
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            xml_text = response.read().decode('utf-8', errors='replace')
    except Exception:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    ns = {'atom': 'http://www.w3.org/2005/Atom'}
    return [_entry_meta(e, ns) for e in root.findall('atom:entry', ns)]


def _year_compatible(meta_year, query_year) -> bool:
    try:
        left = int(meta_year or 0)
        right = int(query_year or 0)
    except (TypeError, ValueError):
        return True
    if not left or not right:
        return True
    return abs(left - right) <= 2


def _verify_candidate(meta: dict, title: str, authors=None, year=None) -> bool:
    sim = _title_similarity(meta['title'], title)
    if sim < 0.5:
        return False
    if authors:
        if _author_overlap(authors, meta['authors']) < 1:
            return False
        if sim < 0.6:
            return False
    elif sim < 0.9:
        return False
    return _year_compatible(meta.get('year'), year)


def _candidate_rank(meta: dict, title: str, authors=None, year=None) -> tuple[float, int, int]:
    sim = _title_similarity(meta['title'], title)
    overlap = _author_overlap(authors, meta['authors']) if authors else 0
    year_hit = 0
    try:
        if meta.get('year') and year and int(meta['year']) == int(year):
            year_hit = 1
    except (TypeError, ValueError):
        year_hit = 0
    return (sim, overlap, year_hit)


def arxiv_id_for_title(
    title: str,
    *,
    authors: list[str] | None = None,
    year: int | None = None,
    timeout: int = 30,
) -> str:
    query = str(title or '').strip()
    if not query:
        return ''

    def _best(metas: list[dict]) -> str:
        best: tuple[tuple[float, int, int], dict] | None = None
        for meta in metas:
            if not _verify_candidate(meta, query, authors, year):
                continue
            rank = _candidate_rank(meta, query, authors, year)
            if best is None or rank > best[0]:
                best = (rank, meta)
        if best is None:
            return ''
        return str(best[1].get('id') or '') + str(best[1].get('version') or '')

    found = _best(_search_arxiv(f'ti:"{query}"', timeout=timeout))
    if found:
        return found

    terms = sorted(_title_tokens(query), key=len, reverse=True)[:4]
    if len(terms) >= 3:
        keyword_query = ' AND '.join(f'all:{term}' for term in terms)
        found = _best(_search_arxiv(keyword_query, timeout=timeout))
        if found:
            return found

    return ''


def _download(
    arxiv_id: str,
    destination: Path,
    *,
    timeout: int,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> Path:
    url = EPRINT_URL.format(id=arxiv_id.strip())
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    chunks: list[bytes] = []
    size = 0
    with urllib.request.urlopen(request, timeout=timeout) as response:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                raise RuntimeError(
                    f'arXiv 源码下载超过安全上限（{max_bytes // (1024 * 1024)} MB），已中止。'
                )
            chunks.append(chunk)
    destination.write_bytes(b''.join(chunks))
    return destination


def fetch_arxiv_source(
    arxiv_id: str,
    parse_dir: str | Path,
    *,
    timeout: int = 60,
    status: Callable[[str], None] | None = None,
    source_path: str | Path | None = None,
) -> Path | None:
    target = Path(parse_dir).expanduser().resolve()
    paper_id = str(arxiv_id or '').strip().rstrip('/')
    if not paper_id:
        return None
    if status:
        status(f'arXiv 编号：{paper_id}；正在从 arXiv 下载 TeX 源码…')

    with tempfile.TemporaryDirectory(prefix='workknacks-arxiv-') as temp_name:
        temp_root = Path(temp_name)
        try:
            archive = _download(paper_id, temp_root / 'source', timeout=timeout)
        except Exception:
            if status:
                status(f'arXiv 下载失败：无法获取 {paper_id} 的源码。')
            return None
        if status:
            status(f'源码下载成功（{archive.stat().st_size} 字节），正在解压…')

        raw = archive.read_bytes()


        if _is_pdf_source(raw):
            if status:
                status('arXiv 该条目返回的是 PDF 而非 TeX 源码，无法整理，将回退 MinerU。')
            return None
        if not _looks_like_container(raw) and _is_binary(raw):
            if status:
                status('arXiv 返回的是未知二进制格式（既非 TeX 文本也不是可识别的压缩归档），已放弃。')
            return None

        extract_dir = temp_root / 'src'
        try:
            _extract_archive(raw, extract_dir)
        except UnsafeArchiveError as exc:
            if status:
                status(f'arXiv 源码归档未通过安全检查，已放弃：{exc}')
            return None
        except Exception:
            if status:
                status('arXiv 源码解压失败（归档损坏或格式未知）。')
            return None
        if status:
            file_count = sum(1 for _ in extract_dir.rglob('*') if _.is_file())
            status(f'解压完成，共 {file_count} 个文件，正在定位主文档…')

        main_src = _find_main_tex(extract_dir)
        if main_src is None:
            if status:
                status('未在源码中找到 .tex 主文档，无法用 arXiv 解析。请改用 MinerU。')
            return None
        relative = main_src.relative_to(extract_dir)
        nested = relative.parent != Path('.')
        if status:
            status(f'已定位主文档：{relative.as_posix()}')

        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f'.{target.name}.staging-', dir=str(target.parent)))
        published = False
        try:
            for child in sorted(extract_dir.iterdir()):
                if child.is_dir():
                    shutil.copytree(child, staging / child.name)
                elif child.is_file():
                    shutil.copy2(child, staging / child.name)
            if status:
                status('已整理源码树到 staging/，保留原始目录结构与相对依赖…')

            staged_main = staging / relative
            if not staged_main.is_file():
                raise RuntimeError(f'源码树中缺少主文档：{relative.as_posix()}')
            entry_rel = relative
            if not nested:
                parsed_main = staging / 'parsed_en.tex'
                if staged_main.resolve() != parsed_main.resolve():
                    shutil.copy2(staged_main, parsed_main)
                entry_rel = Path('parsed_en.tex')
            write_parse_manifest(
                staging,
                provider='arxiv',
                entrypoint=entry_rel.as_posix(),
                compile_cwd=entry_rel.parent.as_posix() if entry_rel.parent != Path('.') else '.',
                source=source_path,
                arxiv_id=paper_id,
            )
            old_pdf = target / 'parsed_en.pdf'
            if not old_pdf.is_file():
                legacy_pdf = target / 'main.pdf'
                if legacy_pdf.is_file():
                    old_pdf = legacy_pdf
            if old_pdf.is_file() and not (staging / 'parsed_en.pdf').exists():
                shutil.copy2(old_pdf, staging / 'parsed_en.pdf')
            _publish_directory(staging, target)
            published = True
        except (OSError, RuntimeError) as exc:
            if status:
                status(f'arXiv 源码整理失败，已保留上一版解析结果：{exc}')
            return None
        finally:
            if not published:
                shutil.rmtree(staging, ignore_errors=True)
        entry = target / entry_rel
        relative = entry_rel
        if not entry.is_file():
            return None
        if status:
            status(f'主文档已就绪：{relative.as_posix()}（{entry.stat().st_size} 字节），arXiv 源码整理完成。')
        return entry
