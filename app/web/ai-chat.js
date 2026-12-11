/* Reusable WorkKnacks AI chat component. Mount with window.WKAIChat.mount(container, options). */
(function () {
  'use strict';

  const ROLE_BY_ID = {
    'cli-badge': 'cli',
    'chat-transcript': 'transcript',
    'chat-jump': 'jump',
    'chat-suggest': 'suggest',
    'prepared-chips': 'prepared',
    'chat-input': 'input',
    'chat-status': 'status',
    'ai-cancel': 'cancel',
    'ai-send': 'send',
    'ai-session': 'session',
    'ai-new': 'new',
    'ai-skills': 'skills',
    'ai-more': 'more',
    'diff-overlay': 'diffOverlay',
    'diff-close': 'diffClose',
    'diff-note': 'diffNote',
    'diff-body': 'diffBody',
    'diff-discard': 'diffDiscard',
    'diff-apply': 'diffApply',
  };
  const ID_BY_ROLE = Object.fromEntries(
    Object.entries(ROLE_BY_ID).map(([id, role]) => [role, id])
  );

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function defaultCopyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(() => true, () => false);
    }
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
    area.remove();
    return Promise.resolve(ok);
  }

  function resolveHost(options) {
    const wk = (typeof window !== 'undefined' && window.WK) || {};
    const pick = (name, fallback) => (
      typeof options[name] === 'function' ? options[name]
        : typeof wk[name] === 'function' ? wk[name]
          : fallback
    );
    return {
      state: options.state || wk.state || {},
      api: pick('api', async () => ({ ok: false, message: '未配置 API。' })),
      notify: pick('notify', () => {}),
      askConfirm: pick('askConfirm', async () => false),
      promptDialog: pick('promptDialog', async () => null),
      openMenu: pick('openMenu', () => {}),
      copyText: pick('copyText', defaultCopyText),
      refreshList: pick('refreshList', async () => {}),
      refreshProject: pick('refreshProject', async () => {}),
      openSkills: pick('openSkills', () => {}),
    };
  }

  const ADAPTERS = new Map();

  function defaultAdapter(api) {
    return {
      sessions: () => api('/api/ai/sessions', null, { silent: true }),
      session: (sessionId) => api(`/api/ai/session/${encodeURIComponent(sessionId)}`, null, { silent: true }),
      completion: () => api('/api/ai/completion', null, { silent: true }),
      renameSession: (sessionId, title) => api('/api/ai/session/rename', { session_id: sessionId, title }),
      deleteSession: (sessionId) => api('/api/ai/session/delete', { session_id: sessionId }),
      undoState: () => api('/api/ai/undo-state'),
      undo: () => api('/api/ai/undo', {}, { timeout: 120000 }),
      run: (payload) => api('/api/ai/run', payload, { timeout: 60000 }),
      runStatus: (runId, after) => api(`/api/ai/run/${encodeURIComponent(runId)}?after=${after}`, null, { silent: true }),
      cancel: (runId) => api(`/api/ai/run/${encodeURIComponent(runId)}/cancel`, {}, { silent: true }),
      apply: (runId) => api(`/api/ai/run/${encodeURIComponent(runId)}/apply`, {}, { timeout: 900000 }),
      discard: (runId) => api(`/api/ai/run/${encodeURIComponent(runId)}/discard`, {}, { silent: true }),
    };
  }

  function registerAdapter(name, factory) {
    const key = String(name || '').trim();
    if (!key) throw new Error('适配器名称不能为空。');
    if (typeof factory !== 'function') throw new Error('适配器工厂必须是函数。');
    ADAPTERS.set(key, factory);
    return key;
  }

  function resolveAdapter(options, api) {
    const base = defaultAdapter(api);
    let custom = null;
    if (typeof options.adapter === 'string') {
      const factory = ADAPTERS.get(options.adapter);
      if (!factory) throw new Error(`未注册的 AI 适配器：${options.adapter}`);
      custom = factory({ api, options });
    } else if (options.adapter && typeof options.adapter === 'object') {
      custom = options.adapter;
    }
    if (!custom) return base;
    for (const key of Object.keys(base)) {
      if (typeof custom[key] === 'function') base[key] = custom[key].bind(custom);
    }
    return base;
  }

  const PANEL_TEMPLATE = `
<div class="wk-ai">
  <div class="pane-head agent-head">
    <span class="agent-orb" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2.6l1.9 5.3 5.3 1.9-5.3 1.9L12 17l-1.9-5.3-5.3-1.9 5.3-1.9L12 2.6z"/><path d="M18.7 14.2l.8 2.3 2.3.8-2.3.8-.8 2.3-.8-2.3-2.3-.8 2.3-.8.8-2.3z" opacity=".72"/></svg>
    </span>
    <select data-ai="session" title="对话历史" aria-label="对话历史"></select>
    <div class="agent-tools">
      <button data-ai="new" class="icon-btn ghost" type="button" title="新对话" aria-label="新对话">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14"/><path d="M5 12h14"/></svg>
      </button>
      <button data-ai="skills" class="icon-btn ghost" type="button" title="管理 Skills（输入 @skill 可在对话中启用）" aria-label="Skill">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/></svg>
      </button>
      <button data-ai="more" class="icon-btn ghost" type="button" title="更多" aria-label="更多">
        <svg viewBox="0 0 24 24" fill="currentColor" stroke="none" aria-hidden="true"><circle cx="5" cy="12" r="1.7"/><circle cx="12" cy="12" r="1.7"/><circle cx="19" cy="12" r="1.7"/></svg>
      </button>
      <button class="icon-btn ghost pane-max" type="button" title="合并显示" aria-label="合并显示" aria-pressed="false">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6"/><path d="M9 21H3v-6"/><path d="M21 3l-7 7"/><path d="M3 21l7-7"/></svg>
      </button>
      <button class="icon-btn ghost pane-close" type="button" title="关闭" aria-label="关闭">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>
      </button>
    </div>
  </div>
  <div data-ai="cli" class="cli-badge" hidden></div>
  <div data-ai="transcript" class="chat-transcript" role="log" aria-live="polite" aria-label="对话内容">
    <div class="chat-welcome"><span class="muted">正在加载…</span></div>
  </div>
  <div class="composer-wrap">
    <button data-ai="jump" class="chat-jump" type="button" hidden aria-label="回到底部">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14"/><path d="m6 13 6 6 6-6"/></svg>
      <span>回到底部</span>
    </button>
    <div data-ai="suggest" class="chat-suggest" hidden></div>
    <div data-ai="prepared" class="prepared-chips" hidden></div>
    <div class="composer">
      <textarea data-ai="input" rows="1" placeholder="给 AI 发送消息…" aria-label="输入消息" autocomplete="off"></textarea>
      <div class="composer-foot">
        <span data-ai="status" class="muted wk-ai-status" role="status" aria-live="polite"></span>
        <div class="composer-btns">
          <button data-ai="cancel" class="ghost danger-text" type="button" hidden>停止</button>
          <button data-ai="send" class="primary send-btn" type="button" title="发送" aria-label="发送">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></svg>
          </button>
        </div>
      </div>
    </div>
  </div>
</div>`;

  const DIFF_TEMPLATE = `
<div class="overlay wk-ai-overlay" data-ai="diffOverlay" hidden>
  <div class="modal diff-modal" data-ai="diffModal" role="dialog" aria-modal="true" aria-label="改动预览" tabindex="-1">
    <div class="fm-head">
      <strong>改动预览</strong>
      <button data-ai="diffClose" class="fm-close" type="button" title="关闭" aria-label="关闭改动预览">✕</button>
    </div>
    <div data-ai="diffNote" class="diff-note muted"></div>
    <div data-ai="diffBody" class="diff-body"></div>
    <div class="fm-foot">
      <button data-ai="diffDiscard" class="ghost danger-text" type="button">放弃</button>
      <button data-ai="diffApply" class="primary" type="button">写回</button>
    </div>
  </div>
</div>`;

const SUGGESTION_LIMIT = 40;
const STARTER_LIMIT = 8;

const BUILTIN_SKILL_STARTERS = {
  summarize: {
    label: '总结论文',
    prompt: '请阅读当前项目中的论文，总结核心问题、方法、关键结论与可复现路径。',
  },
  polish: {
    label: '校对译文',
    prompt: '请校对当前项目中的解析稿或中文译文，按规范做最小必要修复。',
  },
  reproduce: {
    label: '全量复现',
    prompt: '请对当前论文执行全量复现，生成 read/ 读稿、图表脚本与 intro.md。',
  },
};
const DEFAULT_STARTERS = [
  { label: '梳理项目', prompt: '请梳理当前项目中的论文、解析与译文、读稿状态，并建议下一步工作。' },
  { label: '总结论文', prompt: '请阅读当前项目中的论文，总结核心问题、方法、关键结论与可复现路径。', skill: 'summarize' },
  { label: '校对译文', prompt: '请校对当前项目中的解析稿或中文译文，按规范做最小必要修复。', skill: 'polish' },
  { label: '全量复现', prompt: '请对当前论文执行全量复现，生成 read/ 读稿、图表脚本与 intro.md。', skill: 'reproduce' },
];

const TOOL_ALIASES = {
  read: 'Read', read_file: 'Read', view_file: 'Read', open_file: 'Read',
  glob: 'Glob', find_files: 'Glob', list_files: 'Glob', ls: 'Glob',
  grep: 'Grep', search: 'Grep', ripgrep: 'Grep',
  edit: 'Edit', edit_file: 'Edit', replace: 'Edit', apply_patch: 'Edit',
  write: 'Write', write_file: 'Write', create_file: 'Write',
  bash: 'Bash', shell: 'Bash', shell_command: 'Bash', run_command: 'Bash',
  exec: 'Bash', exec_command: 'Bash', terminal: 'Bash',
  webfetch: 'WebFetch', fetch: 'WebFetch', web_search: 'WebSearch', websearch: 'WebSearch',
  task: 'Task', subagent: 'Task',
};

const AI_ORB_SVG = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2.6l1.9 5.3 5.3 1.9-5.3 1.9L12 17l-1.9-5.3-5.3-1.9 5.3-1.9L12 2.6z"/><path d="M18.7 14.2l.8 2.3 2.3.8-2.3.8-.8 2.3-.8-2.3-2.3-.8 2.3-.8.8-2.3z" opacity=".72"/></svg>';
const ICON_THINK = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M9.5 3.5a4.5 4.5 0 0 0-4.2 6.1A4 4 0 0 0 6 17.2a4.2 4.2 0 0 0 7.5 1.3V5.8a4.5 4.5 0 0 0-4-2.3zm5 0v12.7a4.2 4.2 0 0 0 7.5-1.3 4 4 0 0 0 .7-7.6A4.5 4.5 0 0 0 14.5 3.5z" opacity=".9"/></svg>';
const ICON_CHEVRON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
const ICON_COPY = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/></svg>';
const ICON_CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12.5 4.2 4.2L19 7"/></svg>';
const ICON_ALERT = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5"/><path d="M12 16.5h.01"/></svg>';
const ICON_FILE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 2.5h8l4 4v15H6z"/><path d="M14 2.5v4h4"/><path d="M9 12.5h6M9 16.5h4"/></svg>';
const ICON_SPARK = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M11 3l1.7 4.8L17.5 9.5l-4.8 1.7L11 16l-1.7-4.8L4.5 9.5l4.8-1.7L11 3z"/><path d="M18.5 14l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8.8-2.2z" opacity=".72"/></svg>';
const ICON_SEARCH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/></svg>';
const ICON_EDIT = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17z"/><path d="m13.5 8.5 3 3"/></svg>';
const ICON_TERMINAL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="m7 9 3 3-3 3"/><path d="M13 15h4"/></svg>';
const ICON_GLOBE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18z"/></svg>';
const ICON_TOOL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14.5 6.5a4 4 0 0 0 5 5L11 20a2.1 2.1 0 0 1-3-3l8.5-8.5z"/><path d="M14.5 6.5 18 3"/></svg>';
const ICON_USER = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="3.5"/><path d="M5 20c1.5-3.5 4-5 7-5s5.5 1.5 7 5"/></svg>';

