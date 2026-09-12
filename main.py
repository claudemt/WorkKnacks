import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCAL_APP_DATA = Path(
    os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData' / 'Local'))
)
os.environ.setdefault(
    'PYTHONPYCACHEPREFIX',
    str(LOCAL_APP_DATA / 'WorkKnacks' / 'pycache'),
)

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> int | None:
    if len(sys.argv) > 1 and sys.argv[1] == '--prepare-markdown-assets':
        from src.library.mdview_engine import prepare_assets
        state = prepare_assets()
        missing = [name for name, ready in state.items() if not ready]
        if missing:
            print('Markdown 资源下载失败：' + ', '.join(missing), file=sys.stderr)
            return 1
        print('Markdown 资源已缓存。')
        return 0

    if len(sys.argv) > 1 and sys.argv[1] == '--markdown':
        from src.library.mdview_engine import main as markdown_main
        return markdown_main(sys.argv[2:])

    from src.library.mdview_engine import prepare_assets
    threading.Thread(
        target=prepare_assets,
        daemon=True,
        name='workknacks-markdown-prefetch',
    ).start()
    from src.gui.app import main as gui_main
    return gui_main()


if __name__ == '__main__':
    raise SystemExit(main())

