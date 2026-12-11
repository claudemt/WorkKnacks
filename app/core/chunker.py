import re

_SENT_END = re.compile(r'[.?!](?:\s+|$)')
_NEWLINE = re.compile(r'\n')

def _best_cutoff(segment: str) -> int:

    best = 0

    for m in _SENT_END.finditer(segment):
        best = m.end()

    if best < len(segment) * 0.5:
        for m in _NEWLINE.finditer(segment):
            if m.end() > len(segment) * 0.5:
                best = m.end()
                break

    if best < len(segment) * 0.5:
        last_space = segment.rfind(' ')
        if last_space > len(segment) * 0.5:
            best = last_space + 1

    return best

MAX_CHUNK_CHARS = 4_000_000


class TextChunker:

    def __init__(self, max_chars: int = 1350):
        if isinstance(max_chars, bool) or not isinstance(max_chars, int):
            raise ValueError(f'分块上限必须是正整数，收到：{max_chars!r}')
        if max_chars <= 0:
            raise ValueError(f'分块上限必须大于 0，收到：{max_chars!r}')
        if max_chars > MAX_CHUNK_CHARS:
            raise ValueError(f'分块上限超过合理范围（{MAX_CHUNK_CHARS} 字符）：{max_chars!r}')
        self.max_chars = max_chars

    def chunk(self, text: str) -> list[str]:

        if not text.strip():
            return []
        if len(text) <= self.max_chars:
            return [text]

        chunks = []
        remaining = text

        while len(remaining) > self.max_chars:
            segment = remaining[:self.max_chars]
            cutoff = _best_cutoff(segment) or self.max_chars
            if cutoff <= 0 or cutoff > len(remaining):
                raise RuntimeError(f'文本分块未取得进展（cutoff={cutoff}，max_chars={self.max_chars}）')
            piece = remaining[:cutoff].strip()
            if piece:
                chunks.append(piece)
            remaining = remaining[cutoff:].lstrip()

        if remaining.strip():
            chunks.append(remaining.strip())
        return chunks