const TOOL_META = {
  Read: { label: '读取文件', icon: 'file' },
  Glob: { label: '查找文件', icon: 'search' },
  Grep: { label: '搜索内容', icon: 'search' },
  Edit: { label: '编辑文件', icon: 'edit' },
  Write: { label: '写入文件', icon: 'edit' },
  Bash: { label: '运行命令', icon: 'terminal' },
  WebFetch: { label: '读取网页', icon: 'globe' },
  WebSearch: { label: '搜索网页', icon: 'globe' },
  Task: { label: '子任务', icon: 'tool' },
};
const TOOL_ICON_SVGS = {
  file: ICON_FILE,
  search: ICON_SEARCH,
  edit: ICON_EDIT,
  terminal: ICON_TERMINAL,
  globe: ICON_GLOBE,
  tool: ICON_TOOL,
};
const RUN_PHASE_TEXT = {
  connecting: '正在连接',
  thinking: '正在思考',
  tools: '正在调用工具',
  answering: '正在回答',
};

function splitTableRow(line) {
  let value = String(line || '').trim();
  if (value.startsWith('|')) value = value.slice(1);
  if (value.endsWith('|')) value = value.slice(0, -1);
  return value.split('|').map((cell) => cell.trim());
}

function isTableSeparator(line) {
  const text = String(line || '');
  if (!text.includes('-')) return false;
  const cells = splitTableRow(text);
  return cells.length > 1 && cells.every((cell) => /^:?-{2,}:?$/.test(cell));
}

const KATEX_MACROS = {
  '\\ket': '\\left|#1\\right\\rangle',
  '\\bra': '\\left\\langle#1\\right|',
  '\\abs': '\\left|#1\\right|',
  '\\avg': '\\left\\langle#1\\right\\rangle',
  '\\ii': '\\mathrm{i}',
  '\\ee': '\\mathrm{e}',
  '\\dd': '\\mathrm{d}',
  '\\bm': '\\boldsymbol{#1}',
  '\\Tr': '\\operatorname{Tr}',
  '\\tr': '\\operatorname{tr}',
  '\\diag': '\\operatorname{diag}',
  '\\rank': '\\operatorname{rank}',
  '\\Res': '\\operatorname{Res}',
  '\\Im': '\\operatorname{Im}',
  '\\Re': '\\operatorname{Re}',
};

function renderMath(tex, displayMode = false) {
  const source = String(tex == null ? '' : tex).trim();
  if (!source) return '';
  if (window.katex && typeof window.katex.renderToString === 'function') {
    try {
      return window.katex.renderToString(source, {
        displayMode: Boolean(displayMode),
        throwOnError: false,
        strict: 'ignore',
        trust: false,
        macros: { ...KATEX_MACROS },
      });
    } catch (_err) {
      /* fall through to readable fallback */
    }
  }
  const tag = displayMode ? 'div' : 'span';
  return `<${tag} class="md-math-fallback">${escapeHtml(source)}</${tag}>`;
}

function findClosingDelimiter(source, needle, start) {
  let index = start;
  while (index < source.length) {
    const found = source.indexOf(needle, index);
    if (found < 0) return -1;
    let slashes = 0;
    for (let back = found - 1; back >= start && source[back] === '\\'; back -= 1) slashes += 1;
    if (slashes % 2 === 0) return found;
    index = found + needle.length;
  }
  return -1;
}

function readInlineMath(source, start) {
  // Returns {tex, end} for a balanced inline math span starting at start, or null.
  const rest = source.slice(start);
  if (rest.startsWith('$$')) {
    const close = findClosingDelimiter(source, '$$', start + 2);
    if (close > start + 2) return { tex: source.slice(start + 2, close), end: close + 2, display: true };
    return null;
  }
  if (rest.startsWith('$')) {
    if (start + 1 >= source.length || /\s/.test(source[start + 1])) return null;
    let index = start + 1;
    while (index < source.length) {
      const ch = source[index];
      if (ch === '\\') { index += 2; continue; }
      if (ch === '\n') return null;
      if (ch === '$') {
        if (index > start + 1 && !/\s/.test(source[index - 1])) {
          return { tex: source.slice(start + 1, index), end: index + 1 };
        }
        return null;
      }
      index += 1;
    }
    return null;
  }
  if (rest.startsWith('\\(')) {
    const close = findClosingDelimiter(source, '\\)', start + 2);
    if (close > start + 2) return { tex: source.slice(start + 2, close), end: close + 2 };
    return null;
  }
  if (rest.startsWith('\\[')) {
    const close = findClosingDelimiter(source, '\\]', start + 2);
    if (close > start + 2) return { tex: source.slice(start + 2, close), end: close + 2, display: true };
    return null;
  }
  return null;
}

function renderInline(raw) {
  const source = String(raw == null ? '' : raw).replace(/\u0000/g, '');
  const stash = [];
  const keep = (html) => {
    stash.push(html);
    return `\u0000${stash.length - 1}\u0000`;
  };
  let text = '';
  let i = 0;
  while (i < source.length) {
    const ch = source[i];
    if (ch === '`') {
      let ticks = 1;
      while (source[i + ticks] === '`') ticks += 1;
      const fence = '`'.repeat(ticks);
      const close = source.indexOf(fence, i + ticks);
      if (close >= 0) {
        let code = source.slice(i + ticks, close);
        if (code.length > 2 && code.startsWith(' ') && code.endsWith(' ') && code.trim()) {
          code = code.slice(1, -1);
        }
        text += keep(`<code class="md-code">${escapeHtml(code)}</code>`);
        i = close + ticks;
        continue;
      }
    }
    if (ch === '$' || (ch === '\\' && (source[i + 1] === '(' || source[i + 1] === '['))) {
      const math = readInlineMath(source, i);
      if (math) {
        if (math.display) {
          text += keep(renderMath(math.tex, true));
        } else {
          text += keep(`<span class="md-math md-math-inline">${renderMath(math.tex, false)}</span>`);
        }
        i = math.end;
        continue;
      }
      if (ch === '$') {
        text += ch;
        i += 1;
        continue;
      }
    }
    if (ch === '\\' && i + 1 < source.length) {
      const next = source[i + 1];
      if ('\\$*_`#[]()~{}|'.includes(next)) {
        text += keep(escapeHtml(next));
        i += 2;
        continue;
      }
    }
    if (ch === '<') {
      const auto = source.slice(i).match(/^<(https?:\/\/[^\s<>]+|mailto:[^\s<>]+)>/);
      if (auto) {
        const href = auto[1];
        const label = href.replace(/^mailto:/i, '');
        text += keep(`<a href="${escapeHtml(href)}" target="_blank" rel="noopener">${escapeHtml(label)}</a>`);
        i += auto[0].length;
        continue;
      }
    }
    text += ch;
    i += 1;
  }
  text = escapeHtml(text);
  text = text.replace(/!\[([^\]\n]*)\]\((https?:\/\/[^\s)]+)\)/g, (_m, alt, src) => (
    keep(`<img class="md-img" src="${src}" alt="${alt}" loading="lazy" referrerpolicy="no-referrer">`)
  ));
  text = text.replace(/\[([^\]\n]+)\]\(((?:https?:\/\/|mailto:)[^\s)]+)\)/g, (_m, label, href) => (
    keep(`<a href="${href}" target="_blank" rel="noopener">${label}</a>`)
  ));
  text = text.replace(/(^|[\s(（:：,，;；])(https?:\/\/[^\s<)]+)/g, (_m, pre, url) => {
    let trail = '';
    let clean = url;
    while (/[.,;:!?，。；：！？]$/.test(clean)) {
      trail = clean.slice(-1) + trail;
      clean = clean.slice(0, -1);
    }
    return `${pre}${keep(`<a href="${clean}" target="_blank" rel="noopener">${clean}</a>`)}${trail}`;
  });
  text = text.replace(/\*\*([^\n]+?)\*\*/g, '<strong>$1</strong>');
  text = text.replace(/(^|[^\w])__([^_\n]+?)__(?=[^\w]|$)/g, '$1<strong>$2</strong>');
  text = text.replace(/~~([^~\n]+?)~~/g, '<del>$1</del>');
  text = text.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  text = text.replace(/(^|[^\w])_([^_\n]+?)_(?=[^\w]|$)/g, '$1<em>$2</em>');
  for (let pass = 0; pass < 5 && text.includes('\u0000'); pass += 1) {
    text = text.replace(/\u0000(\d+)\u0000/g, (_m, idx) => stash[Number(idx)] || '');
  }
  return text;
}

function wrapMathEnvironment(name, body) {
  if (name === 'align' || name === 'align*') return `\\begin{aligned}${body}\\end{aligned}`;
  if (name === 'gather' || name === 'gather*' || name === 'multline' || name === 'multline*') {
    return `\\begin{gathered}${body}\\end{gathered}`;
  }
  return body;
}

function readDisplayMathBlock(lines, start) {
  // Returns {tex, next} for a standalone display-math block starting at lines[start], or null.
  const first = String(lines[start] || '');
  const trimmed = first.trim();
  const env = trimmed.match(/^\\begin\{(equation\*?|align\*?|aligned|gather\*?|gathered|multline\*?)\}/);
  if (env) {
    const closing = `\\end{${env[1]}}`;
    const collected = [];
    let i = start;
    let firstLine = true;
    while (i < lines.length) {
      let chunk = firstLine ? lines[i].trim() : lines[i];
      if (firstLine) {
        chunk = chunk.slice(trimmed.indexOf(env[0]) + env[0].length);
        firstLine = false;
      }
      const closeAt = chunk.indexOf(closing);
      if (closeAt >= 0) {
        const before = chunk.slice(0, closeAt).trim();
        if (before) collected.push(before);
        const tex = wrapMathEnvironment(env[1], collected.join('\n'));
        const after = chunk.slice(closeAt + closing.length).trim();
        if (after) {
          lines[i] = after;
          return { tex, next: i, keepLine: true };
        }
        return { tex, next: i + 1 };
      }
      if (chunk.trim()) collected.push(chunk);
      i += 1;
    }
    return { tex: wrapMathEnvironment(env[1], collected.join('\n')), next: lines.length };
  }
  const paired = trimmed.startsWith('$$') ? '$$' : (trimmed.startsWith('\\[') ? '\\]' : '');
  if (!paired) return null;
  const opening = paired === '$$' ? '$$' : '\\[';
  let remainder = trimmed.slice(opening.length);
  const collected = [];
  let i = start;
  while (true) {
    const closeAt = findClosingDelimiter(remainder, paired, 0);
    if (closeAt >= 0) {
      const before = remainder.slice(0, closeAt).trim();
      if (before) collected.push(before);
      const after = remainder.slice(closeAt + paired.length).trim();
      if (after) {
        lines[i] = after;
        return { tex: collected.join('\n'), next: i, keepLine: true };
      }
      return { tex: collected.join('\n'), next: i + 1 };
    }
    if (remainder.trim()) collected.push(remainder.trim());
    i += 1;
    if (i >= lines.length) return { tex: collected.join('\n'), next: lines.length };
    remainder = lines[i];
  }
}

