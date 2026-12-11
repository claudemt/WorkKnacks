import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_APP_DATA = Path(
    os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData' / 'Local'))
)
os.environ.setdefault(
    'PYTHONPYCACHEPREFIX',
    str(LOCAL_APP_DATA / 'WorkKnacks' / 'pycache'),
)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int | None:
    args = sys.argv[1:]

    project_dir: str | None = None
    if len(args) >= 2 and args[0] == '--project':
        project_dir = args[1]
        args = args[2:]

    if args and args[0] == '--prepare-markdown-assets':
        from app.library.md import prepare_assets
        state = prepare_assets()
        missing = [name for name, ready in state.items() if not ready]
        if missing:
            print('Markdown 资源下载失败：' + ', '.join(missing), file=sys.stderr)
            return 1
        print('Markdown 资源已缓存。')
        return 0

    if args and args[0] == '--markdown':
        from app.library.md import main as markdown_main
        return markdown_main(args[1:])

    if args and args[0] == '--pdf':
        from app.library.pdfview import main as pdf_main
        return pdf_main(args[1:])

    from app.library.md import prepare_assets
    threading.Thread(
        target=prepare_assets,
        daemon=True,
        name='workknacks-markdown-prefetch',
    ).start()
    from app.server import main as server_main
    server_main(start_dir=project_dir)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
