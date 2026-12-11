from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .index import LibraryIndex
from .pdf_safety import iter_pdf_files


ARCHIVED_STATUSES = frozenset({'organized', 'supplement'})
FAILED_STATUSES = frozenset({'failed', 'missing'})


@dataclass(slots=True)
class ScanResult:
    raw: list[Path] = field(default_factory=list)
    organized: list[Path] = field(default_factory=list)
    failed: list[Path] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def scan_project(root: str | Path, index: LibraryIndex | None = None) -> ScanResult:
    root_path = Path(root).expanduser().resolve()
    library_index = index or LibraryIndex(root_path)
    result = ScanResult()
    mapped = library_index.data.get('mappings', {})

    for path in iter_pdf_files(root_path, recursive=True):
        relative_parts = path.relative_to(root_path).parts
        if '.workknacks' in relative_parts or any(part in {'parsed', 'notes', 'translations', 'read'} for part in relative_parts):
            continue
        rel = path.relative_to(root_path).as_posix()
        mapping = mapped.get(rel) or library_index.mapping_for(path)
        status = str((mapping or {}).get('status') or '')
        if status in ARCHIVED_STATUSES:
            result.organized.append(path)
        elif status in FAILED_STATUSES:
            result.failed.append(path)
        else:
            result.raw.append(path)

    for rel, mapping in mapped.items():
        if str(mapping.get('status') or '') in ARCHIVED_STATUSES and not (root_path / rel).is_file():
            result.missing.append(rel)
    result.raw.sort(key=lambda p: p.name.casefold())
    result.organized.sort(key=lambda p: p.name.casefold())
    result.failed.sort(key=lambda p: p.name.casefold())
    return result