function renderMarkdown(text) {
  const source = String(text == null ? '' : text).replace(/\r\n?/g, '\n').replace(/\u0000/g, '');
  const lines = source.split('\n');
  const out = [];
  const listStack = [];
  let para = [];
  let i = 0;

  const flushPara = () => {
    if (para.length) {
      out.push(`<p>${para.map(renderInline).join('<br>')}</p>`);
      para = [];
    }
  };
  const closeListFrame = () => {
    const frame = listStack.pop();
    if (!frame) return;
    if (frame.liOpen) out.push('</li>');
    out.push(`</${frame.type}>`);
  };
  const closeLists = () => {
    while (listStack.length) closeListFrame();
  };

  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(/^\s{0,3}(`{3,}|~{3,})[ \t]*([^\s`]*)[^\n]*$/);
    if (fence) {
      flushPara();
      closeLists();
      const marker = fence[1][0];
      const minLen = fence[1].length;
      const lang = fence[2] || '';
      const codeLines = [];
      i += 1;
      while (i < lines.length) {
        const close = lines[i].match(/^\s{0,3}(`{3,}|~{3,})\s*$/);
        if (close && close[1][0] === marker && close[1].length >= minLen) {
          i += 1;
          break;
        }
        codeLines.push(lines[i]);
        i += 1;
      }
      out.push(
        `<div class="md-codeblock"><div class="md-code-head"><span class="md-lang">${escapeHtml(lang || '代码')}</span>` +
        `<button type="button" class="md-copy-btn" data-copy-code aria-label="复制代码">复制</button></div>` +
        `<pre class="md-pre"><code>${escapeHtml(codeLines.join('\n'))}</code></pre></div>`
      );
      continue;
    }
    const mathBlock = readDisplayMathBlock(lines, i);
    if (mathBlock) {
      flushPara();
      closeLists();
      if (String(mathBlock.tex || '').trim()) {
        out.push(`<div class="md-math md-math-block">${renderMath(mathBlock.tex, true)}</div>`);
      }
      i = mathBlock.next;
      continue;
    }
    if (!line.trim()) {
      flushPara();
      i += 1;
      continue;
    }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (heading) {
      flushPara();
      closeLists();
      const level = heading[1].length;
      out.push(`<h${level} class="md-h md-h${level}">${renderInline(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }
    if (/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      flushPara();
      closeLists();
      out.push('<hr>');
      i += 1;
      continue;
    }
    if (/^\s{0,3}>\s?/.test(line)) {
      flushPara();
      closeLists();
      const quote = [];
      while (i < lines.length && /^\s{0,3}>\s?/.test(lines[i])) {
        quote.push(lines[i].replace(/^\s{0,3}>\s?/, ''));
        i += 1;
      }
      out.push(`<blockquote>${renderMarkdown(quote.join('\n'))}</blockquote>`);
      continue;
    }
    const listMatch = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
    if (listMatch) {
      flushPara();
      const indent = listMatch[1].replace(/\t/g, '    ').length;
      const ordered = /\d/.test(listMatch[2]);
      const type = ordered ? 'ol' : 'ul';
      let content = listMatch[3];
      while (listStack.length && listStack[listStack.length - 1].indent > indent) closeListFrame();
      if (listStack.length && listStack[listStack.length - 1].indent === indent
          && listStack[listStack.length - 1].type !== type) {
        closeListFrame();
      }
      if (!listStack.length || listStack[listStack.length - 1].indent < indent) {
        const startNum = ordered ? parseInt(listMatch[2], 10) : 1;
        const startAttr = ordered && startNum !== 1 ? ` start="${startNum}"` : '';
        out.push(`<${type}${startAttr}>`);
        listStack.push({ indent, type, liOpen: false });
      } else if (listStack[listStack.length - 1].liOpen) {
        out.push('</li>');
        listStack[listStack.length - 1].liOpen = false;
      }
      const frame = listStack[listStack.length - 1];
      let liClass = '';
      let prefix = '';
      const task = content.match(/^\[([ xX])\]\s+(.*)$/);
      if (task) {
        liClass = ' class="md-task"';
        prefix = `<input type="checkbox" disabled${task[1].toLowerCase() === 'x' ? ' checked' : ''}> `;
        content = task[2];
      }
      out.push(`<li${liClass}>${prefix}${renderInline(content)}`);
      frame.liOpen = true;
      i += 1;
      continue;
    }
    if (line.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      flushPara();
      closeLists();
      const header = splitTableRow(line);
      const aligns = splitTableRow(lines[i + 1]).map((cell) => (
        /^:.*:$/.test(cell) ? 'center' : /:$/.test(cell) ? 'right' : /^:/.test(cell) ? 'left' : ''
      ));
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      const alignClass = (idx) => (aligns[idx] ? ` class="md-align-${aligns[idx]}"` : '');
      const headHtml = header.map((cell, idx) => `<th${alignClass(idx)}>${renderInline(cell)}</th>`).join('');
      const bodyHtml = rows.map((row) => (
        `<tr>${header.map((_cell, idx) => `<td${alignClass(idx)}>${renderInline(row[idx] || '')}</td>`).join('')}</tr>`
      )).join('');
      out.push(
        `<div class="md-table-wrap"><table class="md-table"><thead><tr>${headHtml}</tr></thead>` +
        `${bodyHtml ? `<tbody>${bodyHtml}</tbody>` : ''}</table></div>`
      );
      continue;
    }
    closeLists();
    para.push(line.trim());
    i += 1;
  }
  flushPara();
  closeLists();
  return out.join('\n');
}

  function mount(container, options = {}) {
    if (!container) throw new Error('WKAIChat.mount 需要容器元素。');
    if (typeof container._wkAiDestroy === 'function') container._wkAiDestroy();
    container.innerHTML = '';
    container.classList.add('wk-ai-host');

    const host = resolveHost(options);
    const { state, api, notify, askConfirm, promptDialog, openMenu, copyText, refreshList, refreshProject, openSkills } = host;
    const adapter = resolveAdapter(options, api);

const CHAT = {
  loadedFor: '',
  sessionId: null,
  sessions: [],
  revision: null,
  cli: null,
  backend: null,
  completion: { files: [], skills: [], skillDetails: [] },
  preparedSkills: [],
  drafts: new Map(),
  loadSeq: 0,
  welcomeList: [],
  followBottom: true,
  hasNewWhileAway: false,
  running: false,
  run: null,
  pollTimer: null,
  pendingByRun: new Map(),
  pendingCards: new Map(),
  currentDiff: null,
  diffReturnFocus: null,
  suggestions: { open: false, items: [], index: 0, kind: '', start: 0, end: 0 },
};

    let bound = false;
    let destroyed = false;
    const cleanupFns = [];

    container.innerHTML = PANEL_TEMPLATE;
    const rootEl = container.firstElementChild;
    const overlayHolder = document.createElement('div');
    overlayHolder.innerHTML = DIFF_TEMPLATE.trim();
    const overlayEl = overlayHolder.firstElementChild;
    const modalHost = options.modalHost || document.body;
    modalHost.appendChild(overlayEl);

    if (options.legacyIds !== false) {
      const assign = (scope) => {
        scope.querySelectorAll('[data-ai]').forEach((node) => {
          const id = ID_BY_ROLE[node.dataset.ai];
          if (id) node.id = id;
        });
      };
      assign(rootEl);
      assign(overlayEl);
    }

    function chatEl(id) {
      const role = ROLE_BY_ID[id] || id;
      if (role === 'diffOverlay') return overlayEl;
      return rootEl.querySelector(`[data-ai="${role}"]`) || overlayEl.querySelector(`[data-ai="${role}"]`);
    }

    function setDiffVisible(visible) {
      if (overlayEl) overlayEl.hidden = !visible;
    }

    function updateJumpButton() {
      const button = chatEl('chat-jump');
      const box = chatEl('chat-transcript');
      if (!button || !box) return;
      const scrollable = box.scrollHeight - box.clientHeight > 24;
      const show = scrollable && (!CHAT.followBottom || CHAT.hasNewWhileAway);
      button.hidden = !show;
      button.classList.toggle('has-new', Boolean(CHAT.hasNewWhileAway));
      const label = button.querySelector('span');
      if (label) label.textContent = CHAT.hasNewWhileAway ? '有新内容' : '回到底部';
    }

    function scrollTranscript(force = false) {
      const box = chatEl('chat-transcript');
      if (!box) return;
      if (force) {
        CHAT.followBottom = true;
        CHAT.hasNewWhileAway = false;
        box.scrollTop = box.scrollHeight;
        updateJumpButton();
        return;
      }
      if (CHAT.followBottom) {
        box.scrollTop = box.scrollHeight;
        updateJumpButton();
        return;
      }
      if (box.childElementCount) {
        CHAT.hasNewWhileAway = true;
        updateJumpButton();
      }
    }

    function jumpToBottom() {
      const box = chatEl('chat-transcript');
      if (!box) return;
      CHAT.followBottom = true;
      CHAT.hasNewWhileAway = false;
      updateJumpButton();
      const reduce = typeof window.matchMedia === 'function'
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (typeof box.scrollTo === 'function' && !reduce) {
        box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' });
      } else {
        box.scrollTop = box.scrollHeight;
      }
    }

    function onTranscriptScroll() {
      const box = chatEl('chat-transcript');
      if (!box) return;
      const distance = box.scrollHeight - box.scrollTop - box.clientHeight;
      const atBottom = distance < 72;
      CHAT.followBottom = atBottom;
      if (atBottom) CHAT.hasNewWhileAway = false;
      updateJumpButton();
    }

    function resetScrollFollow() {
      CHAT.followBottom = true;
      CHAT.hasNewWhileAway = false;
      const box = chatEl('chat-transcript');
      if (box) box.scrollTop = box.scrollHeight;
      updateJumpButton();
    }

function typingDotsHtml() {
  return '<span class="typing" aria-label="正在思考"><i></i><i></i><i></i></span>';
}

function makeCopyButton(title) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'msg-action-btn';
  button.dataset.copyMsg = '1';
  button.title = title;
  button.setAttribute('aria-label', title);
  button.innerHTML = `${ICON_COPY}<span>复制</span>`;
  return button;
}

function appendUserBubble(text) {
  const wrap = document.createElement('div');
  wrap.className = 'msg user';
  const body = document.createElement('div');
  body.className = 'msg-body';
  const head = document.createElement('div');
  head.className = 'msg-head';
  const author = document.createElement('span');
  author.className = 'msg-author';
  author.textContent = '你';
  head.appendChild(author);
  const bubble = document.createElement('div');
  bubble.className = 'bubble user-bubble';
  bubble.textContent = text;
  const actions = document.createElement('div');
  actions.className = 'msg-actions';
  actions.appendChild(makeCopyButton('复制消息'));
  body.append(head, bubble, actions);
  const avatar = document.createElement('div');
  avatar.className = 'msg-avatar user-avatar';
  avatar.setAttribute('aria-hidden', 'true');
  avatar.innerHTML = ICON_USER;
  wrap.append(body, avatar);
  chatEl('chat-transcript').appendChild(wrap);
  scrollTranscript(true);
  return wrap;
}

function appendAssistantBubble(content, streaming = false) {
  const wrap = document.createElement('div');
  wrap.className = 'msg assistant' + (streaming ? ' is-streaming' : '');
  const avatar = document.createElement('div');
  avatar.className = 'msg-avatar';
  avatar.setAttribute('aria-hidden', 'true');
  avatar.innerHTML = AI_ORB_SVG;

  const body = document.createElement('div');
  body.className = 'msg-body';
  const head = document.createElement('div');
  head.className = 'msg-head';
  const author = document.createElement('span');
  author.className = 'msg-author';
  author.textContent = 'WorkKnacks AI';
  const stateEl = document.createElement('span');
  stateEl.className = 'msg-state';
  stateEl.hidden = !streaming;
  head.append(author, stateEl);

  const bubble = document.createElement('div');
  bubble.className = 'bubble assistant-bubble' + (streaming ? ' streaming' : '');

  const processEl = document.createElement('div');
  processEl.className = 'run-process';
  processEl.hidden = true;

  const thinkEl = document.createElement('details');
  thinkEl.className = 'think-card';
  thinkEl.hidden = true;
  const thinkSummary = document.createElement('summary');
  thinkSummary.className = 'think-summary';
  const thinkIcon = document.createElement('span');
  thinkIcon.className = 'think-icon';
  thinkIcon.innerHTML = ICON_THINK;
  const thinkLabelEl = document.createElement('span');
  thinkLabelEl.className = 'think-label';
  thinkLabelEl.textContent = '正在思考';
  const thinkMetaEl = document.createElement('span');
  thinkMetaEl.className = 'think-meta';
  const thinkChevron = document.createElement('span');
  thinkChevron.className = 'think-chevron';
  thinkChevron.innerHTML = ICON_CHEVRON;
  thinkSummary.append(thinkIcon, thinkLabelEl, thinkMetaEl, thinkChevron);
  const thinkBodyEl = document.createElement('div');
  thinkBodyEl.className = 'think-body msg-reasoning';
  thinkEl.append(thinkSummary, thinkBodyEl);

  const toolTraceEl = document.createElement('div');
  toolTraceEl.className = 'tool-trace';
  toolTraceEl.hidden = true;
  processEl.append(thinkEl, toolTraceEl);

  const contentEl = document.createElement('div');
  contentEl.className = 'msg-content';
  if (content) contentEl.innerHTML = renderMarkdown(content);
  else if (streaming) contentEl.innerHTML = typingDotsHtml();

  const actionsEl = document.createElement('div');
  actionsEl.className = 'msg-actions';
  actionsEl.hidden = streaming;
  actionsEl.appendChild(makeCopyButton('复制回复'));
  bubble.append(processEl, contentEl, actionsEl);
  body.append(head, bubble);
  wrap.append(avatar, body);
  chatEl('chat-transcript').appendChild(wrap);
  scrollTranscript(true);
  return {
    wrap, bubble, contentEl, processEl, thinkEl, thinkLabelEl, thinkMetaEl,
    thinkBodyEl, toolTraceEl, actionsEl, stateEl,
  };
}

function appendSystemBubble(text, level = 'info') {
  const node = document.createElement('div');
  node.className = `chat-hint ${level}`;
  node.textContent = text;
  chatEl('chat-transcript').appendChild(node);
  scrollTranscript(true);
  return node;
}

function skillDetails() {
  const raw = Array.isArray(CHAT.completion.skillDetails) ? CHAT.completion.skillDetails : [];
  if (raw.length) return raw;
  return (CHAT.completion.skills || []).map((name) => ({ name, label: name, description: '' }));
}

function skillDetail(name) {
  const key = String(name || '').toLowerCase();
  return skillDetails().find((item) => String(item.name || '').toLowerCase() === key) || null;
}

function buildWelcomePrompts() {
  if (Array.isArray(options.welcomePrompts)) {
    return options.welcomePrompts
      .map((item) => (typeof item === 'string' ? { label: item, prompt: item } : (item || null)))
      .filter((item) => item && item.label)
      .map((item) => ({
        label: String(item.label),
        prompt: String(item.prompt || item.label),
        skill: item.skill ? String(item.skill) : '',
        description: item.description ? String(item.description) : '',
      }));
  }
  if (options.welcomePrompts === false) return [];
  const details = skillDetails();
  const names = new Set(details.map((item) => String(item.name || '').toLowerCase()));
  const prompts = [{ label: '梳理项目', prompt: DEFAULT_STARTERS[0].prompt, skill: '', description: '' }];
  for (const name of ['summarize', 'polish', 'reproduce']) {
    if (names.size && !names.has(name)) continue;
    const starter = BUILTIN_SKILL_STARTERS[name];
    const detail = skillDetail(name);
    prompts.push({
      label: starter.label,
      prompt: starter.prompt,
      skill: name,
      description: detail ? detail.description : '',
    });
  }
  for (const detail of details) {
    if (prompts.length >= STARTER_LIMIT) break;
    const name = String(detail.name || '').trim();
    if (!name || BUILTIN_SKILL_STARTERS[name] || prompts.some((item) => item.skill === name)) continue;
    const label = String(detail.label || name).trim() || name;
    prompts.push({
      label,
      prompt: `请按 ${label} 的规范处理当前项目中的相关任务。`,
      skill: name,
      description: String(detail.description || ''),
    });
  }
  return prompts.filter((item) => !item.skill || !names.size || names.has(item.skill.toLowerCase()));
}

function renderWelcome() {
  const box = chatEl('chat-transcript');
  const hasProject = Boolean(state.project);
  const prompts = hasProject ? buildWelcomePrompts() : [];
  CHAT.welcomeList = prompts;
  const subtitle = hasProject
    ? '直接提问即可；用 <code>@file</code> 引用文件、<code>@skill</code> 启用工作流，也可以把文件拖进来。'
    : '从左上角打开项目文件夹后，AI 可以读取论文、解析稿和读稿并协助整理。';
  const chips = prompts.map((item, index) => (
    `<button type="button" class="welcome-prompt" data-welcome-prompt="${index}"` +
    ` title="${escapeHtml(item.description || item.prompt || '')}">` +
    `${ICON_SPARK}<span>${escapeHtml(item.label)}</span></button>`
  )).join('');
  box.innerHTML = `
    <div class="chat-welcome">
      <h2 class="welcome-title">${hasProject ? '有问题，尽管问！' : '打开项目开始对话'}</h2>
      <p class="welcome-sub">${subtitle}</p>
      ${chips ? `<div class="welcome-prompts">${chips}</div>` : ''}
    </div>
  `;
  updateJumpButton();
}

function draftKey() {
  return CHAT.sessionId || '__new__';
}

function saveDraft() {
  const input = chatEl('chat-input');
  if (!input) return;
  const text = input.value;
  const skills = CHAT.preparedSkills.slice();
  if (text.trim() || skills.length) CHAT.drafts.set(draftKey(), { text, skills });
  else CHAT.drafts.delete(draftKey());
}

function restoreDraft() {
  const input = chatEl('chat-input');
  if (!input) return;
  const draft = CHAT.drafts.get(draftKey());
  input.value = draft ? draft.text : '';
  CHAT.preparedSkills = draft ? draft.skills.slice() : [];
  renderPreparedChips();
  autoResizeInput();
  syncComposerState();
}

function insertIntoInput(text) {
  const input = chatEl('chat-input');
  if (!input.value.includes(text.trim())) {
    if (input.value && !/\s$/.test(input.value)) input.value += '\n';
    input.value += text;
  }
  input.focus();
  const end = input.value.length;
  input.setSelectionRange(end, end);
  autoResizeInput();
  syncComposerState();
  hideSuggestions();
  saveDraft();
}

function insertFile(rel) {
  const token = /\s/.test(rel) ? `@file "${rel}" ` : `@file ${rel} `;
  insertIntoInput(token);
}

function renderPreparedChips() {
  const box = chatEl('prepared-chips');
  box.innerHTML = '';
  CHAT.preparedSkills.forEach((item, index) => {
    const chip = document.createElement('span');
    chip.className = 'prep-chip';
    const icon = document.createElement('span');
    icon.className = 'prep-chip-icon';
    icon.innerHTML = ICON_SPARK;
    const label = document.createElement('span');
    label.textContent = `Skill · ${item.skill}`;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = '✕';
    remove.title = '移除这个 Skill';
    remove.addEventListener('click', () => {
      CHAT.preparedSkills.splice(index, 1);
      renderPreparedChips();
      saveDraft();
    });
    chip.append(icon, label, remove);
    box.appendChild(chip);
  });
  box.hidden = !CHAT.preparedSkills.length;
}

function prepareSkillTask(skill, prompt) {
  if (skill) {
    const key = String(skill).toLowerCase();
    if (!CHAT.preparedSkills.some((item) => String(item.skill).toLowerCase() === key)) {
      CHAT.preparedSkills.push({ skill });
    }
    renderPreparedChips();
  }
  if (prompt) insertIntoInput(prompt);
  const input = chatEl('chat-input');
  if (input) input.focus();
}

function prepareFileTask(rel, skill, prompt) {
  insertFile(rel);
  if (skill && ['summarize', 'polish', 'reproduce'].includes(skill)) {
    if (!CHAT.preparedSkills.some((item) => item.skill === skill)) {
      CHAT.preparedSkills.push({ skill });
    }
    renderPreparedChips();
  }
  if (prompt) {
    const input = chatEl('chat-input');
    if (input.value && !/\s$/.test(input.value)) input.value += '\n';
    input.value += prompt;
    input.focus();
    autoResizeInput();
    syncComposerState();
  }
  chatEl('chat-input').focus();
  chatEl('chat-input').scrollIntoView({ block: 'nearest' });
}

function autoResizeInput() {
  const input = chatEl('chat-input');
  const maxHeight = 150;
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, maxHeight)}px`;
  input.style.overflowY = input.scrollHeight > maxHeight ? 'auto' : 'hidden';
}

function syncComposerState() {
  const input = chatEl('chat-input');
  const send = chatEl('ai-send');
  if (!input || !send) return;
  const hasProject = Boolean(state.project);
  input.placeholder = hasProject ? '给 AI 发送消息…' : '打开项目后开始对话…';
  input.title = hasProject ? 'Enter 发送，Shift+Enter 换行；输入 @ 引用文件或 Skill' : '';
  send.disabled = CHAT.running || !hasProject || !input.value.trim();
  send.title = CHAT.running ? '正在处理中' : (hasProject ? '发送' : '请先打开项目');
}

function setRunningUi(running) {
  CHAT.running = running;
  const send = chatEl('ai-send');
  const cancel = chatEl('ai-cancel');
  const status = chatEl('chat-status');
  const sessionSelect = chatEl('ai-session');
  const newBtn = chatEl('ai-new');
  const composer = send.closest('.composer');
  if (composer) composer.classList.toggle('is-running', running);
  syncComposerState();
  cancel.hidden = !running;
  if (!running) {
    cancel.disabled = false;
    cancel.textContent = '停止';
    status.textContent = '';
  } else {
    status.textContent = '连接中…';
  }
  if (sessionSelect) sessionSelect.disabled = running;
  if (newBtn) newBtn.disabled = running;
}

function renderCliBadge() {
  const badge = chatEl('cli-badge');
  if (!badge) return;
  const cli = CHAT.cli;
  if (!cli) {
    badge.hidden = true;
    return;
  }
  if (cli.available) {
    badge.hidden = true;
  } else {
    badge.hidden = false;
    const label = (CHAT.backend && CHAT.backend.label) || 'CLI';
    badge.textContent = `${label} 不可用`;
    badge.title = cli.message || '';
  }
}
function renderSessionSelect() {
  const select = chatEl('ai-session');
  if (!select) return;
  const options = ['<option value="">新对话</option>'];
  for (const session of CHAT.sessions) {
    const count = session.message_count ? `（${session.message_count}）` : '';
    options.push(`<option value="${escapeHtml(session.id)}">${escapeHtml(session.title || '新会话')}${count}</option>`);
  }
  select.innerHTML = options.join('');
  select.value = CHAT.sessionId || '';
}

async function refreshSessions(selectId) {
  const res = await adapter.sessions();
  if (!res.ok) return;
  CHAT.sessions = res.sessions || [];
  CHAT.revision = res.revision || null;
  CHAT.cli = res.cli || CHAT.cli;
  CHAT.backend = res.backend || CHAT.backend;
  renderCliBadge();
  if (selectId !== undefined) CHAT.sessionId = selectId;
  if (CHAT.sessionId && !CHAT.sessions.some((item) => item.id === CHAT.sessionId)) {
    CHAT.sessionId = null;
  }
  renderSessionSelect();
}

async function refreshCompletion() {
  if (!state.project) return;
  const root = state.project.root;
  const res = await adapter.completion();
  if (destroyed || !res.ok || !state.project || state.project.root !== root) return;
  CHAT.completion = {
    files: res.files || [],
    skills: res.skills || [],
    skillDetails: Array.isArray(res.skill_details) ? res.skill_details : [],
  };
  const transcript = chatEl('chat-transcript');
  if (transcript && transcript.querySelector('.chat-welcome')) renderWelcome();
  const input = chatEl('chat-input');
  if (input && document.activeElement === input) updateSuggestions();
}

async function loadSession(sessionId) {
  hideSuggestions();
  saveDraft();
  const seq = ++CHAT.loadSeq;
  const res = await adapter.session(sessionId);
  if (destroyed || seq !== CHAT.loadSeq) return;
  if (!res.ok) {
    CHAT.sessionId = null;
    renderSessionSelect();
    restoreDraft();
    renderWelcome();
    resetScrollFollow();
    return;
  }
  CHAT.sessionId = sessionId;
  renderSessionSelect();
  restoreDraft();
  const box = chatEl('chat-transcript');
  box.innerHTML = '';
  CHAT.followBottom = true;
  CHAT.hasNewWhileAway = false;
  for (const message of res.messages || []) {
    if (message.role === 'user') {
      appendUserBubble(message.content || '');
    } else {
      const parts = appendAssistantBubble(message.content || '', false);
      if (message.automatic) parts.wrap.classList.add('automatic');
    }
  }
  if (!res.messages || !res.messages.length) {
    renderWelcome();
    resetScrollFollow();
  } else {
    scrollTranscript(true);
  }
}

async function newConversation() {
  if (CHAT.running) return;
  hideSuggestions();
  saveDraft();
  CHAT.sessionId = null;
  CHAT.loadSeq += 1;
  renderSessionSelect();
  chatEl('chat-transcript').innerHTML = '';
  restoreDraft();
  renderWelcome();
  resetScrollFollow();
  chatEl('chat-input').focus();
}

function resetForProject() {
  hideSuggestions();
  if (CHAT.run) {
    CHAT.run.active = false;
    if (CHAT.run.pollTimer) clearTimeout(CHAT.run.pollTimer);
    stopRunClock(CHAT.run);
  }
  CHAT.run = null;
  CHAT.loadSeq += 1;
  CHAT.sessionId = null;
  CHAT.sessions = [];
  CHAT.revision = null;
  CHAT.cli = null;
  CHAT.backend = null;
  CHAT.completion = { files: [], skills: [], skillDetails: [] };
  CHAT.preparedSkills = [];
  CHAT.drafts.clear();
  CHAT.welcomeList = [];
  CHAT.followBottom = true;
  CHAT.hasNewWhileAway = false;
  CHAT.pendingByRun.clear();
  CHAT.pendingCards.clear();
  CHAT.currentDiff = null;
  CHAT.diffReturnFocus = null;
  CHAT.running = false;
  setRunningUi(false);
  renderPreparedChips();
  chatEl('chat-transcript').innerHTML = '';
  chatEl('chat-input').value = '';
  autoResizeInput();
  syncComposerState();
  setDiffVisible(false);
  updateJumpButton();
}

async function loadProjectChat() {
  if (!state.project) {
    resetForProject();
    renderWelcome();
    return;
  }
  resetForProject();
  renderWelcome();
  const root = state.project.root;
  CHAT.loadedFor = root;
  refreshCompletion();
  const sessionsRes = await adapter.sessions();
  if (destroyed || !state.project || CHAT.loadedFor !== root) return;
  if (sessionsRes.ok) {
    CHAT.sessions = sessionsRes.sessions || [];
    CHAT.revision = sessionsRes.revision || null;
    CHAT.cli = sessionsRes.cli || null;
    CHAT.backend = sessionsRes.backend || null;
  }
  renderCliBadge();
  renderSessionSelect();
  const latest = CHAT.sessions[0];
  const input = chatEl('chat-input');
  const hasDraft = Boolean(input && input.value.trim());
  if (latest && !hasDraft) await loadSession(latest.id);
  ensureSessionPoll();
}

function onProjectChanged() {
  CHAT.loadedFor = '';
  loadProjectChat();
}


function hideSuggestions() {
  const box = chatEl('chat-suggest');
  if (!box) return;
  box.hidden = true;
  box.innerHTML = '';
  CHAT.suggestions.open = false;
  CHAT.suggestions.items = [];
  CHAT.suggestions.index = 0;
}

function renderSuggestions() {
  const box = chatEl('chat-suggest');
  const ctx = CHAT.suggestions;
  if (!ctx.open || !ctx.items.length) {
    box.hidden = true;
    return;
  }
  const icon = ctx.kind === 'file' ? ICON_FILE : ICON_SPARK;
  box.innerHTML = ctx.items.map((text, index) => {
    const detail = ctx.kind === 'skill' ? skillDetail(text) : null;
    const desc = detail && detail.description ? detail.description : '';
    const tip = detail && detail.label && detail.label !== text ? `${detail.label}${desc ? `：${desc}` : ''}` : desc;
    return `
    <button type="button" class="suggest-item${index === ctx.index ? ' active' : ''}" data-index="${index}"${tip ? ` title="${escapeHtml(tip)}"` : ''}>
      <span class="suggest-kind">${icon}</span>
      <span class="suggest-body">
        <span class="suggest-text">${escapeHtml(text)}</span>
        ${desc ? `<span class="suggest-desc">${escapeHtml(desc)}</span>` : ''}
      </span>
      <span class="suggest-type">${ctx.kind === 'file' ? '文件' : 'Skill'}</span>
    </button>`;
  }).join('');
  box.hidden = false;
  const active = box.querySelector('.suggest-item.active');
  if (active) active.scrollIntoView({ block: 'nearest' });
}

function updateSuggestions() {
  const input = chatEl('chat-input');
  const value = input.value;
  const cursor = input.selectionStart == null ? value.length : input.selectionStart;
  const before = value.slice(0, cursor);
  const match = before.match(/@(file|skill)(?:\s+([^@\n]*))?$/);
  if (!match) {
    hideSuggestions();
    return;
  }
  const kind = match[1];
  const fragment = String(match[2] || '').replace(/^["']|["']$/g, '').trim().toLowerCase();
  const pool = kind === 'file'
    ? (CHAT.completion.files || [])
    : ((CHAT.completion.skills || []).length
      ? CHAT.completion.skills
      : skillDetails().map((item) => item.name));
  const matches = (name) => {
    if (String(name).toLowerCase().includes(fragment)) return true;
    if (kind !== 'skill' || !fragment) return false;
    const detail = skillDetail(name);
    if (!detail) return false;
    return `${detail.label || ''} ${detail.description || ''}`.toLowerCase().includes(fragment);
  };
  const items = pool.filter(matches).slice(0, SUGGESTION_LIMIT);
  if (!items.length) {
    hideSuggestions();
    return;
  }
  const ctx = CHAT.suggestions;
  ctx.open = true;
  ctx.kind = kind;
  ctx.items = items;
  ctx.index = 0;
  ctx.start = match.index;
  ctx.end = cursor;
  renderSuggestions();
}

function acceptSuggestion(index) {
  const ctx = CHAT.suggestions;
  if (!ctx.open || !ctx.items.length) return;
  const text = ctx.items[index == null ? ctx.index : index];
  if (!text) return;
  const input = chatEl('chat-input');
  const value = input.value;
  const token = `@${ctx.kind} ${/\s/.test(text) ? `"${text}"` : text} `;
  const next = value.slice(0, ctx.start) + token + value.slice(ctx.end);
  input.value = next;
  const pos = ctx.start + token.length;
  input.setSelectionRange(pos, pos);
  hideSuggestions();
  input.focus();
  autoResizeInput();
}


function cleanStreamingOutput(text) {
  return String(text || '')
    .replace(/\n?\[WORKKNACKS_TITLE\][\s\S]*?(?:\[\/WORKKNACKS_TITLE\]|$)/g, '');
}

function updateStreamingBubble(run) {
  if (!run.contentEl) return;
  if (run.raw) {
    run.contentEl.innerHTML = renderMarkdown(cleanStreamingOutput(run.raw));
  } else {
    const hasProcess = run.processEl && !run.processEl.hidden;
    run.contentEl.innerHTML = hasProcess ? '' : typingDotsHtml();
  }
  scrollTranscript();
}

function flushRunRender(run) {
  if (run.contentDirty) {
    run.contentDirty = false;
    updateStreamingBubble(run);
  }
  if (run.thinkingDirty) {
    run.thinkingDirty = false;
    if (run.thinkBodyEl) {
      run.thinkBodyEl.innerHTML = renderMarkdown(run.thinking);
      if (CHAT.followBottom) run.thinkBodyEl.scrollTop = run.thinkBodyEl.scrollHeight;
    }
  }
}

function finishThinking(run, collapse = true) {
  if (run.thinkingDirty && run.thinkBodyEl) {
    run.thinkingDirty = false;
    run.thinkBodyEl.innerHTML = renderMarkdown(run.thinking);
  }
  if (run.thinkingActive) {
    run.thinkingMs = (run.thinkingMs || 0) + (Date.now() - run.thinkSegmentStart);
    run.thinkingActive = false;
    run.thinkSegmentStart = 0;
  }
  if (!run.thinking) return;
  run.thinkEl.classList.remove('is-live');
  run.thinkLabelEl.textContent = '已深度思考';
  run.thinkMetaEl.textContent = `用时 ${formatThinkElapsed(run.thinkingMs || 0)}`;
  if (collapse) run.thinkEl.open = false;
}

function handleThinkingDelta(run, text) {
  if (!text) return;
  beginThinking(run);
  run.thinking += text;
  run.thinkingDirty = true;
}

function toolMeta(name) {
  const key = String(name || '');
  if (TOOL_META[key]) return TOOL_META[key];
  const alias = TOOL_ALIASES[key.toLowerCase()];
  if (alias && TOOL_META[alias]) return TOOL_META[alias];
  return { label: key || '调用工具', icon: 'tool' };
}

function formatThinkElapsed(ms) {
  const totalSec = Math.max(0, ms / 1000);
  if (totalSec < 10) return `${totalSec.toFixed(1)} 秒`;
  if (totalSec < 60) return `${Math.round(totalSec)} 秒`;
  const minutes = Math.floor(totalSec / 60);
  const seconds = Math.round(totalSec % 60);
  return seconds ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`;
}

function thinkElapsedMs(run) {
  return (run.thinkingMs || 0) + (run.thinkingActive ? Date.now() - run.thinkSegmentStart : 0);
}

function stopRunClock(run) {
  if (run && run.clock) {
    clearInterval(run.clock);
    run.clock = null;
  }
}

function startRunClock(run) {
  stopRunClock(run);
  run.clock = setInterval(() => {
    if (!run.active) return;
    if (run.thinkingActive && run.thinkMetaEl) {
      run.thinkMetaEl.textContent = formatThinkElapsed(thinkElapsedMs(run));
    }
  }, 100);
}

function setRunPhase(run, phase) {
  run.phase = phase;
  if (run.stateEl) {
    run.stateEl.hidden = false;
    run.stateEl.innerHTML = `<i class="live-dot"></i><span>${RUN_PHASE_TEXT[phase] || '处理中'}</span>`;
  }
  const statusText = {
    connecting: '连接中…',
    thinking: '正在思考…',
    tools: '正在调用工具…',
    answering: '正在回答…',
  }[phase];
  const status = chatEl('chat-status');
  if (status && statusText && CHAT.running) status.textContent = statusText;
}

function beginThinking(run) {
  run.processEl.hidden = false;
  run.thinkEl.hidden = false;
  if (!run.thinkingActive) {
    run.thinkingActive = true;
    run.thinkSegmentStart = Date.now();
    run.thinkEl.open = true;
  }
  run.thinkEl.classList.add('is-live');
  run.thinkLabelEl.textContent = '正在思考';
  run.thinkMetaEl.textContent = formatThinkElapsed(thinkElapsedMs(run));
  setRunPhase(run, 'thinking');
}

function handleToolStart(run, event) {
  const id = String(event.id || '').trim();
  if (!id) return;
  run.processEl.hidden = false;
  run.toolTraceEl.hidden = false;
  let item = run.tools.get(id);
  if (!item) {
    const meta = toolMeta(event.name);
    const row = document.createElement('div');
    row.className = 'tool-chip is-running';
    row.dataset.toolKind = meta.icon;
    const icon = document.createElement('span');
    icon.className = 'tool-ico';
    icon.innerHTML = TOOL_ICON_SVGS[meta.icon] || TOOL_ICON_SVGS.tool;
    const text = document.createElement('span');
    text.className = 'tool-text';
    const label = document.createElement('span');
    label.className = 'tool-label';
    label.textContent = meta.label;
    const detail = document.createElement('span');
    detail.className = 'tool-detail';
    detail.hidden = true;
    text.append(label, detail);
    const state = document.createElement('span');
    state.className = 'tool-state';
    state.innerHTML = '<i class="tool-spinner"></i>';
    row.append(icon, text, state);
    run.toolTraceEl.appendChild(row);
    item = { el: row, labelEl: label, detailEl: detail, stateEl: state, name: event.name || '' };
    run.tools.set(id, item);
    if (run.phase !== 'tools') setRunPhase(run, 'tools');
    scrollTranscript();
  } else if (event.name && !item.name) {
    item.name = event.name;
    item.labelEl.textContent = toolMeta(event.name).label;
  }
  if (run.thinkingActive || run.thinkEl.classList.contains('is-live')) finishThinking(run, true);
}

function handleToolInput(run, event) {
  const id = String(event.id || '').trim();
  if (!id) return;
  if (!run.tools.has(id)) handleToolStart(run, event);
  const item = run.tools.get(id);
  if (!item) return;
  const summary = String(event.summary || '').trim();
  if (summary) {
    item.detailEl.textContent = summary;
    item.detailEl.hidden = false;
    item.detailEl.title = summary;
  }
  scrollTranscript();
}

function handleToolResult(run, event) {
  const id = String(event.id || '').trim();
  if (!id) return;
  if (!run.tools.has(id)) handleToolStart(run, event);
  const item = run.tools.get(id);
  if (!item) return;
  const failed = Boolean(event.is_error);
  item.el.classList.remove('is-running');
  item.el.classList.add(failed ? 'is-error' : 'is-done');
  item.stateEl.innerHTML = failed ? ICON_ALERT : ICON_CHECK;
  if (event.summary) item.el.title = event.summary;
}

function applyRunEvent(run, event) {
  if (!event || !event.type) return null;
  if (event.type === 'thinking_delta') {
    handleThinkingDelta(run, event.text || '');
    return null;
  }
  if (event.type === 'thinking_end') {
    if (run.thinkingActive || run.thinkEl.classList.contains('is-live')) finishThinking(run, true);
    return null;
  }
  if (event.type === 'text') {
    if (run.thinkingActive || run.thinkEl.classList.contains('is-live')) finishThinking(run, true);
    run.raw += event.text || '';
    run.contentDirty = true;
    if (run.phase !== 'answering') setRunPhase(run, 'answering');
    return null;
  }
  if (event.type === 'tool_start') {
    handleToolStart(run, event);
    return null;
  }
  if (event.type === 'tool_input') {
    handleToolInput(run, event);
    return null;
  }
  if (event.type === 'tool_result') {
    handleToolResult(run, event);
    return null;
  }
  if (event.type === 'done' || event.type === 'cancelled' || event.type === 'error') return event;
  return null;
}

function hasRunPartial(run) {
  return Boolean(run.raw || run.thinking || (run.tools && run.tools.size));
}

function appendPendingCard(runId, changes) {
  const card = document.createElement('div');
  card.className = 'pending-card';
  const info = document.createElement('div');
  info.className = 'pending-info';
  const title = document.createElement('strong');
  title.textContent = `${changes.length} 个文件待写回`;
  const detail = document.createElement('span');
  const names = changes.slice(0, 3).map((change) => change.relative_path).join('、');
  detail.textContent = names + (changes.length > 3 ? ` 等` : '');
  info.append(title, detail);
  const buttons = document.createElement('div');
  buttons.className = 'pending-btns';
  const view = document.createElement('button');
  view.type = 'button';
  view.className = 'primary';
  view.textContent = '查看';
  view.addEventListener('click', () => {
    const list = CHAT.pendingByRun.get(runId);
    if (list) showDiffModal(runId, list);
  });
  const drop = document.createElement('button');
  drop.type = 'button';
  drop.className = 'ghost danger-text';
  drop.textContent = '放弃';
  drop.addEventListener('click', () => discardPending(runId));
  buttons.append(view, drop);
  card.append(info, buttons);
  CHAT.pendingByRun.set(runId, changes);
  CHAT.pendingCards.set(runId, card);
  chatEl('chat-transcript').appendChild(card);
  scrollTranscript(true);
}

function removePendingCard(runId) {
  const card = CHAT.pendingCards.get(runId);
  if (card) card.remove();
  CHAT.pendingCards.delete(runId);
  CHAT.pendingByRun.delete(runId);
}

async function discardPending(runId) {
  await adapter.discard(runId);
  removePendingCard(runId);
  if (CHAT.currentDiff && CHAT.currentDiff.runId === runId) closeDiffModal(true);
  notify('已放弃', 'info');
}

async function sendMessage() {
  if (CHAT.running) return;
  const input = chatEl('chat-input');
  const message = input.value.trim();
  if (!message) {
    notify('请输入内容', 'warning');
    input.focus();
    return;
  }
  if (!state.project) {
    notify('请先打开项目', 'warning');
    return;
  }
  const extraSkills = CHAT.preparedSkills.map((item) => item.skill);
  const run = {
    id: '',
    after: 0,
    raw: '',
    wrap: null,
    bubble: null,
    contentEl: null,
    pollTimer: null,
    clock: null,
    active: true,
    sessionId: CHAT.sessionId,
    phase: 'connecting',
    thinking: '',
    thinkingMs: 0,
    thinkingActive: false,
    thinkSegmentStart: 0,
    contentDirty: false,
    thinkingDirty: false,
    tools: new Map(),
  };
  input.value = '';
  autoResizeInput();
  hideSuggestions();
  CHAT.preparedSkills = [];
  renderPreparedChips();
  saveDraft();
  syncComposerState();
  const welcome = chatEl('chat-transcript').querySelector('.chat-welcome');
  if (welcome) welcome.remove();
  const userWrap = appendUserBubble(message);
  const parts = appendAssistantBubble('', true);
  Object.assign(run, parts);
  CHAT.run = run;
  setRunningUi(true);
  startRunClock(run);
  setRunPhase(run, 'connecting');

  const res = await adapter.run({
    message,
    session_id: CHAT.sessionId,
    extra_skills: extraSkills,
  });
  if (destroyed || CHAT.run !== run) {
    if (res.ok && res.run && res.run.id) {
      try {
        const pending = adapter.cancel(res.run.id);
        if (pending && typeof pending.catch === 'function') pending.catch(() => {});
      } catch (_) { /* ignore */ }
    }
    return;
  }
  if (!res.ok) {
    run.active = false;
    stopRunClock(run);
    run.wrap.remove();
    if (userWrap) userWrap.remove();
    CHAT.run = null;
    setRunningUi(false);
    if (!input.value.trim()) {
      input.value = message;
      autoResizeInput();
    }
    if (!CHAT.preparedSkills.length && extraSkills.length) {
      CHAT.preparedSkills = extraSkills.map((skill) => ({ skill }));
      renderPreparedChips();
    }
    saveDraft();
    syncComposerState();
    appendSystemBubble(`失败：${res.message || ''}`, 'error');
    return;
  }
  run.id = res.run.id;
  run.sessionId = res.run.session_id || CHAT.sessionId;
  chatEl('chat-status').textContent = '处理中…';
  pollRun(run);
}

async function pollRun(run) {
  if (!run.active) return;
  const res = await adapter.runStatus(run.id, run.after);
  if (!run.active) return;
  if (!res.ok) {
    finishRunError(run, res.message || '状态获取失败');
    return;
  }
  run.after = res.next == null ? run.after : res.next;
  let terminal = null;
  for (const event of res.events || []) {
    const done = applyRunEvent(run, event);
    if (done) terminal = done;
  }
  if (terminal) {
    handleTerminal(run, terminal);
    return;
  }
  flushRunRender(run);
  run.pollTimer = setTimeout(() => pollRun(run), 120);
}

function finishRunError(run, message) {
  run.active = false;
  if (run.pollTimer) clearTimeout(run.pollTimer);
  run.pollTimer = null;
  stopRunClock(run);
  if (hasRunPartial(run)) finalizeBubble(run);
  else run.wrap.remove();
  CHAT.run = null;
  setRunningUi(false);
  appendSystemBubble(`失败：${message}`, 'error');
  refreshSessions(CHAT.sessionId);
}

function finalizeBubble(run, placeholder = '（无回复）') {
  run.wrap.classList.remove('automatic', 'is-streaming');
  run.bubble.classList.remove('streaming');
  stopRunClock(run);
  if (run.thinking) finishThinking(run, true);
  if (run.processEl) {
    // Intermediate reasoning and tool traces are only shown while running;
    // the final bubble keeps the answer itself.
    run.processEl.remove();
    run.processEl.hidden = true;
  }
  if (run.stateEl) {
    run.stateEl.hidden = true;
    run.stateEl.innerHTML = '';
  }
  if (run.tools) {
    for (const item of run.tools.values()) {
      if (item.el.classList.contains('is-running')) {
        item.el.classList.remove('is-running');
        item.el.classList.add('is-done');
        item.stateEl.innerHTML = ICON_CHECK;
      }
    }
  }
  if (run.raw) run.contentEl.innerHTML = renderMarkdown(run.raw);
  else run.contentEl.textContent = placeholder;
  if (run.actionsEl) run.actionsEl.hidden = false;
  scrollTranscript();
}

function handleTerminal(run, event) {
  run.active = false;
  if (run.pollTimer) clearTimeout(run.pollTimer);
  run.pollTimer = null;
  CHAT.run = null;
  setRunningUi(false);
  if (event.type === 'done') {
    const output = event.output || '';
    if (output) run.raw = output;
    finalizeBubble(run);
    if (event.session_id) {
      CHAT.sessionId = event.session_id;
      run.sessionId = event.session_id;
    }
    const blocked = event.blocked_changes || [];
    if (blocked.length) {
      const names = blocked.slice(0, 8).map((item) => item.relative_path).join('、');
      const more = blocked.length > 8 ? ` 等` : '';
      appendSystemBubble(`未纳入改动：${names}${more}`, 'warning');
    }
    const pending = event.pending_changes || [];
    if (pending.length) {
      appendPendingCard(run.id, pending);
      showDiffModal(run.id, pending);
    }
    refreshSessions(CHAT.sessionId);
    refreshCompletion();
    scrollTranscript();
    return;
  }
  if (event.type === 'cancelled') {
    stopRunClock(run);
    if (hasRunPartial(run)) finalizeBubble(run, '（已取消）');
    else run.wrap.remove();
    chatEl('chat-status').textContent = '已取消';
    appendSystemBubble('已取消', 'warning');
    refreshSessions(CHAT.sessionId);
    refreshCompletion();
    return;
  }
  if (event.type === 'error') {
    stopRunClock(run);
    if (hasRunPartial(run)) finalizeBubble(run);
    else run.wrap.remove();
    const message = event.message || '任务失败';
    appendSystemBubble(`失败：${message}`, 'error');
    refreshSessions(CHAT.sessionId);
  }
}

async function cancelRun() {
  const run = CHAT.run;
  if (!run || !run.id) return;
  const button = chatEl('ai-cancel');
  button.disabled = true;
  button.textContent = '正在停止…';
  chatEl('chat-status').textContent = '正在停止…';
  const res = await adapter.cancel(run.id);
  if (!res.ok) {
    if (CHAT.run === run) {
      button.disabled = false;
      button.textContent = '停止';
      chatEl('chat-status').textContent = '处理中…';
    }
    notify(res.message || '停止失败。', 'error');
  }
}


function renderDiff(diffText) {
  const lines = String(diffText || '').replace(/\r\n/g, '\n').split('\n');
  return lines.map((line) => {
    let cls = 'd';
    if (line.startsWith('+++') || line.startsWith('---')) cls = 'meta';
    else if (line.startsWith('@@')) cls = 'hunk';
    else if (line.startsWith('+')) cls = 'add';
    else if (line.startsWith('-')) cls = 'del';
    return `<span class="diff-line ${cls}">${escapeHtml(line) || ' '}</span>`;
  }).join('');
}

function showDiffModal(runId, changes) {
  const active = document.activeElement;
  CHAT.diffReturnFocus = active && active !== document.body ? active : null;
  CHAT.currentDiff = { runId, changes, applying: false, discarding: false };
  const names = changes.slice(0, 4).map((change) => change.relative_path).join('、');
  chatEl('diff-note').textContent = `${changes.length} 个文件 · ${names}${changes.length > 4 ? '…' : ''}`;
  chatEl('diff-body').innerHTML = changes.map((change) => {
    const kind = change.kind || 'modify';
    const label = ({ create: '新建', modify: '修改', delete: '删除', blocked: '阻止' })[kind] || kind;
    const cls = kind === 'delete' || kind === 'blocked' ? 'bad' : kind === 'create' ? 'ok' : 'warn';
    return `
      <div class="diff-file">
        <div class="diff-file-head">
          <span class="chip ${cls}">${escapeHtml(label)}</span>
          <strong>${escapeHtml(change.relative_path)}</strong>
          ${change.reason ? `<span class="muted diff-reason">${escapeHtml(change.reason)}</span>` : ''}
        </div>
        <pre class="diff-text">${renderDiff(change.diff || '')}</pre>
      </div>
    `;
  }).join('');
  const applyBtn = chatEl('diff-apply');
  applyBtn.disabled = false;
  applyBtn.textContent = '写回';
  const discardBtn = chatEl('diff-discard');
  discardBtn.disabled = false;
  discardBtn.textContent = '放弃';
  setDiffVisible(true);
  const modal = chatEl('diffModal');
  if (modal) modal.focus();
}

function closeDiffModal(force = false) {
  const diff = CHAT.currentDiff;
  if (!force && diff && (diff.applying || diff.discarding)) return;
  setDiffVisible(false);
  CHAT.currentDiff = null;
  const target = CHAT.diffReturnFocus;
  CHAT.diffReturnFocus = null;
  if (target && document.contains(target) && typeof target.focus === 'function') target.focus();
}

async function applyDiff() {
  const diff = CHAT.currentDiff;
  if (!diff || diff.applying || diff.discarding) return;
  diff.applying = true;
  const applyBtn = chatEl('diff-apply');
  const discardBtn = chatEl('diff-discard');
  const closeBtn = chatEl('diff-close');
  applyBtn.disabled = true;
  discardBtn.disabled = true;
  if (closeBtn) closeBtn.disabled = true;
  applyBtn.textContent = '写回并复现…';
  try {
    const res = await adapter.apply(diff.runId);
    if (!res.ok) return;
    removePendingCard(diff.runId);
    closeDiffModal(true);
    const rep = res.reproduce || {};
    const failures = (rep.scripts || []).filter((item) => !item.ok);
    const buildErrors = rep.build_errors || [];
    if (failures.length || buildErrors.length) {
      const first = failures.length
        ? `${failures[0].script}: ${String(failures[0].output || '').slice(-600)}`
        : `${buildErrors[0].source || 'read.tex'}: ${String(buildErrors[0].error || '').slice(-600)}`;
      notify(`${res.message || '已写回'}；${first}`, 'warning');
    } else {
      notify(res.message || '已写回', 'success');
    }
    refreshCompletion();
    await refreshSessions(CHAT.sessionId);
    await refreshList();
    await refreshProject();
  } finally {
    diff.applying = false;
    applyBtn.disabled = false;
    applyBtn.textContent = '写回';
    discardBtn.disabled = false;
    if (closeBtn) closeBtn.disabled = false;
  }
}

async function discardDiff() {
  const diff = CHAT.currentDiff;
  if (!diff || diff.applying || diff.discarding) { if (!diff) closeDiffModal(); return; }
  diff.discarding = true;
  const applyBtn = chatEl('diff-apply');
  const discardBtn = chatEl('diff-discard');
  const closeBtn = chatEl('diff-close');
  applyBtn.disabled = true;
  discardBtn.disabled = true;
  if (closeBtn) closeBtn.disabled = true;
  try {
    await adapter.discard(diff.runId);
    removePendingCard(diff.runId);
    closeDiffModal(true);
    notify('已放弃', 'info');
  } finally {
    diff.discarding = false;
    applyBtn.disabled = false;
    discardBtn.disabled = false;
    if (closeBtn) closeBtn.disabled = false;
  }
}


async function renameCurrentSession() {
  if (!CHAT.sessionId) return;
  const current = CHAT.sessions.find((item) => item.id === CHAT.sessionId);
  const value = await promptDialog({ title: '重命名对话', value: current ? current.title : '', okText: '保存' });
  if (value === null) return;
  const title = value.trim();
  if (!title) return;
  const res = await adapter.renameSession(CHAT.sessionId, title);
  if (!res.ok) return;
  await refreshSessions(CHAT.sessionId);
  notify('已重命名', 'success');
}

async function deleteCurrentSession() {
  if (!CHAT.sessionId) return;
  const current = CHAT.sessions.find((item) => item.id === CHAT.sessionId);
  const ok = await askConfirm({
    title: '删除对话',
    message: `删除${current ? `「${current.title}」` : '当前对话'}？`,
    okText: '删除',
    danger: true,
  });
  if (!ok) return;
  const res = await adapter.deleteSession(CHAT.sessionId);
  if (!res.ok) return;
  CHAT.drafts.delete(CHAT.sessionId);
  CHAT.sessionId = null;
  CHAT.loadSeq += 1;
  hideSuggestions();
  await refreshSessions(null);
  chatEl('chat-transcript').innerHTML = '';
  restoreDraft();
  renderWelcome();
  resetScrollFollow();
  notify(res.message || '已删除', 'success');
}

async function undoLastAI() {
  const stateRes = await adapter.undoState();
  if (!stateRes.ok) return;
  if (!stateRes.available) {
    notify(stateRes.already_undone ? '已撤销' : '没有可撤销的写回', 'info');
    return;
  }
  const ok = await askConfirm({
    title: '撤销 AI 写回',
    message: '恢复写回前的文件？',
    okText: '撤销',
    danger: true,
  });
  if (!ok) return;
  const res = await adapter.undo();
  if (!res.ok) return;
  notify(res.message || `已撤销 ${(res.restored || []).length} 个文件`, 'success');
  refreshCompletion();
  refreshSessions(CHAT.sessionId);
  await refreshList();
  await refreshProject();
}

function openMoreMenu(event) {
  const button = event.currentTarget;
  const rect = button.getBoundingClientRect();
  const hasSession = Boolean(CHAT.sessionId);
  openMenu(rect.left - 140, rect.bottom + 6, [
    { label: '重命名', disabled: !hasSession, action: renameCurrentSession },
    { label: '删除对话', disabled: !hasSession, danger: true, action: deleteCurrentSession },
    { sep: true },
    { label: '撤销上次写回', action: undoLastAI },
  ]);
}


function ensureSessionPoll() {
  if (CHAT.pollTimer) return;
  CHAT.pollTimer = setInterval(async () => {
    if (!state.project || CHAT.running) return;
    const res = await adapter.sessions();
    if (!res.ok) return;
    const previousRevision = (CHAT.revision || []).join(':');
    const nextRevision = (res.revision || []).join(':');
    const previousLatest = CHAT.sessions[0] ? CHAT.sessions[0].id : null;
    CHAT.sessions = res.sessions || [];
    CHAT.revision = res.revision || null;
    CHAT.cli = res.cli || CHAT.cli;
    CHAT.backend = res.backend || CHAT.backend;
    renderCliBadge();
    if (previousRevision === nextRevision) return;
    renderSessionSelect();
    const latest = CHAT.sessions[0];
    if (CHAT.sessionId && !CHAT.sessions.some((item) => item.id === CHAT.sessionId)) {
      saveDraft();
      CHAT.sessionId = null;
      CHAT.loadSeq += 1;
      renderSessionSelect();
      renderWelcome();
      resetScrollFollow();
      syncComposerState();
    } else if (!CHAT.sessionId && latest && latest.id !== previousLatest) {
      const input = chatEl('chat-input');
      if (!(input && input.value.trim())) loadSession(latest.id);
    }
  }, 7000);
}

function flashCopied(button) {
  if (!button || button.dataset.flashing) return;
  const label = button.querySelector('span') || button;
  const original = label.textContent || '复制';
  button.dataset.flashing = '1';
  button.classList.add('copied');
  label.textContent = '已复制';
  setTimeout(() => {
    label.textContent = original;
    button.classList.remove('copied');
    delete button.dataset.flashing;
  }, 1400);
}

function initChat() {
  if (bound) {
    loadProjectChat();
    return;
  }
  bound = true;

  const transcript = chatEl('chat-transcript');
  transcript.addEventListener('click', async (event) => {
    const welcomeBtn = event.target.closest('[data-welcome-prompt]');
    if (welcomeBtn) {
      const item = CHAT.welcomeList[Number(welcomeBtn.dataset.welcomePrompt)];
      if (item) {
        prepareSkillTask(item.skill || '', item.prompt || '');
        saveDraft();
      }
      return;
    }
    const codeBtn = event.target.closest('[data-copy-code]');
    if (codeBtn) {
      const code = codeBtn.closest('.md-codeblock')?.querySelector('pre code');
      if (!code) return;
      if (await copyText(code.textContent || '')) flashCopied(codeBtn);
      else notify('复制失败，请手动选择代码复制。', 'warning');
      return;
    }
    const copyBtn = event.target.closest('[data-copy-msg]');
    if (copyBtn) {
      const message = copyBtn.closest('.msg');
      const content = message?.querySelector('.msg-content, .user-bubble');
      if (!content) return;
      if (await copyText(content.innerText || content.textContent || '')) flashCopied(copyBtn);
      else notify('复制失败，请手动选择内容复制。', 'warning');
    }
  });
  transcript.addEventListener('scroll', onTranscriptScroll, { passive: true });
  cleanupFns.push(() => transcript.removeEventListener('scroll', onTranscriptScroll));

  chatEl('chat-jump').addEventListener('click', jumpToBottom);
  chatEl('ai-new').addEventListener('click', newConversation);
  chatEl('ai-skills').addEventListener('click', () => openSkills());
  chatEl('ai-more').addEventListener('click', openMoreMenu);
  chatEl('ai-session').addEventListener('change', (event) => {
    const value = event.target.value;
    if (!value) newConversation();
    else loadSession(value).catch(() => {});
  });
  chatEl('ai-send').addEventListener('click', sendMessage);
  chatEl('ai-cancel').addEventListener('click', cancelRun);
  chatEl('diff-close').addEventListener('click', () => closeDiffModal());
  chatEl('diff-apply').addEventListener('click', applyDiff);
  chatEl('diff-discard').addEventListener('click', discardDiff);
  const diffOverlay = chatEl('diff-overlay');
  diffOverlay.addEventListener('click', (event) => {
    if (event.target === diffOverlay) closeDiffModal();
  });
  const onDiffKeyDown = (event) => {
    if (diffOverlay.hidden) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeDiffModal();
      return;
    }
    if (event.key !== 'Tab') return;
    const modal = chatEl('diffModal');
    if (!modal) return;
    const focusables = Array.from(modal.querySelectorAll(
      'button:not([disabled]), [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
    ));
    if (!focusables.length) {
      event.preventDefault();
      modal.focus();
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === modal)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  };
  diffOverlay.addEventListener('keydown', onDiffKeyDown);
  cleanupFns.push(() => diffOverlay.removeEventListener('keydown', onDiffKeyDown));

  const pane = container;
  const onPane = (type, fn) => {
    pane.addEventListener(type, fn);
    cleanupFns.push(() => pane.removeEventListener(type, fn));
  };
  const internalDragType = 'application/x-workknacks-file';
  const dragTypes = (event) => {
    const types = event.dataTransfer && event.dataTransfer.types;
    return types ? Array.from(types).map((item) => String(item).toLowerCase()) : [];
  };
  let dragDepth = 0;
  const clearDrop = () => {
    dragDepth = 0;
    pane.classList.remove('chat-drop');
  };
  onPane('dragenter', (event) => {
    if (!dragTypes(event).includes(internalDragType)) return;
    event.preventDefault();
    dragDepth += 1;
    pane.classList.add('chat-drop');
  });
  onPane('dragover', (event) => {
    const types = dragTypes(event);
    if (types.includes(internalDragType)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
      return;
    }
    if (types.includes('files')) {
      event.preventDefault();
      event.dataTransfer.dropEffect = 'none';
    }
  });
  onPane('dragleave', (event) => {
    if (!dragTypes(event).includes(internalDragType)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) pane.classList.remove('chat-drop');
  });
  onPane('drop', (event) => {
    const types = dragTypes(event);
    if (types.includes(internalDragType)) {
      event.preventDefault();
      const rel = (event.dataTransfer.getData(internalDragType)
        || event.dataTransfer.getData('text/plain') || '').trim();
      clearDrop();
      if (rel) {
        insertFile(rel);
        notify(`已引用：${rel}`, 'success');
      }
      return;
    }
    if (types.includes('files')) {
      event.preventDefault();
      clearDrop();
      notify('请从文件列表拖入项目文件。', 'warning');
    }
  });

  const input = chatEl('chat-input');
  input.addEventListener('input', () => {
    autoResizeInput();
    syncComposerState();
    updateSuggestions();
  });
  input.addEventListener('click', updateSuggestions);
  input.addEventListener('keydown', (event) => {
    if (event.isComposing || event.keyCode === 229) return;
    const ctx = CHAT.suggestions;
    if (ctx.open) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        ctx.index = (ctx.index + 1) % ctx.items.length;
        renderSuggestions();
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        ctx.index = (ctx.index - 1 + ctx.items.length) % ctx.items.length;
        renderSuggestions();
        return;
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault();
        acceptSuggestion();
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        hideSuggestions();
        return;
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      sendMessage();
    } else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      sendMessage();
    }
  });
  const suggestBox = chatEl('chat-suggest');
  suggestBox.addEventListener('mousedown', (event) => event.preventDefault());
  suggestBox.addEventListener('click', (event) => {
    const button = event.target.closest('.suggest-item');
    if (button) acceptSuggestion(Number(button.dataset.index));
  });
  const onDocMouseDown = (event) => {
    if (!CHAT.suggestions.open) return;
    if (event.target === input || suggestBox.contains(event.target)) return;
    hideSuggestions();
  };
  document.addEventListener('mousedown', onDocMouseDown);
  cleanupFns.push(() => document.removeEventListener('mousedown', onDocMouseDown));
  input.addEventListener('blur', () => {
    setTimeout(() => {
      if (CHAT.suggestions.open && !suggestBox.matches(':hover')) hideSuggestions();
    }, 120);
  });

  autoResizeInput();
  syncComposerState();
  if (options.autoFocus) input.focus();
  loadProjectChat();
}


    function destroy() {
      if (destroyed) return;
      destroyed = true;
      bound = false;
      CHAT.loadSeq += 1;
      cleanupFns.splice(0).forEach((fn) => { try { fn(); } catch (_) { /* ignore */ } });
      if (CHAT.pollTimer) { clearInterval(CHAT.pollTimer); CHAT.pollTimer = null; }
      if (CHAT.run) {
        if (CHAT.run.pollTimer) clearTimeout(CHAT.run.pollTimer);
        stopRunClock(CHAT.run);
        CHAT.run.active = false;
        CHAT.run = null;
      }
      CHAT.diffReturnFocus = null;
      hideSuggestions();
      if (overlayEl && overlayEl.parentNode) overlayEl.remove();
      if (rootEl && rootEl.parentNode) rootEl.remove();
      container.classList.remove('wk-ai-host', 'chat-drop');
      if (container._wkAiDestroy === destroy) delete container._wkAiDestroy;
    }

    const instance = {
      init: initChat,
      onProjectChanged,
      prepareFileTask,
      insertFile,
      refreshCompletion,
      loadProjectChat,
      scrollToBottom: jumpToBottom,
      setInput(text) {
        const input = chatEl('chat-input');
        if (!input) return;
        input.value = String(text ?? '');
        autoResizeInput();
        syncComposerState();
        saveDraft();
      },
      focus() {
        const input = chatEl('chat-input');
        if (input) input.focus();
      },
      destroy,
    };
    container._wkAiDestroy = destroy;
    return instance;
  }

  const WKAIChat = {
    mount,
    registerAdapter,
    renderMarkdown,
    renderInline,
    renderMath,
  };
  if (typeof window !== 'undefined') window.WKAIChat = WKAIChat;
  if (typeof module !== 'undefined' && module.exports) module.exports = WKAIChat;
})();
