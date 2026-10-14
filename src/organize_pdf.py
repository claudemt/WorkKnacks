from __future__ import annotations

import sys
import time
from pathlib import Path

import pymupdf as fitz

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

from src.core.project_paths import ProjectPaths
from src.library.archive import archive_pdf, archive_supplement
from src.library.fetch import MetadataFetcher
from src.library.index import LibraryIndex


def ensure_openable(path: Path) -> None:
    last: Exception | None = None
    for attempt in range(3):
        try:
            with open(path, 'rb') as f:
                while f.read(1 << 20):
                    pass
            break
        except OSError as exc:
            last = exc
            if getattr(exc, 'winerror', None) != 123:
                raise
            if attempt < 2:
                time.sleep(4)
    else:
        raise OSError(
            f'文件当前无法读取（可能正在 OneDrive 同步，或为“仅在线”占位）。'
            f'请稍候重试；若仍失败，可在资源管理器中右键该文件 →“始终保留在此设备上”后再归档。'
            f'原始错误: {last}'
        ) from last
    doc = fitz.open(str(path))
    doc.close()


def handle_pdf(path: Path) -> str | None:
    last: Exception | None = None
    for attempt in range(3):
        try:
            return _handle_once(path)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 123:
                raise
            last = exc
            if attempt < 2:
                time.sleep(4)
    return (
        f'{path.name}: 文件被 OneDrive/系统临时占用（WinError 123），连续 3 次无法读取。'
        f'请在资源管理器中右键该文件 →“始终保留在此设备上”，待同步完成后再归档。'
    )


def _handle_once(path: Path) -> str | None:
    ensure_openable(path)
    root = path.parent
    fetcher = MetadataFetcher(cache_dir=ProjectPaths.for_root(root).metadata_cache)
    index = LibraryIndex(root)

    result = fetcher.fetch(path, allow_local_parse=False)
    entry = result.entry
    if not entry or not entry.title or result.source == 'local':
        return f'{path.name}: 常规学术数据库未命中（可逐篇打开 WorkKnacks 用“信息”+ AI 复核）'

    if result.supplement.is_supplement:
        archive_supplement(
            root,
            path,
            entry,
            index=index,
            parent_doi=result.supplement.parent_doi,
            supplement_doi=result.doi,
        )
        return None

    duplicate, _reason, _score = index.find_duplicate(entry)
    if duplicate and duplicate.files.get('pdf'):
        return f'{path.name}: 母文章主 PDF 已存在，已跳过'
    archive_pdf(root, path, entry, index=index)
    return None


def main(argv: list[str]) -> int:
    pdfs = [Path(a) for a in argv]
    if not pdfs:
        print('用法: python src/organize_pdf.py <pdf1> [pdf2 ...]', file=sys.stderr)
        return 2

    missing = [p for p in pdfs if not p.is_file()]
    if missing:
        print('找不到文件: ' + ', '.join(str(p) for p in missing), file=sys.stderr)
        return 2

    ok, messages = 0, []
    for i, path in enumerate(pdfs, 1):
        print(f'[{i}/{len(pdfs)}] {path.name} ...', flush=True)
        try:
            message = handle_pdf(path)
        except Exception as exc:
            message = f'{path.name}: {exc}'
        if message is None:
            ok += 1
            print(f'  [ok] 已识别并归档', flush=True)
        else:
            messages.append(message)
            print(f'  [skip] {message}', flush=True)

    if messages:
        print(f'\n完成：归档 {ok} 篇，跳过/失败 {len(messages)} 篇。')
        return 1
    print(f'\n完成：全部 {ok} 篇已归档。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
