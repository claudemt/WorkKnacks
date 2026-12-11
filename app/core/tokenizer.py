import re

GLOSSARY = [
    ('库伦', '库仑'),
    ('洛仑兹', '洛伦兹'),
    ('勒让德尔', '勒让德'),
    ('贝赛尔', '贝塞尔'),
]

RECURSE_COMMANDS = {
    'chapter', 'part', 'section', 'subsection', 'subsubsection',
    'caption', 'text', 'textbf', 'textit', 'emph', 'textrm', 'textsf',
    'underline', 'mbox', 'makebox', 'plainunnumberedchapter', 'unnumberedchapter',
    'title', 'author', 'date',
}

PROTECTED_COMMANDS = {
    'label', 'ref', 'eqref', 'cite', 'pageref', 'includegraphics', 'input',
    'setcounter', 'addtocounter', 'index', 'indexitem', 'url', 'href',
    'hspace', 'vspace', 'rule', 'BookEnglishMetadata', 'BookMetadata',
    'begin', 'end', 'item',
}

MATH_ENVS = {
    'equation', 'equation*', 'aligned', 'array', 'primeequation',
    'gather', 'gather*', 'align', 'align*', 'multline', 'displaymath',
    'math', 'split', 'cases', 'eqnarray', 'eqnarray*', 'subequations',
}

PROTECTED_ENVS = {
    'verbatim', 'Verbatim', 'verbatim*', 'lstlisting', 'lstlisting*',
    'minted', 'alltt', 'comment', 'filecontents', 'filecontents*', 'thebibliography',
}

KEEP_CHARS = set('&#~^_')


def is_escaped(s: str, j: int) -> bool:

    bs = 0
    k = j - 1
    while k >= 0 and s[k] == '\\':
        bs += 1
        k -= 1
    return bs % 2 == 1


def _balanced_span(s: str, i: int, open_ch: str, close_ch: str):
    if i < 0 or i >= len(s) or s[i] != open_ch:
        return '', i, False
    depth, j = 0, i
    while j < len(s):
        c = s[j]
        if c == '%' and not is_escaped(s, j):
            newline = s.find('\n', j)
            if newline < 0:
                break
            j = newline
            continue
        if c in (open_ch, close_ch) and not is_escaped(s, j):
            if c == open_ch:
                depth += 1
            elif c == close_ch:
                depth -= 1
                if depth == 0:
                    return s[i + 1:j], j + 1, True
        j += 1
    return s[i + 1:], len(s), False


def _find_math_close(s: str, start: int, delimiter: str, end: int) -> int:
    j = start
    while j < end:
        c = s[j]
        if c == '%' and not is_escaped(s, j):
            newline = s.find('\n', j, end)
            j = end if newline < 0 else newline + 1
            continue
        if s.startswith(delimiter, j, end) and not is_escaped(s, j):
            return j
        j += 1
    return -1


def read_math_env(s: str, i: int):

    m = re.match(r'\\begin\s*\{([^}]+)\}', s[i:])
    if not m:
        return s[i:], len(s)
    name = m.group(1).strip()
    depth, j = 1, i + m.end()
    pattern = re.compile(r'\\(begin|end)\s*\{' + re.escape(name) + r'\}')
    while j < len(s):
        c = s[j]
        if c == '%' and not is_escaped(s, j):
            newline = s.find('\n', j)
            if newline < 0:
                break
            j = newline
            continue
        if c == '\\':
            m2 = pattern.match(s, j)
            if m2:
                if m2.group(1) == 'begin':
                    depth += 1
                else:
                    depth -= 1
                    if depth == 0:
                        return s[i:m2.end()], m2.end()
                j = m2.end()
                continue
        j += 1
    return s[i:], len(s)


def _skip_ws(t: str, j: int, b: int) -> int:
    while j < b and t[j] in ' \t':
        j += 1
    return j


def _consume_arg_groups(t: str, j: int, b: int, limit: int) -> int:
    count = 0
    while count < limit:
        k = _skip_ws(t, j, b)
        if k >= b or t[k] not in '[{':
            break
        close = ']' if t[k] == '[' else '}'
        _inner, end, closed = _balanced_span(t, k, t[k], close)
        if not closed:
            return b
        j = end
        count += 1
    return j


