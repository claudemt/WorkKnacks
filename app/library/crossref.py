from __future__ import annotations

import difflib
import json
import re
from typing import Callable

from .entry import Creator, LibraryEntry, is_valid_isbn, normalize_doi, normalize_isbn


_CJK_RE = re.compile(r'[一-鿿]')
_SIM_THRESHOLD = 0.85

_CROSSREF_TYPE_MAP = {
    'journal-article': 'journalArticle',
    'book': 'book',
    'book-chapter': 'bookSection',
    'book-section': 'bookSection',
    'book-part': 'bookSection',
    'edited-book': 'book',
    'proceedings-article': 'conferencePaper',
    'proceedings': 'conferencePaper',
    'posted-content': 'preprint',
    'report': 'report',
    'dissertation': 'thesis',
    'reference-entry': 'referenceEntry',
    'standard': 'standard',
    'dataset': 'dataset',
    'other': 'other',
}

_OPENALEX_TYPE_MAP = {
    'article': 'journalArticle',
    'review': 'journalArticle',
    'book': 'book',
    'book-chapter': 'bookSection',
    'proceedings-article': 'conferencePaper',
    'preprint': 'preprint',
    'dissertation': 'thesis',
    'report': 'report',
    'dataset': 'dataset',
    'paratext': 'other',
    'other': 'other',
}


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(str(text or '')))


def _norm(value: str) -> str:
    return re.sub(r'[\s\W_]+', '', str(value or '')).lower()


def _first(items) -> str:
    for item in items or []:
        if isinstance(item, str) and item.strip():
            return item.strip()
    return ''


def _crossref_year(message: dict) -> int | None:
    for key in ('published-print', 'published-online', 'published', 'issued', 'created'):
        date = message.get(key) or {}
        parts = (date.get('date-parts') or [[]])[0]
        year = parts[0] if parts else None
        if isinstance(year, int):
            return year
        if isinstance(year, str) and year.isdigit():
            return int(year)
    return None


def _crossref_creators(message: dict) -> list[Creator]:
    creators: list[Creator] = []
    for key, role in (('author', 'author'), ('editor', 'editor'), ('translator', 'translator')):
        for person in message.get(key) or []:
            if not isinstance(person, dict):
                continue
            family = str(person.get('family') or '').strip()
            given = str(person.get('given') or '').strip()
            name = str(person.get('name') or '').strip()
            if not family and not given and name:
                family = name
            if family or given:
                creators.append(Creator(family=family, given=given, creator_type=role))
    return creators


def entry_from_crossref(message: dict) -> LibraryEntry | None:
    title = _first(message.get('title'))
    if not title:
        return None
    journal = _first(message.get('container-title'))
    creators = _crossref_creators(message)
    language = 'zh' if _has_cjk(title) else 'en'
    raw_type = str(message.get('type') or '').strip()
    page = str(message.get('page') or '').strip()
    article_number = str(message.get('article-number') or '').strip()
    entry = LibraryEntry(
        item_type=_CROSSREF_TYPE_MAP.get(raw_type, raw_type or 'journalArticle'),
        title=title.rstrip('.'),
        creators=creators,
        year=_crossref_year(message),
        language=language,
        publication_title=journal,
        publisher=str(message.get('publisher') or '').strip(),
        doi=str(message.get('DOI') or '').strip(),
        volume=str(message.get('volume') or '').strip(),
        issue=str(message.get('issue') or '').strip(),
        pages=page or article_number,
    )
    if message.get('ISBN'):
        isbn = str(message['ISBN'][0]) if isinstance(message.get('ISBN'), list) else str(message.get('ISBN'))
        isbn = normalize_isbn(isbn)
        if is_valid_isbn(isbn):
            entry.isbn = isbn
    if article_number:
        entry.extra['articleNumber'] = article_number
    relation = message.get('relation')
    if isinstance(relation, dict) and relation:
        entry.extra['relation'] = relation
    entry.extra['publisher'] = entry.publisher
    entry.extra['source'] = 'crossref'
    return entry


def _openalex_abstract(item: dict) -> str:
    aii = item.get('abstract_inverted_index') or {}
    if not isinstance(aii, dict) or not aii:
        return ''
    pos: dict[int, str] = {}
    for word, idxs in aii.items():
        for i in idxs:
            pos[int(i)] = str(word)
    if not pos:
        return ''
    return ' '.join(pos[i] for i in sorted(pos)).strip()


def _openalex_pages(biblio: dict) -> tuple[str, str, str]:
    first = str(biblio.get('first_page') or '').strip()
    last = str(biblio.get('last_page') or '').strip()
    pages = ''
    if first and last:
        pages = f'{first}-{last}'
    elif first:
        pages = first
    return pages, first, last


def entry_from_openalex(item: dict) -> LibraryEntry | None:
    title = str(item.get('title') or '').strip()
    if not title:
        return None
    creators: list[Creator] = []
    for authorship in item.get('authorships') or []:
        name = (authorship.get('author') or {}).get('display_name')
        if name:
            creators.append(Creator.from_any(str(name).strip()))
    source = (item.get('primary_location') or {}).get('source') or {}
    journal = str(source.get('display_name') or '').strip()
    biblio = item.get('biblio') or {}
    doi = ''
    if item.get('doi'):
        doi = str(item['doi']).replace('https://doi.org/', '').replace('http://doi.org/', '')
    language = 'zh' if _has_cjk(title) else 'en'
    pages, page_start, page_end = _openalex_pages(biblio)
    raw_type = str(item.get('type') or '').strip()
    entry = LibraryEntry(
        item_type=_OPENALEX_TYPE_MAP.get(raw_type, raw_type or 'journalArticle'),
        title=title.rstrip('.'),
        creators=creators,
        year=item.get('publication_year') or None,
        language=language,
        publication_title=journal,
        doi=doi,
        volume=str(biblio.get('volume') or '').strip(),
        issue=str(biblio.get('issue') or '').strip(),
        pages=pages,
        abstract=_openalex_abstract(item),
    )
    if page_start:
        entry.extra['pageStart'] = page_start
    if page_end:
        entry.extra['pageEnd'] = page_end
    entry.extra['source'] = 'openalex'
    return entry


