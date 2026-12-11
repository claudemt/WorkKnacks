from __future__ import annotations

import sys


def available() -> bool:
    try:
        from PySide6.QtWebEngineWidgets import QWebEngineView  # noqa: F401
        return True
    except Exception:
        return False


def run_window(url: str, *, title: str = "WorkKnacks", close_on_ctrl_w: bool = False) -> int:
    from PySide6.QtCore import QStandardPaths, Qt, QUrl
    from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
    from PySide6.QtWidgets import QApplication, QMainWindow
    from PySide6.QtWebEngineWidgets import QWebEngineView

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1])
    app.setApplicationName("WorkKnacks")

    class MainWindow(QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle(title)
            self.resize(1440, 900)
            self.view = QWebEngineView(self)
            self.setCentralWidget(self.view)
            page = self.view.page()
            page.newWindowRequested.connect(self._open_new_window)
            page.profile().downloadRequested.connect(self._download)
            self.view.load(QUrl(url))
            if close_on_ctrl_w:
                self._close_shortcut = QShortcut(QKeySequence("Ctrl+W"), self)
                self._close_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
                self._close_shortcut.activated.connect(self.close)

        def _open_new_window(self, request) -> None:
            target = request.requestedUrl()
            if target.isValid():
                QDesktopServices.openUrl(target)
            request.reject()

        def _download(self, item) -> None:
            folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
            if folder:
                item.setDownloadDirectory(folder)
            item.accept()

    window = MainWindow()
    window.show()
    return int(app.exec())


def open_blocking(
    url: str,
    *,
    title: str = "WorkKnacks",
    close_on_ctrl_w: bool = True,
) -> bool:
    if not available():
        return False
    try:
        run_window(url, title=title, close_on_ctrl_w=close_on_ctrl_w)
        return True
    except Exception:
        return False