def tokenize(s: str):

    out, buf, n = [], [], len(s)

    def flush():
        if buf:
            out.append(('text', ''.join(buf)))
            buf.clear()

    def keep(k):
        flush()
        out.append(('keep', k))

    def scan(t, a, b):
        toks, buf2 = [], []
        j = a

        def fl():
            if buf2:
                toks.append(('text', ''.join(buf2)))
                buf2.clear()

        def scan_group(pos):
            inner, end, closed = _balanced_span(t, pos, '{', '}')
            return scan(inner, 0, len(inner)), end, closed

        while j < b:
            c = t[j]
            if c == '%' and not is_escaped(t, j):
                fl()
                e = t.find('\n', j, b)
                e = b if e < 0 else e
                toks.append(('keep', t[j:e]))
                j = e
            elif c in '\r\n':
                fl()
                toks.append(('keep', c))
                j += 1
            elif c == '$' and not is_escaped(t, j):
                fl()
                if j + 1 < b and t[j + 1] == '$':
                    e = _find_math_close(t, j + 2, '$$', b)
                    e = b if e < 0 else e + 2
                    toks.append(('keep', t[j:e]))
                    j = e
                else:
                    e = _find_math_close(t, j + 1, '$', b)
                    e = b if e < 0 else e + 1
                    toks.append(('keep', t[j:e]))
                    j = e
            elif c == '\\':
                fl()
                if j + 1 >= b:
                    toks.append(('keep', '\\'))
                    j += 1
                elif t[j + 1] == '\\':
                    toks.append(('keep', '\\\\'))
                    j += 2
                elif t[j + 1] in '([':

                    close = ')' if t[j + 1] == '(' else ']'
                    e = _find_math_close(t, j + 2, '\\' + close, b)
                    if e < 0:
                        e = t.find('\n', j, b)
                        e = b if e < 0 else e
                        toks.append(('keep', t[j:e]))
                        j = e
                    else:
                        toks.append(('keep', t[j:e + 2]))
                        j = e + 2
                elif not t[j + 1].isalpha():
                    toks.append(('keep', t[j:j + 2]))
                    j += 2
                else:
                    begin_pos = j
                    m = re.match(r'\\([a-zA-Z]+)(\*?)', t[j:])
                    name, star = m.group(1), m.group(2)
                    cmd_tok = '\\' + name + star
                    j += m.end()

                    if name == 'begin' and not star:
                        k = _skip_ws(t, j, b)
                        if k < b and t[k] == '{':
                            g, j, closed = _balanced_span(t, k, '{', '}')
                            if closed:
                                while j < b and t[j] in '[{':
                                    if t[j] == '[':
                                        raw, j, c2 = _balanced_span(t, j, '[', ']')
                                    else:
                                        raw, j, c2 = _balanced_span(t, j, '{', '}')
                                    if not c2:
                                        break
                                env_name = g.strip()
                                if env_name in MATH_ENVS or env_name in PROTECTED_ENVS:
                                    raw, j = read_math_env(t, begin_pos)
                                    toks.append(('keep', raw))
                                else:
                                    toks.append(('keep', t[begin_pos:j]))
                            else:
                                toks.append(('keep', t[begin_pos:j]))
                        else:
                            toks.append(('keep', cmd_tok))
                            j = k
                    elif name == 'addcontentsline':
                        mark = j
                        w1 = t[j:_skip_ws(t, j, b)]
                        j = _skip_ws(t, j, b)
                        if j < b and t[j] == '{':
                            g1, j, c1 = _balanced_span(t, j, '{', '}')
                        else:
                            g1, c1 = '', False
                        if c1:
                            w2 = t[j:_skip_ws(t, j, b)]
                            j = _skip_ws(t, j, b)
                            if j < b and t[j] == '{':
                                g2, j, c2 = _balanced_span(t, j, '{', '}')
                            else:
                                g2, c2 = '', False
                        else:
                            w2, g2, c2 = '', '', False
                        if c1 and c2:
                            toks.append(('keep', cmd_tok + w1 + '{' + g1 + '}' + w2 + '{' + g2 + '}'))
                            w3 = t[j:_skip_ws(t, j, b)]
                            j = _skip_ws(t, j, b)
                            if j < b and t[j] == '{':
                                toks.append(('keep', w3 + '{'))
                                gt, j, closed = scan_group(j)
                                toks.extend(gt)
                                if closed:
                                    toks.append(('keep', '}'))
                            else:
                                toks.append(('keep', w3))
                        else:
                            toks.append(('keep', cmd_tok))
                            j = mark
                    elif name in RECURSE_COMMANDS:

                        pre = t[j:_skip_ws(t, j, b)]
                        j = _skip_ws(t, j, b)
                        opt = ''
                        if j < b and t[j] == '[':
                            raw, j, _c = _balanced_span(t, j, '[', ']')
                            opt = '[' + raw + ']'
                            post = t[j:_skip_ws(t, j, b)]
                            j = _skip_ws(t, j, b)
                        else:
                            post = ''
                        lead = cmd_tok + pre + opt + post
                        if j < b and t[j] == '{':
                            toks.append(('keep', lead + '{'))
                            gt, j, closed = scan_group(j)
                            toks.extend(gt)
                            if closed:
                                toks.append(('keep', '}'))
                        else:
                            toks.append(('keep', lead))
                    elif name in ('verb', 'lstinline'):

                        if j < b and not t[j].isspace():
                            delim = t[j]
                            e = t.find(delim, j + 1)
                            if e < 0:
                                e = b
                            else:
                                e += 1
                            toks.append(('keep', cmd_tok + t[j:e]))
                            j = e
                        else:
                            toks.append(('keep', cmd_tok))
                    elif name in PROTECTED_COMMANDS:
                        end = _consume_arg_groups(t, j, b, 2)
                        toks.append(('keep', t[begin_pos:end]))
                        j = end
                    else:
                        end = _consume_arg_groups(t, j, b, 6)
                        toks.append(('keep', t[begin_pos:end]))
                        j = end
            elif c in KEEP_CHARS or c in '{}':
                fl()
                toks.append(('keep', c))
                j += 1
            else:
                buf2.append(c)
                j += 1
        fl()
        return toks

    out.extend(scan(s, 0, n))
    flush()
    return out