def _accepted(query: str, title: str) -> float | None:
    a, b = _norm(query), _norm(title)
    if not a or not b:
        return None
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    if ratio >= _SIM_THRESHOLD or a in b or b in a:
        return ratio
    return None


def _author_overlap(query_authors: list[str], candidate: LibraryEntry) -> int | None:
    query = {_norm(name) for name in query_authors or [] if _norm(name)}
    cand = {_norm(c.family or c.given) for c in candidate.creators if c.family or c.given}
    if not query or not cand:
        return None
    return len(query & cand)


def _match_evidence(query: str, candidate: LibraryEntry, ratio: float, authors: list[str]) -> float | None:
    overlap = _author_overlap(authors, candidate)
    if overlap == 0:
        return None
    if ratio >= _SIM_THRESHOLD:
        return ratio
    if overlap and overlap > 0:
        a, b = _norm(query), _norm(candidate.title)
        if a and b and len(a) >= 4 and (a in b or b in a):
            return ratio
    return None


def resolve_crossref_doi(doi: str, request_text: Callable[[str], str]) -> LibraryEntry | None:
    if not doi:
        return None
    url = f'https://api.crossref.org/works/{doi}?mailto=workknacks@localhost'
    try:
        payload = json.loads(request_text(url))
    except Exception:
        return None
    message = payload.get('message') or {}
    entry = entry_from_crossref(message)
    return entry if entry else None


def search_crossref(title: str, authors: list[str], request_text: Callable[[str], str]) -> LibraryEntry | None:
    query_title = _norm(title)
    if not query_title:
        return None
    import urllib.parse
    params = {'query.title': title, 'query.bibliographic': ' '.join(authors), 'rows': '8'}
    url = 'https://api.crossref.org/works?' + urllib.parse.urlencode(params) + '&mailto=workknacks@localhost'
    try:
        payload = json.loads(request_text(url))
    except Exception:
        return None
    items = (payload.get('message') or {}).get('items') or []
    best: tuple[float, LibraryEntry] | None = None
    for item in items:
        cand = entry_from_crossref(item)
        if not cand or not _has_cjk(cand.title):
            continue
        ratio = _accepted(query_title, cand.title)
        if ratio is None:
            continue
        score = _match_evidence(query_title, cand, ratio, authors)
        if score is not None and (best is None or score > best[0]):
            best = (score, cand)
    return best[1] if best else None


def resolve_openalex_doi(doi: str, request_text: Callable[[str], str]) -> LibraryEntry | None:
    if not doi:
        return None
    url = 'https://api.openalex.org/works/doi:' + doi.replace('doi:', '')
    try:
        payload = json.loads(request_text(url))
    except Exception:
        return None
    if 'error' in payload or 'title' not in payload:
        return None
    return entry_from_openalex(payload)


def search_openalex(title: str, authors: list[str], request_text: Callable[[str], str]) -> LibraryEntry | None:
    import urllib.parse
    query = _norm(title)
    if not query:
        return None
    filter_url = ('https://api.openalex.org/works?' + urllib.parse.urlencode(
        {'filter': 'title.search:' + title, 'per-page': '8', 'mailto': 'workknacks@localhost'}))
    best = _best_openalex_hit(request_text, filter_url, query, authors)
    if best is None:
        fallback_url = ('https://api.openalex.org/works?' + urllib.parse.urlencode(
            {'search': title, 'per-page': '8', 'mailto': 'workknacks@localhost'}))
        best = _best_openalex_hit(request_text, fallback_url, query, authors)
    return best


def _best_openalex_hit(
    request_text: Callable[[str], str],
    url: str,
    query: str,
    authors: list[str] | None = None,
) -> LibraryEntry | None:
    try:
        payload = json.loads(request_text(url))
    except Exception:
        return None
    results = payload.get('results') or []
    best: tuple[float, LibraryEntry] | None = None
    for item in results:
        cand = entry_from_openalex(item)
        if not cand or not _has_cjk(cand.title):
            continue
        ratio = _accepted(query, cand.title)
        if ratio is None:
            continue
        score = _match_evidence(query, cand, ratio, authors or [])
        if score is not None and (best is None or score > best[0]):
            best = (score, cand)
    return best[1] if best else None


def merge_network_metadata(entry: LibraryEntry, net: LibraryEntry) -> list[str]:
    filled: list[str] = []
    if entry.doi and net.doi and normalize_doi(entry.doi) != normalize_doi(net.doi):
        return filled

    def _fill(key: str) -> None:
        if not getattr(entry, key) and getattr(net, key):
            setattr(entry, key, getattr(net, key))
            filled.append(key)

    for key in ('publication_title', 'volume', 'issue', 'pages', 'abstract', 'year', 'doi', 'publisher'):
        _fill(key)
    for key in ('pageStart', 'pageEnd', 'journal', 'affiliation'):
        if net.extra.get(key) and not entry.extra.get(key):
            entry.extra[key] = net.extra[key]
            filled.append(key)
    if filled:
        entry.extra['networkEnriched'] = net.extra.get('source') or 'network'
    return filled
