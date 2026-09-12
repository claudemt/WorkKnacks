from __future__ import annotations

from pathlib import Path

from .mdview_engine import MDViewServer, export_pdf


def md_to_pdf(md_path: str | Path, output_path: str | Path | None = None) -> Path:
    source = Path(md_path).expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(str(source))
    target = Path(output_path).expanduser().resolve() if output_path else source.with_suffix('.pdf')
    target.parent.mkdir(parents=True, exist_ok=True)
    server = MDViewServer(source.parent).start()
    try:
        generated = source.parent / export_pdf(server, source)
    finally:
        server.stop()
    if generated != target:
        generated.replace(target)
    return target
