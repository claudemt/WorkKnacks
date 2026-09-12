"""WorkKnacks Markdown service.

The implementation lives in :mod:`mdview_engine`; this stable name keeps the
GUI and external callers decoupled from the engine module layout.
"""

from .mdview_engine import MDViewServer


class MarkdownServer(MDViewServer):
    """Markdown editor/viewer scoped to one WorkKnacks project root."""
