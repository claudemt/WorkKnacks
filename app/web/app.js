const $ = (id) => document.getElementById(id);

const state = {
  project: null,
  lastProject: '',
  rel: '',
  query: '',
  listing: null,
  textExts: new Set(),
  searchTimer: null,
  askResolve: null,
  promptResolve: null,
  menuEl: null,
  maxPane: null,
  activeDoc: null,
  selected: null,
  fileClipboard: null,
  picking: false,
  info: null,
  parse: null,
  translate: null,
  batch: null,
  skills: { items: [], active: null, dirty: false },
  docsCache: null,
};

function show(el, on = true) {
  const node = typeof el === 'string' ? $(el) : el;
  if (node) node.hidden = !on;
}

function escapeHtml(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function clipText(text, max = 80) {
  const value = String(text == null ? '' : text);
  return value.length > max ? value.slice(0, max - 1) + '…' : value;
}

function notify(message, level = 'error') {
  const text = String(message == null ? '' : message).trim();
  if (!text) return;
  floating.message(text, level);
}

function qs(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== '') search.set(key, value);
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

async function api(path, body = null, opts = {}) {
  const { silent = false, timeout = 60000 } = opts;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  const init = {
    method: body === null ? 'GET' : 'POST',
    headers: {},
    credentials: 'same-origin',
    cache: 'no-store',
    signal: controller.signal,
  };
  if (body !== null) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    clearTimeout(timer);
    const message = error && error.name === 'AbortError'
      ? '请求超时，请稍后重试。'
      : '无法连接本地服务。';
    if (!silent) notify(message, 'error');
    return { ok: false, message };
  }
  clearTimeout(timer);
  let data = null;
  try {
    data = await response.json();
  } catch (_) {
    data = null;
  }
  if (response.status === 401) {
    notify('会话已更新，正在刷新…', 'info');
    setTimeout(() => location.reload(), 350);
    return { ok: false, message: '未授权的本地请求' };
  }
  if (!response.ok) {
    const message = (data && (data.message || data.msg || data.detail)) || `请求失败（${response.status}）`;
    if (!silent) notify(message, 'error');
    return { ok: false, message, status: response.status };
  }
  if (data && data.ok === false) {
    if (!silent) notify(data.message || data.msg || '操作失败。', 'error');
  }
  return data || { ok: false, message: '服务返回了空响应。' };
}

async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_) {   }
  const area = document.createElement('textarea');
  area.value = text;
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
  area.remove();
  return ok;
}

function downloadText(filename, content, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}


function askConfirm(options = {}) {
  const { title = '确认', message = '', okText = '确定', cancelText = '取消', danger = false } = options;
  return new Promise((resolve) => {
    if (state.askResolve) {
      const previous = state.askResolve;
      state.askResolve = null;
      previous(false);
    }
    state.askResolve = resolve;
    $('ask-title').textContent = title;
    $('ask-text').textContent = message;
    const ok = $('ask-ok');
    ok.textContent = okText;
    ok.className = danger ? 'danger-solid' : 'primary';
    $('ask-cancel').textContent = cancelText;
    show('ask-overlay', true);
    setTimeout(() => ok.focus(), 20);
  });
}

function resolveAsk(value) {
  if (!state.askResolve) return;
  const resolve = state.askResolve;
  state.askResolve = null;
  show('ask-overlay', false);
  resolve(value);
}

function promptDialog(options = {}) {
  const { title = '输入', value = '', placeholder = '', okText = '确定' } = options;
  return new Promise((resolve) => {
    if (state.promptResolve) {
      const previous = state.promptResolve;
      state.promptResolve = null;
      previous(null);
    }
    state.promptResolve = resolve;
    $('prompt-title').textContent = title;
    const input = $('prompt-input');
    input.value = value;
    input.placeholder = placeholder;
    $('prompt-ok').textContent = okText;
    show('prompt-overlay', true);
    setTimeout(() => { input.focus(); input.select(); }, 20);
  });
}

function resolvePrompt(value) {
  if (!state.promptResolve) return;
  const resolve = state.promptResolve;
  state.promptResolve = null;
  show('prompt-overlay', false);
  resolve(value);
}

function closeMenu() {
  if (state.menuEl) {
    state.menuEl.remove();
    state.menuEl = null;
  }
}

function openMenu(x, y, items) {
  closeMenu();
  const menu = document.createElement('div');
  menu.className = 'ctx-menu';
  menu.setAttribute('role', 'menu');
  for (const item of items || []) {
    if (!item) continue;
    if (item.sep) {
      const sep = document.createElement('div');
      sep.className = 'ctx-sep';
      menu.appendChild(sep);
      continue;
    }
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ctx-item' + (item.danger ? ' danger' : '');
    if (item.icon) {
      const icon = document.createElement('span');
      icon.className = 'ctx-ico';
      icon.innerHTML = item.icon;
      button.appendChild(icon);
    }
    const label = document.createElement('span');
    label.textContent = item.label;
    button.appendChild(label);
    button.disabled = Boolean(item.disabled);
    button.addEventListener('click', (event) => {
      event.stopPropagation();
      closeMenu();
      if (typeof item.action === 'function') item.action();
    });
    menu.appendChild(button);
  }
  document.body.appendChild(menu);
  const rect = menu.getBoundingClientRect();
  const left = Math.max(8, Math.min(x, window.innerWidth - rect.width - 8));
  const top = Math.max(8, Math.min(y, window.innerHeight - rect.height - 8));
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  state.menuEl = menu;
}


function watchJob(jobId, handlers = {}) {
  const { onUpdate, onDone, onError, onCancelled, interval = 350 } = handlers;
  let logCount = 0;
  let stopped = false;
  let timer = null;
  async function tick() {
    if (stopped) return;
    const res = await api(`/api/jobs/${encodeURIComponent(jobId)}?after=${logCount}`, null, { silent: true });
    if (stopped) return;
    if (!res.ok) {
      onError && onError(res.message || '任务状态获取失败。', null);
      return;
    }
    const job = res.job;
    if (job.log_count > logCount) logCount = job.log_count;
    onUpdate && onUpdate(job);
    if (job.status === 'done') { onDone && onDone(job); return; }
    if (job.status === 'error') { onError && onError(job.error || job.message || '任务失败。', job); return; }
    if (job.status === 'cancelled') { onCancelled && onCancelled(job); return; }
    timer = setTimeout(tick, interval);
  }
  tick();
  return {
    stop() {
      stopped = true;
      clearTimeout(timer);
    },
  };
}

function startBackgroundJob(res, { title = '处理中', doneLevel = 'success', onDone } = {}) {
  if (!res || !res.ok) return;
  if (res.started === false) {
    if (res.message) notify(res.message, 'info');
    return;
  }
  const job = res.job;
  const entry = floating.open(`job:${job.id}`, title, 'info');
  entry.body.textContent = job.message || '准备中…';
  floating.pin(entry);
  show(entry.closeButton, true);
  watchJob(job.id, {
    onUpdate(item) {
      if (!item.log || !item.log.length) {

      }
      entry.card.dataset.level = 'info';
      const logs = (entry.body.dataset.logs || '').split('\n').filter(Boolean);
      const collected = [...logs, ...(item.log || [])].slice(-40);
      entry.body.dataset.logs = collected.join('\n');
      entry.body.textContent = (collected.length ? collected.join('\n') + '\n\n' : '') + (item.message || '处理中…');
    },
    onDone(item) {
      entry.body.textContent = item.message || '已完成';
      entry.card.dataset.level = doneLevel;
      floating.finish(entry, 4000);
      if (item.result && item.result.rel) {
        notify(item.result.message || `已生成：${item.result.rel}`, doneLevel);
      }
      onDone && onDone(item);
      refreshList();
      refreshProject();
    },
    onError(message) {
      entry.card.dataset.level = 'error';
      entry.body.textContent = message;
      floating.finish(entry, 6000);
      notify(message, 'error');
      refreshList();
      refreshProject();
    },
    onCancelled(item) {
      entry.card.dataset.level = 'warning';
      entry.body.textContent = item.message || '任务已取消';
      floating.finish(entry, 8000);
      notify(item.message || '任务已取消', 'warning');
      refreshList();
      refreshProject();
    },
  });
}


function applyProject(project) {
  state.project = project || null;
  state.lastProject = project ? project.root : state.lastProject;
  if (!project) {
    show('empty-view', true);
    show('workspace-view', false);
    document.querySelectorAll('.proj-only').forEach((el) => { el.hidden = true; });
    $('project-name').hidden = true;
    $('crumbs').innerHTML = '';
    return;
  }
  show('empty-view', false);
  show('workspace-view', true);
  document.querySelectorAll('.proj-only').forEach((el) => { el.hidden = false; });
  const nameEl = $('project-name');
  nameEl.hidden = false;
  nameEl.textContent = project.name || '文件夹';
  nameEl.title = project.root ? `切换文件夹 · ${project.root}` : '切换文件夹';
  state.rel = '';
  state.query = '';
  state.selected = null;
  state.fileClipboard = null;
  $('search-input').value = '';
  resetPanesForProject();
  renderProjectHeader();
  refreshList();
}

function renderProjectHeader() {
  const project = state.project;
  if (!project) return;
  const undo = $('btn-undo');
  undo.disabled = !project.can_undo;
  undo.title = project.can_undo ? `撤回：${project.undo_text || '上一步操作'}` : '没有可撤回的本地文件操作';
}

async function refreshProject() {
  if (!state.project) return;
  const res = await api('/api/bootstrap', null, { silent: true });
  if (!res.ok) return;
  if (Array.isArray(res.text_exts)) state.textExts = new Set(res.text_exts);
  if (res.project) {
    state.project = res.project;
    renderProjectHeader();
  } else {
    applyProject(null);
  }
}

async function openProjectByPath(path) {
  const res = await api('/api/project/open', { path });
  if (!res.ok) return false;
  applyProject(res.project);
  window.WKChat && window.WKChat.onProjectChanged();
  return true;
}

async function pickProject() {
  if (state.picking) return false;
  state.picking = true;
  const buttons = [$('project-name'), $('empty-open')].filter(Boolean);
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const initial = state.project ? state.project.root : (state.lastProject || '');
    const res = await api('/api/project/pick', { initial }, { timeout: 15 * 60 * 1000 });
    if (!res.ok || !res.path) return false;
    return await openProjectByPath(res.path);
  } finally {
    state.picking = false;
    buttons.forEach((button) => { button.disabled = false; });
  }
}


async function refreshList(rel = state.rel, query = state.query) {
  if (!state.project) return;
  const res = await api('/api/files/list', { rel, query });
  if (!res.ok) return;
  state.listing = res;
  state.rel = res.rel;
  state.query = res.query;
  renderCrumbs();
  renderFileList();
}

function enterDir(rel) {
  state.rel = rel || '';
  state.query = '';
  $('search-input').value = '';
  refreshList();
}

function renderCrumbs() {
  const listing = state.listing;
  if (!listing) return;
  const box = $('crumbs');
  box.innerHTML = '';
  const parts = listing.rel ? listing.rel.split('/') : [];
  const rootButton = document.createElement('button');
  rootButton.type = 'button';
  rootButton.className = 'crumb crumb-root';
  rootButton.textContent = '🏠';
  rootButton.title = '返回根目录';
  rootButton.setAttribute('aria-label', '返回根目录');
  rootButton.addEventListener('click', () => enterDir(''));
  box.appendChild(rootButton);
  let prefix = '';
  parts.forEach((part, index) => {
    prefix = prefix ? `${prefix}/${part}` : part;
    const sep = document.createElement('span');
    sep.className = 'crumb-sep';
    sep.textContent = '/';
    box.appendChild(sep);
    const targetRel = prefix;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'crumb' + (index === parts.length - 1 ? ' current' : '');
    button.textContent = part;
    if (index !== parts.length - 1) button.addEventListener('click', () => enterDir(targetRel));
    box.appendChild(button);
  });
  const buttons = box.querySelectorAll('button.crumb');
  if (buttons.length) box.scrollLeft = box.scrollWidth;
}

const ICON_ATTR = 'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';
const ACTION_ICONS = {
  enter: `<svg ${ICON_ATTR}><path d="M5 12h14"/><path d="m13 6 6 6-6 6"/></svg>`,
  folder_edit: `<svg ${ICON_ATTR}><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><path d="m9 14 5-5 2 2-5 5H9Z"/></svg>`,
  new_note: `<svg ${ICON_ATTR}><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/><path d="M12 12v5"/><path d="M9.5 14.5h5"/></svg>`,
  info: `<svg ${ICON_ATTR}><circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 8h.01"/></svg>`,
  translate: `<svg ${ICON_ATTR}><path d="m5 8 6 6"/><path d="m4 14 6-6 2-3"/><path d="M2 5h12"/><path d="M7 2h1"/><path d="m22 22-5-10-5 10"/><path d="M14 18h6"/></svg>`,
  reproduce: `<svg ${ICON_ATTR}><path d="M4 19V5"/><path d="M4 19h16"/><path d="m7 15 4-5 3 3 5-7"/><circle cx="7" cy="15" r="1"/><circle cx="11" cy="10" r="1"/><circle cx="14" cy="13" r="1"/><circle cx="19" cy="6" r="1"/></svg>`,
  parse: `<svg ${ICON_ATTR}><path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><path d="M7 9h10"/><path d="M7 13h7"/></svg>`,
  ai: `<svg ${ICON_ATTR}><path d="m12 3 1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9Z"/><path d="M19 15v4"/><path d="M17 17h4"/></svg>`,
  md_edit: `<svg ${ICON_ATTR}><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`,
  text_edit: `<svg ${ICON_ATTR}><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`,
  send_ai: `<svg ${ICON_ATTR}><path d="M21 12a8 8 0 0 1-8 8H5l-2 2V12a9 9 0 0 1 18 0Z"/><path d="M8 11h.01"/><path d="M12 11h.01"/><path d="M16 11h.01"/></svg>`,
  summarize: `<svg ${ICON_ATTR}><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/><path d="M8 13h8"/><path d="M8 17h5"/></svg>`,
  md_export: `<svg ${ICON_ATTR}><path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/></svg>`,
  polish: `<svg ${ICON_ATTR}><path d="m15 4 5 5"/><path d="M4 20 17 7l3 3L7 23H4Z"/><path d="M19 2v3"/><path d="M20.5 3.5h-3"/></svg>`,
  rename: `<svg ${ICON_ATTR}><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`,
  copy_path: `<svg ${ICON_ATTR}><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
  reveal: `<svg ${ICON_ATTR}><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v1H3Z"/><path d="M3 10h18l-2 8a2 2 0 0 1-2 1.5H5A2 2 0 0 1 3 18Z"/></svg>`,
  delete: `<svg ${ICON_ATTR}><path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>`,
};

function actionButton(action, label, rel) {
  const icon = ACTION_ICONS[action];
  if (!icon) {
    return `<button type="button" class="ghost" data-action="${escapeHtml(action)}" data-rel="${escapeHtml(rel)}">${escapeHtml(label)}</button>`;
  }
  const text = escapeHtml(label);
  return `<button type="button" class="icon-btn ghost" data-action="${escapeHtml(action)}" data-rel="${escapeHtml(rel)}" title="${text}" aria-label="${text}">${icon}</button>`;
}

function renderFileList() {
  const listing = state.listing;
  const box = $('file-list');
  if (!listing) return;
  const folders = listing.folders || [];
  const docs = listing.docs || [];
  if (state.selected && !findListingItem(state.selected.rel, state.selected.kind)) state.selected = null;
  if (!folders.length && !docs.length) {
    box.innerHTML = `<div class="list-empty">${listing.query ? '没有匹配项' : '空文件夹'}</div>`;
    return;
  }
  const html = [];
  for (const folder of folders) {
    const actions = (folder.actions || []).map((a) => actionButton(a.action, a.label, folder.rel)).join('');
    html.push(`
      <div class="file-row dir-row${folder.managed ? ' managed' : ''}" data-kind="dir" data-rel="${escapeHtml(folder.rel)}" data-managed="${folder.managed ? '1' : '0'}">
        <div class="fr-icon">📁</div>
        <div class="fr-main"><div class="fr-name">${escapeHtml(folder.name)}</div></div>
        <div class="fr-actions">${actions}</div>
      </div>
    `);
  }
  for (const doc of docs) {
    const actions = (doc.actions || []).map((a) => actionButton(a.action, a.label, doc.rel)).join('');
    html.push(`
      <div class="file-row" data-kind="file" data-rel="${escapeHtml(doc.rel)}" data-suffix="${escapeHtml(doc.suffix || '')}" draggable="true">
        <div class="fr-icon">${escapeHtml(doc.icon || '📄')}</div>
        <div class="fr-main"><div class="fr-name">${escapeHtml(doc.name)}</div></div>
        <div class="fr-actions">${actions}</div>
      </div>
    `);
  }
  box.innerHTML = html.join('');
  updateRowSelection();
}

function updateRowSelection() {
  document.querySelectorAll('#file-list .file-row').forEach((row) => {
    const rel = row.dataset.rel;
    const kind = row.dataset.kind;
    const selected = Boolean(state.selected && state.selected.rel === rel && state.selected.kind === kind);
    row.classList.toggle('selected', selected);
    const cut = Boolean(state.fileClipboard && state.fileClipboard.mode === 'cut'
      && state.fileClipboard.rel === rel && state.fileClipboard.kind === kind);
    row.classList.toggle('cut', cut);
  });
}

function selectRow(row) {
  if (!row) return;
  state.selected = { rel: row.dataset.rel, kind: row.dataset.kind };
  updateRowSelection();
}

function findListingItem(rel, kind) {
  const listing = state.listing;
  if (!listing) return null;
  if (kind === 'dir') return (listing.folders || []).find((item) => item.rel === rel) || null;
  return (listing.docs || []).find((item) => item.rel === rel) || null;
}

function initExplorer() {
  $('search-input').addEventListener('input', () => {
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => refreshList(state.rel, $('search-input').value.trim()), 220);
  });
  $('btn-refresh').addEventListener('click', () => { refreshList(); refreshProject(); });
  $('project-name').addEventListener('click', () => pickProject());
  $('btn-undo').addEventListener('click', async () => {
    const res = await api('/api/action/undo', {});
    if (!res.ok) return;
    if (res.undone) {
      notify(res.message || '已撤回一步', 'success');
      refreshList();
      refreshProject();
      window.WKChat && window.WKChat.refreshCompletion && window.WKChat.refreshCompletion();
    } else {
      notify(res.message || '没有可撤回的操作。', 'info');
    }
  });

  const list = $('file-list');
  list.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-action]');
    if (button) {
      event.stopPropagation();
      const owner = button.closest('.file-row');
      if (owner) selectRow(owner);
      handleAction(button.dataset.action, button.dataset.rel);
      return;
    }
    const row = event.target.closest('.file-row');
    if (!row) { state.selected = null; updateRowSelection(); return; }
    selectRow(row);
    if (row.dataset.kind === 'dir') enterDir(row.dataset.rel);
    else handleAction('view', row.dataset.rel);
  });
  list.addEventListener('contextmenu', (event) => {
    const row = event.target.closest('.file-row');
    if (!row) return;
    event.preventDefault();
    selectRow(row);
    const item = findListingItem(row.dataset.rel, row.dataset.kind);
    if (!item) return;
    const items = (item.context || []).map((item) => {
      if (item.sep) return { sep: true };
      return {
        label: item.label,
        icon: ACTION_ICONS[item.action] || '',
        danger: Boolean(item.danger),
        action: () => handleAction(item.action, row.dataset.rel),
      };
    });
    openMenu(event.clientX, event.clientY, items);
  });
  list.addEventListener('dragstart', (event) => {
    const row = event.target.closest('.file-row');
    if (!row || row.dataset.kind !== 'file') return;
    const rel = row.dataset.rel;
    event.dataTransfer.effectAllowed = 'copy';
    event.dataTransfer.setData('application/x-workknacks-file', rel);
    event.dataTransfer.setData('text/plain', rel);
    row.classList.add('dragging');
  });
  list.addEventListener('dragend', (event) => {
    const row = event.target.closest('.file-row');
    if (row) row.classList.remove('dragging');
  });
}


function entrySummary(entry) {
  if (!entry) return '';
  const creators = (entry.creators || []).filter((c) => ['author', 'creator'].includes(c.creator_type || 'author'));
  const authors = creators.slice(0, 4).map((c) => [c.given, c.family].filter(Boolean).join(' ') || c.family || '').filter(Boolean).join(', ');
  const identifier = entry.doi || entry.arxiv_id || entry.isbn || '—';
  return [
    `标题：${entry.title || '—'}`,
    `作者：${authors || '—'}`,
    `年份：${entry.year || '—'}`,
    `出处：${entry.publication_title || entry.publisher || '—'}`,
    `DOI / arXiv / ISBN：${identifier}`,
  ].join('\n');
}

async function copyProjectPath(rel) {
  const res = await api('/api/action/copy-path', { path: rel });
  if (!res.ok) return;
  const ok = await copyText(res.path);
  notify(ok ? `已复制路径：${res.path}` : `复制失败，路径为：${res.path}`, ok ? 'success' : 'warning');
}

async function handleAction(action, rel, opts = {}) {
  const item = findListingItem(rel, opts.kind || (rel === '' ? 'dir' : undefined)) || findListingItem(rel, 'file') || findListingItem(rel, 'dir');
  if (action === 'enter') { enterDir(rel); return; }
  if (action === 'view') { openViewer(rel, item); return; }
  if (action === 'md_edit') { openMarkdown(rel); return; }
  if (action === 'text_edit') { openTextEditor(rel); return; }
  if (action === 'info') { openInfoModal(rel); return; }
  if (action === 'parse') { openParseModal(rel, item); return; }
  if (action === 'reproduce') {
    if (window.WKChat) window.WKChat.prepareFileTask(
      rel, 'reproduce',
      '请按 reproduce skill 复用已有解析稿，为这篇论文在 read/ 目录完成理论图复现、read.tex 与 intro.md。',
    );
    return;
  }
  if (action === 'translate') { openTranslateModal(rel, item); return; }
  if (action === 'ai' || action === 'send_ai') {
    if (window.WKChat) window.WKChat.prepareFileTask(rel, '', '');
    return;
  }
  if (action === 'folder_edit') { openFolderEdit(rel); return; }
  if (action === 'new_note') { newNote(rel); return; }
  if (action === 'summarize') {
    const res = await api('/api/summarize', { path: rel });
    startBackgroundJob(res, { title: 'AI 总结' });
    return;
  }
  if (action === 'md_export') {
    const res = await api('/api/md/export', { path: rel });
    startBackgroundJob(res, { title: '导出 PDF' });
    return;
  }
  if (action === 'polish') {
    if (window.WKChat) window.WKChat.prepareFileTask(rel, 'polish', '');
    return;
  }
  if (action === 'copy_path') {
    await copyProjectPath(rel);
    return;
  }
  if (action === 'reveal') {
    const res = await api('/api/action/reveal', { path: rel });
    if (res.ok) notify('已打开所在目录', 'success');
    return;
  }
  if (action === 'rename') {
    const info = item || { name: rel.split('/').pop() };
    const value = await promptDialog({ title: '重命名', value: info.name, okText: '重命名' });
    if (value === null) return;
    const name = value.trim();
    if (!name || name === info.name) return;
    const res = await api('/api/action/rename', { path: rel, name });
    if (!res.ok) return;
    notify(res.message || '已重命名', 'success');
    const newRel = res.rel;
    const prefix = rel + '/';
    if (state.rel === rel || state.rel.startsWith(prefix)) {
      state.rel = state.rel === rel ? '' : newRel + state.rel.slice(rel.length);
    }
    await refreshList(state.rel, state.query);
    refreshProject();
    window.WKChat && window.WKChat.refreshCompletion && window.WKChat.refreshCompletion();
    return;
  }
  if (action === 'delete') {
    const ok = await askConfirm({
      title: '删除',
      message: `确定删除？\n${rel}`,
      okText: '删除',
      danger: true,
    });
    if (!ok) return;
    const res = await api('/api/action/delete', { path: rel });
    if (!res.ok) return;
    notify(res.message || '已删除', 'success');
    if (state.rel === rel || state.rel.startsWith(rel + '/')) {
      state.rel = rel.includes('/') ? rel.split('/').slice(0, -1).join('/') : '';
    }
    await refreshList(state.rel, state.query);
    refreshProject();
    window.WKChat && window.WKChat.refreshCompletion && window.WKChat.refreshCompletion();
    return;
  }
}

async function newNote(rel) {
  const res = await api('/api/folder/new-note', { path: rel });
  if (!res.ok) return;
  notify(res.message || '已创建笔记', 'success');
  await refreshList();
  refreshProject();
  if (res.url) {
    const name = res.rel.split('/').pop();
    openDocFrame(res.rel, name, 'edit', res.url);
  }
}

async function openFolderEdit(rel) {
  const res = await api('/api/folder/edit-info', { path: rel });
  if (!res.ok) return;
  const pdfs = res.pdfs || [];
  if (!pdfs.length) {
    notify('没有 PDF。', 'info');
    return;
  }
  if (pdfs.length === 1) {
    openInfoModal(pdfs[0].rel);
    return;
  }
  const list = $('pdfpick-list');
  list.innerHTML = pdfs.map((pdf) => `
    <button type="button" class="pdfpick-row" data-rel="${escapeHtml(pdf.rel)}">
      <span>📕</span><span>${escapeHtml(pdf.name)}</span>
    </button>
  `).join('');
  show('pdfpick-overlay', true);
}

function closePdfPick() {
  show('pdfpick-overlay', false);
  $('pdfpick-list').innerHTML = '';
}

function initPdfPick() {
  $('pdfpick-x').addEventListener('click', closePdfPick);
  $('pdfpick-close').addEventListener('click', closePdfPick);
  $('pdfpick-list').addEventListener('click', (event) => {
    const row = event.target.closest('.pdfpick-row');
    if (!row) return;
    const rel = row.dataset.rel;
    closePdfPick();
    openInfoModal(rel);
  });
}


const PANE_SPLITTER_PX = 9;
const PANE_ICON_EXTERNAL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>';
const PANE_ICON_MAX = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6"/><path d="M9 21H3v-6"/><path d="M21 3l-7 7"/><path d="M3 21l7-7"/></svg>';
const PANE_ICON_CLOSE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>';
const PANE_ICON_TAG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0l-7.2-7.2A2 2 0 0 1 2.8 12V4a1.2 1.2 0 0 1 1.2-1.2H12a2 2 0 0 1 1.4.6l7.2 7.2a2 2 0 0 1 0 2.8Z"/><circle cx="7.5" cy="7.5" r="1.3"/></svg>';

function paneElements() {
  const stack = $('pane-stack');
  return stack ? Array.from(stack.querySelectorAll(':scope > .pane')) : [];
}

function displayedPanes() {
  const max = state.maxPane;
  return paneElements().filter((pane) => !pane.hidden && (!max || pane === max));
}

function updatePaneControls() {
  const max = state.maxPane;
  paneElements().forEach((pane) => {
    pane.classList.toggle('pane-temp', Boolean(max && pane !== max));
    pane.classList.toggle('pane-maxed', Boolean(max && pane === max));
    const btn = pane.querySelector('.pane-max');
    if (btn) {
      const active = Boolean(max && pane === max);
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', String(active));
      btn.title = active ? '还原布局' : '合并显示';
      btn.setAttribute('aria-label', btn.title);
    }
  });
  const files = $('pane-explorer');
  const chat = $('pane-chat');
  const filesBtn = $('btn-pane-files');
  const chatBtn = $('btn-pane-chat');
  const filesShown = Boolean(files && !files.hidden && (!max || max === files));
  const chatShown = Boolean(chat && !chat.hidden && (!max || max === chat));
  if (filesBtn && files) {
    filesBtn.classList.toggle('active', filesShown);
    filesBtn.setAttribute('aria-pressed', String(filesShown));
  }
  if (chatBtn && chat) {
    chatBtn.classList.toggle('active', chatShown);
    chatBtn.setAttribute('aria-pressed', String(chatShown));
  }
}

function normalizePaneWeights() {
  displayedPanes().forEach((pane) => {
    const width = pane.getBoundingClientRect().width;
    if (width > 0) pane.style.setProperty('--grow', String(Math.round(width)));
  });
}

function availablePaneWidth(count) {
  const stack = $('pane-stack');
  const total = stack ? stack.clientWidth : 0;
  return Math.max(0, total - Math.max(0, count - 1) * PANE_SPLITTER_PX);
}

function layoutInitialPanes() {
  const shown = displayedPanes();
  if (!shown.length) return;
  if (shown.length === 1) {
    shown[0].style.removeProperty('--grow');
    return;
  }
  const available = availablePaneWidth(shown.length);
  if (available <= 0) return;
  const explorer = $('pane-explorer');
  const chat = $('pane-chat');
  const docs = shown.filter((pane) => pane.classList.contains('doc-pane'));
  if (!docs.length) {
    if (shown.includes(explorer) && shown.includes(chat) && shown.length === 2) {
      const explorerWidth = Math.round(Math.min(230, Math.max(190, available * 0.18)));
      explorer.style.setProperty('--grow', String(explorerWidth));
      chat.style.setProperty('--grow', String(Math.max(280, available - explorerWidth)));
    } else {
      shown.forEach((pane) => pane.style.setProperty('--grow', '1'));
    }
    return;
  }
  const explorerWidth = shown.includes(explorer) ? 210 : 0;
  const chatWidth = shown.includes(chat) ? 280 : 0;
  const docWidth = Math.max(300, available - explorerWidth - chatWidth);
  const eachDoc = Math.round(docWidth / docs.length);
  shown.forEach((pane) => {
    let width = 1;
    if (pane === explorer) width = explorerWidth;
    else if (pane === chat) width = chatWidth;
    else if (pane.classList.contains('doc-pane')) width = eachDoc;
    pane.style.setProperty('--grow', String(width));
  });
}

function startPaneDrag(event, leftPane, rightPane, splitter) {
  if (event.button !== undefined && event.button !== 0) return;
  event.preventDefault();
  normalizePaneWeights();
  const leftStart = leftPane.getBoundingClientRect().width;
  const rightStart = rightPane.getBoundingClientRect().width;
  const total = leftStart + rightStart;
  const startX = event.clientX;
  const minLeft = Math.min(160, leftStart);
  const minRight = Math.min(160, rightStart);
  splitter.classList.add('active');
  try { splitter.setPointerCapture(event.pointerId); } catch (_) {   }
  const onMove = (moveEvent) => {
    if (!splitter.isConnected) return;
    const delta = moveEvent.clientX - startX;
    const leftWidth = Math.min(total - minRight, Math.max(minLeft, leftStart + delta));
    leftPane.style.setProperty('--grow', String(Math.round(leftWidth)));
    rightPane.style.setProperty('--grow', String(Math.round(total - leftWidth)));
  };
  const onUp = () => {
    splitter.classList.remove('active');
    splitter.removeEventListener('pointermove', onMove);
    splitter.removeEventListener('pointerup', onUp);
    splitter.removeEventListener('pointercancel', onUp);
    try { splitter.releasePointerCapture(event.pointerId); } catch (_) {   }
  };
  splitter.addEventListener('pointermove', onMove);
  splitter.addEventListener('pointerup', onUp);
  splitter.addEventListener('pointercancel', onUp);
}

function syncPanes() {
  const stack = $('pane-stack');
  if (!stack) return;
  if (state.maxPane && state.maxPane.hidden) state.maxPane = null;
  refreshPaneTitles();
  updatePaneControls();
  stack.querySelectorAll(':scope > .pane-splitter').forEach((el) => el.remove());
  const shown = displayedPanes();
  shown.forEach((pane, index) => {
    if (index === shown.length - 1) return;
    const splitter = document.createElement('div');
    splitter.className = 'pane-splitter';
    splitter.setAttribute('role', 'separator');
    splitter.setAttribute('aria-orientation', 'vertical');
    splitter.title = '拖动调整宽度';
    splitter.addEventListener('pointerdown', (event) => startPaneDrag(event, pane, shown[index + 1], splitter));
    pane.after(splitter);
  });
}

function togglePaneMax(pane) {
  if (!pane) return;
  state.maxPane = state.maxPane === pane ? null : pane;
  syncPanes();
}

function setPaneVisible(pane, visible) {
  if (!pane) return;
  if (!visible && state.maxPane === pane) state.maxPane = null;
  pane.hidden = !visible;
  syncPanes();
  const hasDocs = paneElements().some((item) => item.classList.contains('doc-pane'));
  if (visible && !hasDocs) layoutInitialPanes();
}

function togglePaneVisibility(pane) {
  if (!pane) return;
  const shown = !pane.hidden && (!state.maxPane || state.maxPane === pane);
  if (shown) {
    setPaneVisible(pane, false);
    return;
  }
  if (state.maxPane) state.maxPane = null;
  pane.hidden = false;
  syncPanes();
  const hasDocs = paneElements().some((item) => item.classList.contains('doc-pane'));
  if (!hasDocs) layoutInitialPanes();
}

function disposePaneBody(body) {
  if (!body) return;
  const cleanup = body._wkPdfCleanup;
  body._wkPdfCleanup = null;
  if (typeof cleanup === 'function') {
    try { cleanup(); } catch (_) {   }
  }
}

function disposeDocPane(pane) {
  if (!pane) return;
  closePdfTags(pane);
  disposePaneBody(pane.querySelector('.view-body'));
}

function closePane(pane) {
  if (!pane) return;
  if (pane.classList.contains('doc-pane')) {
    if (state.maxPane === pane) state.maxPane = null;
    if (state.activeDoc === pane) state.activeDoc = null;
    disposeDocPane(pane);
    pane.remove();
    syncPanes();
    const hasDocs = paneElements().some((item) => item.classList.contains('doc-pane'));
    if (!hasDocs) layoutInitialPanes();
    return;
  }
  setPaneVisible(pane, false);
}

function resetPanesForProject() {
  const stack = $('pane-stack');
  if (!stack) return;
  state.maxPane = null;
  state.activeDoc = null;
  stack.querySelectorAll(':scope > .doc-pane').forEach((pane) => {
    disposeDocPane(pane);
    pane.remove();
  });
  const explorer = $('pane-explorer');
  const chat = $('pane-chat');
  if (explorer) explorer.hidden = false;
  if (chat) chat.hidden = false;
  syncPanes();
  layoutInitialPanes();
}

function initPanes() {
  const stack = $('pane-stack');
  if (!stack) return;
  const rememberDoc = (event) => {
    const doc = event.target.closest ? event.target.closest('.doc-pane') : null;
    if (doc && stack.contains(doc) && !doc.hidden) state.activeDoc = doc;
  };
  stack.addEventListener('pointerdown', rememberDoc, true);
  stack.addEventListener('focusin', rememberDoc);
  stack.addEventListener('click', (event) => {
    const tagBtn = event.target.closest('.pane-tags');
    if (tagBtn) { togglePdfTags(tagBtn.closest('.doc-pane')); return; }
    const maxBtn = event.target.closest('.pane-max');
    if (maxBtn) { togglePaneMax(maxBtn.closest('.pane')); return; }
    const closeBtn = event.target.closest('.pane-close');
    if (closeBtn) { closePane(closeBtn.closest('.pane')); return; }
    const openBtn = event.target.closest('.pane-open');
    if (openBtn) {
      const pane = openBtn.closest('.pane');
      if (pane && pane.dataset.openUrl) window.open(pane.dataset.openUrl, '_blank', 'noopener');
    }
  });
  window.addEventListener('message', (event) => {
    const data = event.data;
    if (!data || data.type !== 'workknacks:close-pane') return;
    const frames = stack.querySelectorAll('.doc-pane iframe.view-frame');
    for (const frame of frames) {
      if (frame.contentWindow === event.source) {
        const pane = frame.closest('.doc-pane');
        if (pane) closePane(pane);
        return;
      }
    }
  });
  const filesBtn = $('btn-pane-files');
  if (filesBtn) filesBtn.addEventListener('click', () => togglePaneVisibility($('pane-explorer')));
  const chatBtn = $('btn-pane-chat');
  if (chatBtn) chatBtn.addEventListener('click', () => togglePaneVisibility($('pane-chat')));
  document.addEventListener('click', (event) => {
    if (event.target.closest('.pdf-tags-panel, .pane-tags')) return;
    closePdfTags();
  });
  syncPanes();
}

function rawUrl(rel, download = false) {
  return '/api/file/raw' + qs({ path: rel, download: download ? 1 : '' });
}

function paneBaseName(rel) {
  const text = String(rel || '').replace(/\\/g, '/');
  const slash = text.lastIndexOf('/');
  return slash >= 0 ? text.slice(slash + 1) : text;
}

function refreshPaneTitles() {
  const stack = $('pane-stack');
  if (!stack) return;
  const panes = Array.from(stack.querySelectorAll(':scope > .doc-pane'));
  const counts = new Map();
  const names = new Map();
  panes.forEach((pane) => {
    const rel = pane.dataset.rel || '';
    const name = paneBaseName(rel) || pane.dataset.name || '';
    names.set(pane, name);
    if (name) counts.set(name, (counts.get(name) || 0) + 1);
  });
  panes.forEach((pane) => {
    const rel = pane.dataset.rel || '';
    const name = names.get(pane) || '';
    const duplicate = name && (counts.get(name) || 0) > 1;
    const title = duplicate ? (rel || name) : (name || rel);
    const titleEl = pane.querySelector('.pane-title');
    if (!titleEl) return;
    titleEl.textContent = title;
    titleEl.title = rel || title;
  });
}

function buildDocPane(rel, title, mode) {
  const pane = document.createElement('section');
  pane.className = 'pane doc-pane m-body';
  pane.dataset.pane = 'doc';
  pane.dataset.rel = rel || '';
  pane.dataset.name = title || '';
  pane.dataset.mode = mode || 'view';
  pane.innerHTML = `
    <div class="pane-head">
      <span class="pane-title" title="${escapeHtml(rel || title || '')}">${escapeHtml(title || '')}</span>
      <div class="pane-tools">
        <button class="icon-btn ghost pane-tags" type="button" title="标签" aria-label="标签" aria-pressed="false" hidden>${PANE_ICON_TAG}</button>
        <button class="icon-btn ghost pane-open" type="button" title="新窗口打开" aria-label="新窗口打开">${PANE_ICON_EXTERNAL}</button>
        <button class="icon-btn ghost pane-max" type="button" title="合并显示" aria-label="合并显示" aria-pressed="false">${PANE_ICON_MAX}</button>
        <button class="icon-btn ghost pane-close" type="button" title="关闭" aria-label="关闭">${PANE_ICON_CLOSE}</button>
      </div>
    </div>
    <div class="view-body"></div>`;
  return pane;
}

function showDocPane({ rel, title, mode = 'view', viewKey = '', openUrl = '', fill }) {
  const stack = $('pane-stack');
  if (!stack) return null;
  let pane = null;
  if (rel) {
    pane = Array.from(stack.querySelectorAll(':scope > .doc-pane'))
      .find((item) => item.dataset.rel === rel) || null;
  }
  if (pane) {
    const sameKey = pane.dataset.viewKey === viewKey && pane.dataset.mode === mode;
    if (state.maxPane && state.maxPane !== pane) state.maxPane = null;
    if (!sameKey) closePdfTags(pane);
    pane.dataset.mode = mode;
    pane.dataset.viewKey = viewKey;
    pane.dataset.openUrl = openUrl || viewKey;
    pane.dataset.name = title || pane.dataset.name || '';
    const titleEl = pane.querySelector('.pane-title');
    if (titleEl) {
      titleEl.textContent = title || rel || '';
      titleEl.title = rel || title || '';
    }
    if (!sameKey) {
      const body = pane.querySelector('.view-body');
      disposePaneBody(body);
      body.className = 'view-body';
      body.innerHTML = '';
      fill(body);
    }
    syncPaneTools(pane);
    syncPanes();
    state.activeDoc = pane;
    return pane;
  }
  if (state.maxPane) {
    state.maxPane = null;
    syncPanes();
  }
  const hadDocs = Boolean(stack.querySelector(':scope > .doc-pane'));
  let prevDocs = [];
  let eachDoc = 0;
  if (hadDocs) {
    normalizePaneWeights();
    prevDocs = Array.from(stack.querySelectorAll(':scope > .doc-pane')).filter((item) => !item.hidden);
    const docTotal = prevDocs.reduce((sum, item) => sum + item.getBoundingClientRect().width, 0);
    eachDoc = Math.max(220, Math.round((docTotal - PANE_SPLITTER_PX) / (prevDocs.length + 1)));
    prevDocs.forEach((item) => item.style.setProperty('--grow', String(eachDoc)));
  }
  pane = buildDocPane(rel, title, mode);
  pane.dataset.viewKey = viewKey;
  pane.dataset.openUrl = openUrl || viewKey;
  const chat = $('pane-chat');
  if (chat) stack.insertBefore(pane, chat); else stack.appendChild(pane);
  if (!hadDocs) {
    pane.style.setProperty('--grow', '1');
    layoutInitialPanes();
  } else {
    pane.style.setProperty('--grow', String(eachDoc || 360));
  }
  syncPaneTools(pane);
  syncPanes();
  fill(pane.querySelector('.view-body'));
  state.activeDoc = pane;
  return pane;
}

function fillFrame(body, url, title) {
  body.className = 'view-body frame-body';
  const frame = document.createElement('iframe');
  frame.className = 'view-frame';
  frame.src = url;
  frame.title = title || '查看';
  body.appendChild(frame);
}

function fillPdf(body, url, title) {
  disposePaneBody(body);
  body.className = 'view-body pdf-body';
  body.innerHTML = '';
  if (window.WKPdfViewer && typeof window.WKPdfViewer.mount === 'function') {
    window.WKPdfViewer.mount(body, url);
    return;
  }
  fillFrame(body, url, title);
}

function openDocFrame(rel, title, mode, url) {
  return showDocPane({
    rel, title, mode, viewKey: url, openUrl: url,
    fill: (body) => fillFrame(body, url, title),
  });
}

async function openMarkdown(rel) {
  const res = await api('/api/md/open', { path: rel });
  if (!res.ok) return;
  const name = rel.split('/').pop();
  openDocFrame(rel, name, 'edit', res.url);
}

function syncPaneTools(pane) {
  if (!pane) return;
  const tagBtn = pane.querySelector('.pane-tags');
  if (!tagBtn) return;
  const isPdf = pane.dataset.mode === 'pdf';
  tagBtn.hidden = !isPdf;
  if (!isPdf) closePdfTags(pane);
}

function closePdfTags(pane) {
  const panes = pane ? [pane] : Array.from(document.querySelectorAll('.doc-pane'));
  panes.forEach((item) => {
    const panel = item.querySelector(':scope > .pdf-tags-panel');
    if (panel) panel.remove();
    item.classList.remove('tags-open');
    const btn = item.querySelector('.pane-tags');
    if (btn) {
      btn.classList.remove('active');
      btn.setAttribute('aria-pressed', 'false');
    }
  });
}

function splitTagPath(tag) {
  return String(tag || '')
    .split(/\s*(?:\/|>|::|›|→)\s*/)
    .map((part) => part.trim())
    .filter(Boolean);
}

function buildTagTree(tags) {
  const root = { children: new Map() };
  for (const raw of tags) {
    const parts = splitTagPath(raw);
    if (!parts.length) continue;
    let node = root;
    let path = '';
    for (const part of parts) {
      path = path ? `${path} / ${part}` : part;
      let child = node.children.get(part);
      if (!child) {
        child = { name: part, children: new Map(), path };
        node.children.set(part, child);
      }
      node = child;
    }
  }
  return Array.from(root.children.values());
}

function renderTagNodes(nodes) {
  return nodes.map((node) => {
    const name = `<span class="tag-node-name">${escapeHtml(node.name)}</span>`;
    if (!node.children.size) {
      return `<li class="tag-node tag-leaf" title="${escapeHtml(node.path)}">${name}</li>`;
    }
    const children = renderTagNodes(Array.from(node.children.values()));
    return `<li class="tag-node tag-branch"><details open><summary><span class="tag-caret" aria-hidden="true"></span>${name}</summary><ul class="tag-children">${children}</ul></details></li>`;
  }).join('');
}

async function togglePdfTags(pane) {
  if (!pane) return;
  const existing = pane.querySelector(':scope > .pdf-tags-panel');
  if (existing) {
    closePdfTags(pane);
    return;
  }
  closePdfTags();
  const btn = pane.querySelector('.pane-tags');
  if (btn) {
    btn.classList.add('active');
    btn.setAttribute('aria-pressed', 'true');
  }
  pane.classList.add('tags-open');
  const panel = document.createElement('div');
  panel.className = 'pdf-tags-panel';
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', '标签');
  panel.innerHTML = `
    <div class="tag-panel-head">
      <span class="tag-panel-icon">${PANE_ICON_TAG}</span>
      <strong>标签</strong>
      <button type="button" class="tag-panel-close" title="关闭" aria-label="关闭">${PANE_ICON_CLOSE}</button>
    </div>
    <div class="tag-panel-body"><div class="tag-panel-empty">正在加载…</div></div>`;
  panel.querySelector('.tag-panel-close').addEventListener('click', () => closePdfTags(pane));
  pane.appendChild(panel);
  const rel = pane.dataset.rel || '';
  const res = await api('/api/file/tags' + qs({ path: rel }), null, { silent: true });
  if (!panel.isConnected) return;
  const body = panel.querySelector('.tag-panel-body');
  if (!res.ok) {
    body.innerHTML = '<div class="tag-panel-empty">无法读取标签</div>';
    return;
  }
  const tags = Array.isArray(res.tags) ? res.tags : [];
  if (!tags.length) {
    body.innerHTML = '<div class="tag-panel-empty">无</div>';
    return;
  }
  const tree = buildTagTree(tags);
  body.innerHTML = `<ul class="tag-tree">${renderTagNodes(tree)}</ul>`;
  const foot = document.createElement('div');
  foot.className = 'tag-panel-foot';
  const editBtn = document.createElement('button');
  editBtn.type = 'button';
  editBtn.className = 'ghost tag-panel-edit';
  editBtn.textContent = '编辑标签';
  editBtn.addEventListener('click', () => {
    if (pane.isConnected) closePdfTags(pane);
    openInfoModal(pane.dataset.rel || rel);
  });
  foot.appendChild(editBtn);
  panel.appendChild(foot);
}

async function openTextEditor(rel) {
  const res = await api('/api/text/open', { path: rel });
  if (!res.ok) return;
  const name = rel.split('/').pop();
  openDocFrame(rel, name, 'text-edit', res.url);
}

async function openViewer(rel, item) {
  const name = rel.split('/').pop();
  const suffix = item && item.suffix ? item.suffix : (name.includes('.') ? '.' + name.split('.').pop().toLowerCase() : '');
  if (suffix === '.md' || suffix === '.markdown') {
    openMarkdown(rel);
    return;
  }
  if (suffix === '.pdf') {
    const url = rawUrl(rel);
    showDocPane({
      rel, title: name, mode: 'pdf', viewKey: url, openUrl: url,
      fill: (body) => fillPdf(body, url, name),
    });
    return;
  }
  if (['.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg', '.ico'].includes(suffix)) {
    const url = rawUrl(rel);
    showDocPane({
      rel, title: name, mode: 'image', viewKey: url, openUrl: url,
      fill: (body) => {
        body.className = 'view-body media-body';
        const img = document.createElement('img');
        img.className = 'view-image';
        img.src = url;
        img.alt = name;
        body.appendChild(img);
      },
    });
    return;
  }
  if (['.mp3', '.wav', '.m4a'].includes(suffix)) {
    const url = rawUrl(rel);
    showDocPane({
      rel, title: name, mode: 'audio', viewKey: url, openUrl: url,
      fill: (body) => {
        body.className = 'view-body media-body';
        const audio = document.createElement('audio');
        audio.controls = true;
        audio.src = url;
        body.appendChild(audio);
      },
    });
    return;
  }
  if (['.mp4', '.mkv', '.mov', '.webm'].includes(suffix)) {
    const url = rawUrl(rel);
    showDocPane({
      rel, title: name, mode: 'video', viewKey: url, openUrl: url,
      fill: (body) => {
        body.className = 'view-body media-body';
        const video = document.createElement('video');
        video.controls = true;
        video.src = url;
        body.appendChild(video);
      },
    });
    return;
  }
  if (state.textExts.has(suffix)) {
    const res = await api('/api/file/text' + qs({ path: rel }));
    if (!res.ok) return;
    const url = rawUrl(rel);
    showDocPane({
      rel, title: name, mode: 'text', viewKey: url, openUrl: url,
      fill: (body) => {
        body.className = 'view-body text-body';
        const bar = document.createElement('div');
        bar.className = 'text-preview-bar';
        const editBtn = document.createElement('button');
        editBtn.type = 'button';
        editBtn.className = 'ghost text-preview-edit';
        editBtn.innerHTML = `${ACTION_ICONS.text_edit}<span>编辑文本</span>`;
        editBtn.addEventListener('click', () => openTextEditor(rel));
        bar.appendChild(editBtn);
        body.appendChild(bar);
        if (res.truncated) {
          const note = document.createElement('div');
          note.className = 'view-note muted';
          note.textContent = `文件较大，仅预览前 2 MB（共 ${res.size} 字节）。`;
          body.appendChild(note);
        }
        const box = document.createElement('div');
        box.className = 'view-text';
        const lines = String(res.content || '').replace(/\r\n?/g, '\n').split('\n');
        box.style.setProperty('--numw', `${Math.max(2, String(lines.length).length)}ch`);
        const frag = document.createDocumentFragment();
        lines.forEach((line) => {
          const row = document.createElement('div');
          row.className = 'text-line';
          row.textContent = line;
          frag.appendChild(row);
        });
        box.appendChild(frag);
        body.appendChild(box);
      },
    });
    return;
  }
  const url = rawUrl(rel);
  showDocPane({
    rel, title: name, mode: suffix || 'file', viewKey: url, openUrl: url,
    fill: (body) => {
      body.className = 'view-body media-body';
      body.innerHTML = `
        <div class="view-unsupported">
          <div class="view-unsupported-icon">📄</div>
          <p>该文件类型（${escapeHtml(suffix || '未知')}）不支持内嵌预览。</p>
          <a class="btn-link primary-link" href="${escapeHtml(rawUrl(rel, true))}" target="_blank" rel="noopener">下载文件</a>
        </div>
      `;
    },
  });
}


function formField(name) {
  return document.querySelector(`#info-overlay [data-field="${name}"]`);
}

function infoFormValues() {
  const values = {};
  for (const el of document.querySelectorAll('#info-overlay [data-field]')) {
    values[el.dataset.field] = el.value;
  }
  return values;
}

function formValuesFromEntry(entry) {
  if (!entry) return {};
  const creators = (entry.creators || []).filter((c) => ['author', 'creator'].includes(c.creator_type || 'author'));
  const authorLines = creators.map((c) => {
    if (c.given) return `${c.family || ''}, ${c.given}`.replace(/^, |, $/g, '');
    return c.family || '';
  });
  return {
    title: String(entry.title || ''),
    item_type: String(entry.item_type || ''),
    year: entry.year === null || entry.year === undefined ? '' : String(entry.year),
    publication: String(entry.publication_title || ''),
    publisher: String(entry.publisher || ''),
    doi: String(entry.doi || ''),
    arxiv: String(entry.arxiv_id || ''),
    isbn: String(entry.isbn || ''),
    edition: String(entry.edition || ''),
    place: String(entry.place || ''),
    language: String(entry.language || ''),
    tags: (entry.tags || []).join(', '),
    authors: authorLines.join('\n'),
    abstract: String(entry.abstract || ''),
  };
}

function mergeFieldPatch(snapshot, suggestion, current) {
  const patch = {};
  const conflicts = [];
  for (const [key, value] of Object.entries(suggestion || {})) {
    if (!(key in current)) continue;
    const newText = String(value == null ? '' : value).trim();
    if (!newText) continue;
    const base = String(snapshot[key] == null ? '' : snapshot[key]).trim();
    const cur = String(current[key] == null ? '' : current[key]).trim();
    if (cur === base) {
      if (newText !== cur) patch[key] = String(value);
    } else if (cur === newText) {
      continue;
    } else {
      conflicts.push(key);
    }
  }
  return { patch, conflicts };
}

function labelList(keys, labels) {
  return keys.map((key) => (labels && labels[key]) || key).join('、');
}

function applyPatchToInfo(patch, entry, extras) {
  for (const [key, value] of Object.entries(patch || {})) {
    const el = formField(key);
    if (!el) continue;
    el.value = String(value == null ? '' : value);
  }
  const ctx = state.info;
  if (!ctx) return;
  const box = ctx.extras || (ctx.extras = {});
  for (const attr of ['volume', 'issue', 'pages', 'url', 'date']) {
    if (!String(box[attr] || '').trim()) {
      const incoming = entry && entry[attr] != null ? String(entry[attr]).trim() : '';
      if (incoming) box[attr] = entry[attr];
    }
  }
  if ((!Array.isArray(box.keywords) || !box.keywords.length) && entry && Array.isArray(entry.keywords) && entry.keywords.length) {
    box.keywords = entry.keywords.slice();
  }
}

function infoBaseEntry(ctx) {
  const base = JSON.parse(JSON.stringify(ctx.baseEntry || {}));
  const extras = ctx.extras || {};
  for (const attr of ['volume', 'issue', 'pages', 'url', 'date']) base[attr] = extras[attr] || '';
  base.keywords = Array.isArray(extras.keywords) ? extras.keywords.slice() : [];
  return base;
}

function infoBanner(text, level = 'info') {
  const banner = $('info-banner');
  if (!text) {
    banner.hidden = true;
    banner.textContent = '';
    return;
  }
  banner.hidden = false;
  banner.className = `info-banner ${level}`;
  banner.textContent = text;
}

function setInfoButtonsBusy(busyKinds) {
  const map = { auto: ['info-auto', '自动识别', '识别中…'], net: ['info-net', '联网搜索', '搜索中…'], ai: ['info-ai', 'AI复核', 'AI复核中…'] };
  const ctx = state.info;
  if (!ctx) return;
  for (const [kind, [id, idle, busy]] of Object.entries(map)) {
    const button = $(id);
    const isBusy = busyKinds.has(kind);
    button.disabled = isBusy || ctx.saving;
    button.textContent = isBusy ? busy : idle;
  }
  $('info-save').disabled = ctx.saving;
  $('info-cancel').disabled = ctx.saving;
}

async function openInfoModal(rel) {
  const res = await api('/api/info/load' + qs({ path: rel }));
  if (!res.ok) return;
  const typeSelect = formField('item_type');
  typeSelect.innerHTML = (res.item_types || []).map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join('');
  const statusSelect = formField('reading_status');
  statusSelect.innerHTML = (res.reading_statuses || []).map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join('');
  for (const el of document.querySelectorAll('#info-overlay [data-field]')) {
    const name = el.dataset.field;
    if (name === 'reading_status') {
      el.value = res.reading_status || 'unread';
    } else {
      el.value = res.form && res.form[name] != null ? res.form[name] : '';
    }
  }
  $('info-sub').textContent = res.path;
  infoBanner('');
  const ctx = {
    path: res.path,
    name: res.name,
    existing: res.existing,
    auto_on_open: res.auto_on_open,
    baseEntry: res.entry,
    extras: res.extras || {},
    labels: res.labels || {},
    busy: new Set(),
    saving: false,
    token: 0,
  };
  state.info = ctx;
  setInfoButtonsBusy(ctx.busy);
  show('info-overlay', true);
  if (res.auto_on_open) startInfoRequest('auto');
}

function closeInfoModal(notifyServer = true) {
  const ctx = state.info;
  if (!ctx) return;
  state.info = null;
  show('info-overlay', false);
  if (notifyServer) api('/api/info/cancel', { path: ctx.path }, { silent: true });
}

async function startInfoRequest(kind) {
  const ctx = state.info;
  if (!ctx || ctx.busy.has(kind) || ctx.saving) return;
  const snapshot = infoFormValues();
  const base = infoBaseEntry(ctx);
  const form = infoFormValues();
  ctx.busy.add(kind);
  setInfoButtonsBusy(ctx.busy);
  if (kind === 'auto') infoBanner('正在自动识别元数据…', 'info');
  let res;
  if (kind === 'auto') {
    res = await api('/api/info/recognize', { path: ctx.path }, { timeout: 120000 });
  } else if (kind === 'net') {
    res = await api('/api/info/network', { path: ctx.path, base_entry: base, form }, { timeout: 90000 });
  } else {
    res = await api('/api/info/review', { path: ctx.path }, { timeout: 240000 });
  }
  if (state.info !== ctx) return;
  ctx.busy.delete(kind);
  setInfoButtonsBusy(ctx.busy);
  if (!res.ok) {
    if (kind === 'auto') infoBanner('');
    return;
  }
  const title = kind === 'auto' ? '自动识别' : (kind === 'net' ? '联网搜索' : 'AI复核');
  const summary = res.summary || '';
  if (!res.entry) {
    if (kind === 'auto') infoBanner(summary || '没有识别到可靠元数据。', 'info');
    notify(summary || '没有识别到可靠元数据。', 'info');
    return;
  }
  const suggestion = res.form || formValuesFromEntry(res.entry);
  const current = infoFormValues();
  const { patch, conflicts } = mergeFieldPatch(snapshot, suggestion, current);
  if (!Object.keys(patch).length) {
    const lines = [summary || '已是最新，无需补全。'];
    if (conflicts.length) lines.push('保留手动修改：' + labelList(conflicts, ctx.labels));
    if (kind === 'auto') infoBanner(lines[0], 'info');
    notify(lines.join('\n\n'), 'info');
    return;
  }
  const lines = [summary && summary.trim() ? summary.trim() : entrySummary(res.entry)];
  lines.push('将补全字段：' + labelList(Object.keys(patch), ctx.labels));
  if (conflicts.length) lines.push('以下字段你已手动修改，保留现有值：' + labelList(conflicts, ctx.labels));
  if (kind !== 'auto') {
    const ok = await askConfirm({ title, message: lines.join('\n\n'), okText: '采纳' });
    if (state.info !== ctx) return;
    if (!ok) return;
  }
  applyPatchToInfo(patch, res.entry, res.extras);
  if (kind === 'auto') {
    infoBanner(summary || `已补全：${labelList(Object.keys(patch), ctx.labels)}`, 'ok');
    notify(summary || '自动识别完成。', 'info');
  }
}

async function saveInfo() {
  const ctx = state.info;
  if (!ctx || ctx.saving) return;
  const form = infoFormValues();
  if (!String(form.title || '').trim()) {
    notify('标题不能为空。', 'warning');
    formField('title').focus();
    return;
  }
  ctx.saving = true;
  setInfoButtonsBusy(ctx.busy);
  infoBanner('正在保存…', 'info');
  try {
    let answers = {};
    for (let round = 0; round < 12; round += 1) {
      const res = await api('/api/info/commit', {
        path: ctx.path,
        base_entry: infoBaseEntry(ctx),
        form: infoFormValues(),
        answers,
      }, { timeout: 180000 });
      if (state.info !== ctx) return;
      if (!res.ok) {
        infoBanner('');
        return;
      }
      if (res.done === false && res.confirm) {
        const confirm = res.confirm;
        const ok = await askConfirm({
          title: confirm.title || '信息',
          message: confirm.message,
          okText: '是',
          cancelText: '否',
        });
        if (state.info !== ctx) return;
        const next = { ...answers };
        next[confirm.type] = ok;
        answers = next;
        continue;
      }
      if (res.aborted) {
        infoBanner('');
        return;
      }
      state.info = null;
      show('info-overlay', false);
      notify(res.message || '已保存。', res.warning ? 'warning' : 'success');
      await refreshList();
      refreshProject();
      window.WKChat && window.WKChat.refreshCompletion && window.WKChat.refreshCompletion();
      return;
    }
    notify('已中止保存。', 'warning');
  } finally {
    if (state.info === ctx) {
      ctx.saving = false;
      setInfoButtonsBusy(ctx.busy);
      if (ctx.saving === false && $('info-banner').textContent === '正在保存…') infoBanner('');
    }
  }
}

function initInfoModal() {
  $('info-x').addEventListener('click', () => closeInfoModal(true));
  $('info-cancel').addEventListener('click', () => closeInfoModal(true));
  $('info-save').addEventListener('click', saveInfo);
  $('info-auto').addEventListener('click', () => startInfoRequest('auto'));
  $('info-net').addEventListener('click', () => startInfoRequest('net'));
  $('info-ai').addEventListener('click', () => startInfoRequest('ai'));
  $('info-overlay').addEventListener('click', (event) => {
    if (event.target === $('info-overlay')) closeInfoModal(true);
  });
}


function openParseModal(rel, item) {
  const name = rel.split('/').pop();
  const ctx = {
    rel,
    name,
    engine: 'arxiv',
    jobId: '',
    poller: null,
    running: false,
  };
  state.parse = ctx;
  $('parse-file').innerHTML = `<span>📕</span><span>${escapeHtml(rel)}</span>`;
  const engines = [
    ['arxiv', 'arXiv 源码', '原始 TeX 源码'],
    ['mineru', 'MinerU', 'PDF → Markdown / LaTeX'],
  ];
  $('parse-engines').innerHTML = engines.map(([value, title, desc]) => `
    <label class="engine-opt">
      <input type="radio" name="parse-engine" value="${value}" ${value === ctx.engine ? 'checked' : ''}>
      <div><strong>${escapeHtml(title)}</strong><span>${escapeHtml(desc)}</span></div>
    </label>
  `).join('');
  $('parse-engines').querySelectorAll('input[name="parse-engine"]').forEach((radio) => {
    radio.addEventListener('change', () => {
      if (ctx.running) return;
      ctx.engine = radio.value;
    });
  });
  $('parse-start').textContent = '开始解析';
  $('parse-start').disabled = false;
  $('parse-stop').hidden = true;
  $('parse-status').textContent = '';
  $('parse-log').hidden = true;
  $('parse-log').textContent = '';
  $('parse-progress').style.width = '0%';
  $('parse-progress').parentElement.classList.remove('indeterminate');
  show('parse-overlay', true);
}

function closeParseModal() {
  const ctx = state.parse;
  if (ctx && ctx.running && ctx.jobId) {
    askConfirm({ title: '解析进行中', message: '解析仍在后台运行，确定关闭？', okText: '关闭' })
      .then((ok) => { if (ok) doCloseParse(); });
    return;
  }
  doCloseParse();
}

function doCloseParse() {
  const ctx = state.parse;
  if (ctx && ctx.poller) ctx.poller.stop();
  state.parse = null;
  show('parse-overlay', false);
}

function appendLog(boxId, lines) {
  const box = $(boxId);
  if (!lines || !lines.length) return;
  box.hidden = false;
  box.textContent = (box.textContent ? box.textContent + '\n' : '') + lines.join('\n');
  box.scrollTop = box.scrollHeight;
}

async function startParse(confirm = false) {
  const ctx = state.parse;
  if (!ctx || ctx.running) return;
  const res = await api('/api/parse/start', { path: ctx.rel, engine: ctx.engine, confirm });
  if (state.parse !== ctx || !res.ok) return;
  if (res.started === false && res.confirm) {
    const ok = await askConfirm({
      title: res.confirm.title || '重新解析',
      message: res.confirm.message,
      okText: '继续',
    });
    if (state.parse !== ctx) return;
    if (ok) startParse(true);
    return;
  }
  if (!res.started) {
    if (res.message) notify(res.message, 'info');
    return;
  }
  ctx.running = true;
  ctx.jobId = res.job.id;
  $('parse-start').disabled = true;
  $('parse-status').textContent = res.job.message || '解析中…';
  $('parse-progress').style.width = '40%';
  $('parse-progress').parentElement.classList.add('indeterminate');
  ctx.poller = watchJob(res.job.id, {
    onUpdate(job) {
      if (state.parse !== ctx) return;
      appendLog('parse-log', job.log);
      if (job.message) $('parse-status').textContent = job.message;
    },
    onDone(job) {
      if (state.parse !== ctx) return;
      ctx.running = false;
      ctx.poller = null;
      $('parse-progress').parentElement.classList.remove('indeterminate');
      $('parse-progress').style.width = '100%';
      $('parse-status').textContent = job.message || '解析完成';
      $('parse-start').disabled = false;
      notify(job.message || '解析完成', 'success');
      refreshList();
      refreshProject();
    },
    onError(message, job) {
      if (state.parse !== ctx) return;
      ctx.running = false;
      ctx.poller = null;
      $('parse-progress').parentElement.classList.remove('indeterminate');
      $('parse-progress').style.width = '0%';
      $('parse-status').textContent = message || '解析失败';
      $('parse-start').disabled = false;
      notify(message || '解析失败', 'error');
      refreshList();
      refreshProject();
    },
  });
}

function initParseModal() {
  $('parse-close').addEventListener('click', closeParseModal);
  $('parse-start').addEventListener('click', () => startParse(false));
  $('parse-overlay').addEventListener('click', (event) => {
    if (event.target === $('parse-overlay')) closeParseModal();
  });
}


async function openTranslateModal(rel) {
  const options = await api('/api/translate/options');
  if (!options.ok) return;
  const name = rel.split('/').pop();
  const ctx = {
    rel,
    name,
    lang: (options.langs && options.langs[0] && options.langs[0].value) || 'zh-Hans',
    jobId: '',
    poller: null,
    running: false,
  };
  state.translate = ctx;
  $('tr-file').innerHTML = `<span>📄</span><span>${escapeHtml(rel)}</span>`;
  $('tr-provider').textContent = options.provider || '未配置';
  $('tr-lang').innerHTML = (options.langs || []).map((item) => `<option value="${escapeHtml(item.value)}">${escapeHtml(item.label)}</option>`).join('');
  $('tr-lang').value = ctx.lang;
  $('tr-start').disabled = false;
  $('tr-start').textContent = '开始翻译';
  $('tr-stop').hidden = true;
  $('tr-stop').disabled = false;
  $('tr-stop').textContent = '停止';
  $('tr-status').textContent = '';
  $('tr-log').hidden = true;
  $('tr-log').textContent = '';
  $('tr-progress').style.width = '0%';
  $('tr-progress').parentElement.classList.remove('indeterminate');
  show('tr-overlay', true);
}

function closeTranslateModal() {
  const ctx = state.translate;
  if (ctx && ctx.running && ctx.jobId) {
    askConfirm({ title: '翻译进行中', message: '翻译仍在后台进行，关闭窗口不会停止任务。确定关闭？', okText: '关闭' })
      .then((ok) => { if (ok) doCloseTranslate(); });
    return;
  }
  doCloseTranslate();
}

function doCloseTranslate() {
  const ctx = state.translate;
  if (ctx && ctx.poller) ctx.poller.stop();
  state.translate = null;
  show('tr-overlay', false);
}

async function startTranslate(confirm = false) {
  const ctx = state.translate;
  if (!ctx || ctx.running) return;
  const lang = $('tr-lang').value || ctx.lang;
  ctx.lang = lang;
  const res = await api('/api/translate/start', { path: ctx.rel, lang, confirm });
  if (state.translate !== ctx || !res.ok) return;
  if (res.started === false && res.confirm) {
    const ok = await askConfirm({
      title: res.confirm.title || '翻译',
      message: res.confirm.message,
      okText: '继续',
    });
    if (state.translate !== ctx) return;
    if (ok) startTranslate(true);
    return;
  }
  if (!res.started) {
    if (res.message) notify(res.message, 'info');
    return;
  }
  ctx.running = true;
  ctx.jobId = res.job.id;
  $('tr-start').disabled = true;
  $('tr-start').textContent = '翻译中…';
  $('tr-stop').hidden = false;
  $('tr-status').textContent = res.job.message || '准备中…';
  $('tr-progress').style.width = '0%';
  ctx.poller = watchJob(res.job.id, {
    onUpdate(job) {
      if (state.translate !== ctx) return;
      appendLog('tr-log', job.log);
      if (job.message) $('tr-status').textContent = job.message;
      if (job.total > 0) {
        const pct = Math.max(0, Math.min(100, Math.round((job.done / job.total) * 100)));
        $('tr-progress').style.width = `${pct}%`;
      } else {
        $('tr-progress').parentElement.classList.add('indeterminate');
      }
    },
    onDone(job) {
      if (state.translate !== ctx) return;
      ctx.running = false;
      ctx.poller = null;
      $('tr-progress').parentElement.classList.remove('indeterminate');
      $('tr-progress').style.width = '100%';
      $('tr-status').textContent = job.message || '已完成';
      $('tr-start').disabled = false;
      $('tr-start').textContent = '开始翻译';
      $('tr-stop').hidden = true;
      notify(job.message || '翻译完成', 'success');
      refreshList();
      refreshProject();
    },
    onError(message, job) {
      if (state.translate !== ctx) return;
      ctx.running = false;
      ctx.poller = null;
      $('tr-progress').parentElement.classList.remove('indeterminate');
      $('tr-status').textContent = message || '翻译失败';
      $('tr-start').disabled = false;
      $('tr-start').textContent = '开始翻译';
      $('tr-stop').hidden = true;
      notify(message || '翻译失败', 'error');
      refreshList();
      refreshProject();
    },
    onCancelled(job) {
      if (state.translate !== ctx) return;
      ctx.running = false;
      ctx.poller = null;
      $('tr-progress').parentElement.classList.remove('indeterminate');
      $('tr-status').textContent = '已取消';
      $('tr-start').disabled = false;
      $('tr-start').textContent = '开始翻译';
      $('tr-stop').hidden = true;
      notify('已取消翻译任务', 'warning');
      refreshList();
      refreshProject();
    },
  });
}

async function cancelTranslate() {
  const ctx = state.translate;
  if (!ctx || !ctx.running || !ctx.jobId) return;
  $('tr-stop').disabled = true;
  $('tr-stop').textContent = '正在停止…';
  $('tr-status').textContent = '正在停止…';
  await api(`/api/jobs/${encodeURIComponent(ctx.jobId)}/cancel`, {}, { silent: true });
}

function initTranslateModal() {
  $('tr-close').addEventListener('click', closeTranslateModal);
  $('tr-start').addEventListener('click', () => startTranslate(false));
  $('tr-stop').addEventListener('click', cancelTranslate);
  $('tr-overlay').addEventListener('click', (event) => {
    if (event.target === $('tr-overlay')) closeTranslateModal();
  });
}


async function openBatchModal() {
  const ctx = { items: [], running: false, poller: null };
  state.batch = ctx;
  $('batch-list').innerHTML = '<div class="list-empty">加载中…</div>';
  $('batch-log').hidden = true;
  $('batch-log').textContent = '';
  $('batch-progress').style.width = '0%';
  $('batch-status').textContent = '';
  $('batch-all').checked = false;
  $('batch-count').textContent = '';
  setBatchButtonsDisabled(false);
  show('batch-overlay', true);
  const res = await api('/api/batch/items');
  if (state.batch !== ctx || !res.ok) return;
  ctx.items = res.items || [];
  renderBatchList();
}

function closeBatchModal() {
  const ctx = state.batch;
  if (ctx && ctx.running) {
    notify('任务在后台继续运行。', 'info');
  }
  if (ctx && ctx.poller) ctx.poller.stop();
  state.batch = null;
  show('batch-overlay', false);
}

function setBatchButtonsDisabled(disabled) {
  $('batch-organize').disabled = disabled;
  $('batch-summarize').disabled = disabled;
  $('batch-export').disabled = disabled;
  $('batch-all').disabled = disabled;
  document.querySelectorAll('#batch-list input[type="checkbox"]').forEach((box) => { box.disabled = disabled; });
}

function renderBatchList() {
  const ctx = state.batch;
  if (!ctx) return;
  const box = $('batch-list');
  if (!ctx.items.length) {
    box.innerHTML = '<div class="list-empty">没有 PDF</div>';
    $('batch-count').textContent = '';
    $('batch-all').checked = false;
    return;
  }
  box.innerHTML = ctx.items.map((item) => {
    const sub = item.recognized
      ? [item.title, ...(item.authors || []), item.year].filter(Boolean).join(' · ')
      : '未识别';
    return `
      <label class="batch-item">
        <input type="checkbox" data-rel="${escapeHtml(item.rel)}">
        <div class="bi-main">
          <div class="bi-name">${escapeHtml(item.name)}</div>
          <div class="bi-sub">${escapeHtml(sub)}</div>
        </div>
        <span class="chip ${item.recognized ? 'ok' : 'warn'}">${item.recognized ? '已识别' : '待识别'}</span>
      </label>
    `;
  }).join('');
  const boxes = [...box.querySelectorAll('input[type="checkbox"]')];
  boxes.forEach((input) => input.addEventListener('change', updateBatchCount));
  updateBatchCount();
}

function selectedBatchRels() {
  const ctx = state.batch;
  if (!ctx) return [];
  const selected = new Set([...document.querySelectorAll('#batch-list input[data-rel]:checked')].map((box) => box.dataset.rel));
  return ctx.items.filter((item) => selected.has(item.rel)).map((item) => item.rel);
}

function updateBatchCount() {
  const ctx = state.batch;
  if (!ctx) return;
  const boxes = [...document.querySelectorAll('#batch-list input[data-rel]')];
  const checked = boxes.filter((box) => box.checked).length;
  $('batch-count').textContent = boxes.length ? `已选 ${checked} / 共 ${ctx.items.length} 篇` : '';
  $('batch-all').checked = boxes.length > 0 && checked === boxes.length;
  $('batch-all').indeterminate = checked > 0 && checked < boxes.length;
}

function runBatchJob(jobId, label) {
  const ctx = state.batch;
  if (!ctx) return;
  ctx.running = true;
  setBatchButtonsDisabled(true);
  $('batch-status').textContent = `${label}准备中…`;
  $('batch-log').hidden = true;
  $('batch-log').textContent = '';
  $('batch-progress').style.width = '0%';
  ctx.poller = watchJob(jobId, {
    onUpdate(job) {
      if (state.batch !== ctx) return;
      appendLog('batch-log', job.log);
      if (job.message) $('batch-status').textContent = job.message;
      if (job.total > 0) {
        const pct = Math.max(0, Math.min(100, Math.round((job.done / job.total) * 100)));
        $('batch-progress').style.width = `${pct}%`;
      }
    },
    onDone(job) {
      if (state.batch !== ctx) return;
      ctx.running = false;
      ctx.poller = null;
      $('batch-progress').style.width = '100%';
      $('batch-status').textContent = job.message || `${label}完成`;
      setBatchButtonsDisabled(false);
      notify(job.message || `${label}完成`, 'success');
      refreshList();
      refreshProject();
      reloadBatchItems();
    },
    onError(message, job) {
      if (state.batch !== ctx) return;
      ctx.running = false;
      ctx.poller = null;
      $('batch-status').textContent = message || `${label}失败`;
      setBatchButtonsDisabled(false);
      notify(message || `${label}失败`, 'error');
      refreshList();
      refreshProject();
      reloadBatchItems();
    },
  });
}

async function reloadBatchItems() {
  const ctx = state.batch;
  if (!ctx) return;
  const res = await api('/api/batch/items');
  if (state.batch !== ctx || !res.ok) return;
  ctx.items = res.items || [];
  renderBatchList();
}

async function batchOrganize() {
  const rels = selectedBatchRels();
  if (!rels.length) { notify('请先勾选 PDF。', 'warning'); return; }
  const res = await api('/api/batch/organize', { paths: rels });
  if (state.batch !== ctxBatch() || !res.ok) return;
  if (res.started === false) {
    notify(res.message || '没有可识别的 PDF。', 'info');
    return;
  }
  runBatchJob(res.job.id, '批量识别');
}

function ctxBatch() {
  return state.batch;
}

async function batchSummarize() {
  const rels = selectedBatchRels();
  if (!rels.length) { notify('请先勾选 PDF。', 'warning'); return; }
  const ok = await askConfirm({
    title: '批量 AI 总结',
    message: `将依次总结 ${rels.length} 个 PDF，继续吗？`,
    okText: '开始',
  });
  if (!ok) return;
  const res = await api('/api/batch/summarize', { paths: rels });
  if (!res.ok) return;
  if (res.started === false) {
    notify(res.message || '请选择已经识别的 PDF。', 'info');
    return;
  }
  runBatchJob(res.job.id, '批量 AI 总结');
}

async function batchExport() {
  const rels = selectedBatchRels();
  if (!rels.length) { notify('请先勾选 PDF。', 'warning'); return; }
  const res = await api('/api/batch/export-bibtex', { paths: rels });
  if (!res.ok) return;
  if (!res.count) {
    notify(res.message || '请选择已经识别的 PDF。', 'info');
    return;
  }
  downloadText(res.filename || 'library.bib', res.content);
  notify(`已导出 ${res.count} 条记录。`, 'success');
}

function initBatchModal() {
  $('batch-close').addEventListener('click', closeBatchModal);
  $('btn-batch').addEventListener('click', openBatchModal);
  $('batch-all').addEventListener('change', () => {
    const checked = $('batch-all').checked;
    document.querySelectorAll('#batch-list input[data-rel]').forEach((box) => { box.checked = checked; });
    updateBatchCount();
  });
  $('batch-organize').addEventListener('click', batchOrganize);
  $('batch-summarize').addEventListener('click', batchSummarize);
  $('batch-export').addEventListener('click', batchExport);
  $('batch-overlay').addEventListener('click', (event) => {
    if (event.target === $('batch-overlay')) closeBatchModal();
  });
}


function statusLineHtml(prefix, ok, message) {
  return `<span class="status-mark ${ok ? 'ok' : 'bad'}">${ok ? '✓' : '✗'}</span><span><strong>${escapeHtml(prefix)}</strong> ${escapeHtml(message || '')}</span>`;
}

function applySettings(res) {
  const settings = res.settings || {};
  const status = res.status || {};
  $('set-mineru-status').innerHTML = statusLineHtml('MinerU', Boolean(status.mineru && status.mineru.ok), (status.mineru && status.mineru.message) || '');
  const tr = status.translate || {};
  $('set-translate-status').innerHTML = statusLineHtml(tr.provider_name || '翻译服务', Boolean(tr.ok), tr.message || '');
  const select = $('set-translate');
  select.innerHTML = (settings.translate_providers || []).map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`).join('');
  select.value = settings.translate_provider || 'deepl_oneshot';
  $('set-tex-bin').value = settings.tex_bin_dir || '';
  $('set-mineru-token').value = '';
  $('set-mineru-token').placeholder = settings.mineru_token_set
    ? '已保存 Token；留空表示不修改当前值'
    : '尚未保存 Token，请粘贴 MINERU_TOKEN';
}

async function openSettingsModal() {
  show('set-overlay', true);
  $('set-mineru-status').innerHTML = '<span class="muted">正在检查 MinerU 服务状态…</span>';
  $('set-translate-status').innerHTML = '<span class="muted">正在检查翻译服务状态…</span>';
  $('set-mineru-token').value = '';
  const res = await api('/api/settings', null, { silent: true, timeout: 60000 });
  if (!res.ok) {
    $('set-mineru-status').textContent = '设置读取失败。';
    $('set-translate-status').textContent = '';
    notify(res.message || '设置读取失败。', 'error');
    return;
  }
  applySettings(res);
}

function closeSettingsModal() {
  show('set-overlay', false);
}

async function saveSettings() {
  const payload = {
    mineru_token: $('set-mineru-token').value.trim(),
    tex_bin_dir: $('set-tex-bin').value.trim(),
    translate_provider: $('set-translate').value,
  };
  $('set-save').disabled = true;
  $('set-save').textContent = '保存中…';
  try {
    const res = await api('/api/settings/save', payload, { timeout: 60000 });
    if (!res.ok) return;
    applySettings(res);
    notify(res.message || '已保存', 'success');
  } finally {
    $('set-save').disabled = false;
    $('set-save').textContent = '保存';
  }
}

function initSettingsModal() {
  $('btn-settings').addEventListener('click', openSettingsModal);
  $('set-x').addEventListener('click', closeSettingsModal);
  $('set-close').addEventListener('click', closeSettingsModal);
  $('set-save').addEventListener('click', saveSettings);
  $('set-overlay').addEventListener('click', (event) => {
    if (event.target === $('set-overlay')) closeSettingsModal();
  });
}


async function openSkillsModal() {
  state.skills = { items: [], active: null, dirty: false };
  show('skills-overlay', true);
  await loadSkills();
}

function closeSkillsModal() {
  if (state.skills.dirty) {
    askConfirm({ title: '未保存', message: '放弃未保存的修改？', okText: '关闭', danger: true })
      .then((ok) => {
        if (!ok) return;
        state.skills.dirty = false;
        show('skills-overlay', false);
      });
    return;
  }
  show('skills-overlay', false);
}

async function loadSkills(selectName = null) {
  const res = await api('/api/skills');
  if (!res.ok) return;
  const ctx = state.skills;
  ctx.items = res.skills || [];
  ctx.dirty = false;
  const target = selectName || (ctx.active && ctx.items.some((item) => item.name === ctx.active) ? ctx.active : (ctx.items[0] ? ctx.items[0].name : null));
  ctx.active = target;
  renderSkills();
}

function renderSkills() {
  const ctx = state.skills;
  const list = $('skills-list');
  if (!ctx.items.length) {
    list.innerHTML = '<div class="list-empty">还没有 Skill</div>';
  } else {
    list.innerHTML = ctx.items.map((item) => `
      <button type="button" class="skill-item${item.name === ctx.active ? ' active' : ''}" data-name="${escapeHtml(item.name)}">${escapeHtml(item.name)}</button>
    `).join('');
  }
  const active = ctx.items.find((item) => item.name === ctx.active) || null;
  $('skill-editor').value = active ? (active.content || '') : '';
  $('skill-editor').disabled = !active;
  $('skill-save').disabled = !active;
  $('skill-delete').disabled = !active;
  $('skill-name-bar').textContent = active ? active.name : '未选择';
}

function guardSkillDirty() {
  if (!state.skills.dirty) return Promise.resolve(true);
  return askConfirm({ title: '未保存', message: '放弃未保存的修改？', okText: '继续', danger: true });
}

async function selectSkill(name) {
  if (state.skills.active === name) return;
  const ok = await guardSkillDirty();
  if (!ok) return;
  state.skills.active = name;
  state.skills.dirty = false;
  renderSkills();
}

async function newSkill() {
  const ok = await guardSkillDirty();
  if (!ok) return;
  const value = await promptDialog({ title: '新建 Skill', placeholder: 'literature-summary', okText: '创建' });
  if (value === null) return;
  const name = value.trim();
  if (!name) return;
  const res = await api('/api/skills/new', { name });
  if (!res.ok) return;
  state.skills.active = res.name;
  state.skills.dirty = false;
  await loadSkills(res.name);
  notify(res.existed ? '已存在' : `已创建 ${res.name}`, res.existed ? 'info' : 'success');
}

async function importSkillFile(event) {
  const input = event.target;
  const file = input.files && input.files[0];
  input.value = '';
  if (!file) return;
  const ok = await guardSkillDirty();
  if (!ok) return;
  let text = '';
  try {
    text = await file.text();
  } catch (_) {
    notify('读取文件失败。', 'error');
    return;
  }
  let res = await api('/api/skills/import', { filename: file.name, text, overwrite: false });
  if (!res.ok) return;
  if (res.needs_confirm) {
    const overwrite = await askConfirm({ title: '导入 Skill', message: res.message || `覆盖 ${res.name}？`, okText: '覆盖', danger: true });
    if (!overwrite) return;
    res = await api('/api/skills/import', { filename: file.name, text, overwrite: true });
    if (!res.ok) return;
  }
  state.skills.active = res.name;
  state.skills.dirty = false;
  await loadSkills(res.name);
  notify(res.message || `已导入 ${res.name}`, 'success');
  window.WKChat && window.WKChat.refreshCompletion && window.WKChat.refreshCompletion();
}

async function deleteSkill() {
  const ctx = state.skills;
  const active = ctx.items.find((item) => item.name === ctx.active);
  if (!active) return;
  const ok = await askConfirm({ title: '删除 Skill', message: `删除 ${active.name}？`, okText: '删除', danger: true });
  if (!ok) return;
  const res = await api('/api/skills/delete', { name: active.name });
  if (!res.ok) return;
  ctx.dirty = false;
  ctx.active = null;
  await loadSkills();
  notify(res.message || '已删除。', 'success');
  window.WKChat && window.WKChat.refreshCompletion && window.WKChat.refreshCompletion();
}

async function saveSkill() {
  const ctx = state.skills;
  if (!ctx.active) return;
  const content = $('skill-editor').value;
  const res = await api('/api/skills/save', { name: ctx.active, content });
  if (!res.ok) return;
  const item = ctx.items.find((entry) => entry.name === ctx.active);
  if (item) item.content = content;
  ctx.dirty = false;
  notify(res.message || '已保存。', 'success');
  window.WKChat && window.WKChat.refreshCompletion && window.WKChat.refreshCompletion();
}

function initSkillsModal() {
  $('skills-x').addEventListener('click', closeSkillsModal);
  $('skills-close').addEventListener('click', closeSkillsModal);
  $('skill-new').addEventListener('click', newSkill);
  $('skill-import').addEventListener('click', () => $('skill-file').click());
  $('skill-file').addEventListener('change', importSkillFile);
  $('skill-delete').addEventListener('click', deleteSkill);
  $('skill-save').addEventListener('click', saveSkill);
  $('skills-list').addEventListener('click', (event) => {
    const button = event.target.closest('.skill-item');
    if (button) selectSkill(button.dataset.name);
  });
  $('skill-editor').addEventListener('input', () => { state.skills.dirty = true; });
  $('skills-overlay').addEventListener('click', (event) => {
    if (event.target === $('skills-overlay')) closeSkillsModal();
  });
}


async function openDocs(name = 'index') {
  closeMenu();
  show('docs-overlay', true);
  const res = await api('/api/docs' + qs({ name }));
  if (!res.ok) return;
  state.docsCache = res;
  $('docs-title').textContent = res.title || '帮助';
  const tabs = $('docs-tabs');
  const docList = res.docs || [];
  tabs.hidden = docList.length <= 1;
  tabs.innerHTML = docList.length > 1 ? docList.map((doc) => `
    <button type="button" class="fm-tab${doc.name === res.name ? ' active' : ''}" data-doc="${escapeHtml(doc.name)}">${escapeHtml(doc.title)}</button>
  `).join('') : '';
  $('docs-body').innerHTML = res.html || '';
  $('docs-body').scrollTop = 0;
}

function closeDocsModal() {
  show('docs-overlay', false);
}

function initDocsModal() {
  $('btn-help').addEventListener('click', () => openDocs('index'));
  $('docs-close').addEventListener('click', closeDocsModal);
  $('docs-tabs').addEventListener('click', (event) => {
    const tab = event.target.closest('[data-doc]');
    if (tab) openDocs(tab.dataset.doc);
  });
  $('docs-body').addEventListener('click', (event) => {
    const link = event.target.closest('a[data-doc]');
    if (!link) return;
    event.preventDefault();
    openDocs(link.dataset.doc);
  });
  $('docs-overlay').addEventListener('click', (event) => {
    if (event.target === $('docs-overlay')) closeDocsModal();
  });
}


async function refreshLogs() {
  const res = await api('/api/logs');
  if (!res.ok) return;
  $('logs-file').textContent = res.file || '';
  const text = (res.lines || []).join('\n');
  $('logs-text').textContent = text || '暂无日志。';
  $('logs-text').scrollTop = $('logs-text').scrollHeight;
}

function openLogsModal() {
  show('logs-overlay', true);
  $('logs-text').textContent = '正在读取日志…';
  refreshLogs();
}

function closeLogsModal() {
  show('logs-overlay', false);
}

function initLogsModal() {
  $('btn-logs').addEventListener('click', openLogsModal);
  $('logs-x').addEventListener('click', closeLogsModal);
  $('logs-refresh').addEventListener('click', refreshLogs);
  $('logs-open').addEventListener('click', async () => {
    const res = await api('/api/logs/open', {});
    if (res.ok) notify('已打开日志文件', 'success');
  });
  $('logs-overlay').addEventListener('click', (event) => {
    if (event.target === $('logs-overlay')) closeLogsModal();
  });
}


function initAskPrompt() {
  $('ask-ok').addEventListener('click', () => resolveAsk(true));
  $('ask-cancel').addEventListener('click', () => resolveAsk(false));
  $('prompt-ok').addEventListener('click', () => resolvePrompt($('prompt-input').value));
  $('prompt-cancel').addEventListener('click', () => resolvePrompt(null));
  $('prompt-input').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') { event.preventDefault(); resolvePrompt($('prompt-input').value); }
  });
  $('ask-overlay').addEventListener('click', (event) => {
    if (event.target === $('ask-overlay')) resolveAsk(false);
  });
  $('prompt-overlay').addEventListener('click', (event) => {
    if (event.target === $('prompt-overlay')) resolvePrompt(null);
  });
}

function isEditableTarget(target) {
  if (!target || !target.closest) return false;
  return Boolean(target.closest('input, textarea, select, [contenteditable="true"], [contenteditable=""]'));
}

function hasOpenOverlay() {
  return Boolean(document.querySelector('.overlay:not([hidden])'));
}

function focusExplorerSearch() {
  const explorer = $('pane-explorer');
  if (explorer && explorer.hidden) setPaneVisible(explorer, true);
  const input = $('search-input');
  if (!input) return;
  input.focus();
  input.select();
}

function selectedListingItem() {
  if (!state.selected) return null;
  const item = findListingItem(state.selected.rel, state.selected.kind);
  return item ? state.selected : null;
}

function copySelectedRow(cut) {
  const item = selectedListingItem();
  if (!item) return false;
  state.fileClipboard = { rel: item.rel, kind: item.kind, mode: cut ? 'cut' : 'copy' };
  updateRowSelection();
  const name = item.rel.split('/').pop();
  notify(cut ? `已剪切：${name}` : `已复制：${name}`, 'info');
  return true;
}

function explorerVisible() {
  const explorer = $('pane-explorer');
  return Boolean(explorer && !explorer.hidden && (!state.maxPane || state.maxPane === explorer));
}

function moveFileSelection(delta) {
  if (!explorerVisible()) return false;
  const rows = Array.from(document.querySelectorAll('#file-list .file-row'));
  if (!rows.length) return false;
  let index = -1;
  if (state.selected) {
    index = rows.findIndex((row) => row.dataset.rel === state.selected.rel && row.dataset.kind === state.selected.kind);
  }
  if (index < 0) index = delta > 0 ? -1 : rows.length;
  const row = rows[Math.min(rows.length - 1, Math.max(0, index + delta))];
  selectRow(row);
  row.scrollIntoView({ block: 'nearest' });
  return true;
}

async function pasteFileClipboard() {
  const clip = state.fileClipboard;
  if (!clip) return;
  const res = await api('/api/action/transfer', {
    path: clip.rel,
    dest: state.rel || '',
    mode: clip.mode === 'cut' ? 'move' : 'copy',
  });
  if (!res.ok) return;
  if (res.unchanged) {
    notify(res.message || '文件已在当前文件夹', 'info');
    return;
  }
  if (clip.mode === 'cut') {
    state.fileClipboard = null;
    if (state.selected && state.selected.rel === clip.rel) state.selected = null;
  }
  notify(res.message || (clip.mode === 'cut' ? '已移动' : '已复制'), 'success');
  await refreshList();
  refreshProject();
}

function visibleDocPanes() {
  const stack = $('pane-stack');
  if (!stack || !state.project) return [];
  return Array.from(stack.querySelectorAll(':scope > .doc-pane'))
    .filter((pane) => !pane.hidden && (!state.maxPane || pane === state.maxPane));
}

function activeDocPane() {
  const visible = visibleDocPanes();
  if (!visible.length) return null;
  const focused = document.activeElement && document.activeElement.closest
    ? document.activeElement.closest('.doc-pane') : null;
  if (focused && visible.includes(focused)) return focused;
  if (state.activeDoc && visible.includes(state.activeDoc)) return state.activeDoc;
  return visible[visible.length - 1];
}

function activePdfRel() {
  const visible = visibleDocPanes().filter((pane) => pane.dataset.mode === 'pdf');
  if (visible.length) {
    const focused = document.activeElement && document.activeElement.closest
      ? document.activeElement.closest('.doc-pane') : null;
    if (focused && visible.includes(focused)) return focused.dataset.rel || '';
    if (state.activeDoc && visible.includes(state.activeDoc)) return state.activeDoc.dataset.rel || '';
    return visible[visible.length - 1].dataset.rel || '';
  }
  if (state.selected && state.selected.kind === 'file' && /\.pdf$/i.test(state.selected.rel || '')) {
    return state.selected.rel;
  }
  return '';
}

const ESC_OVERLAY_ORDER = [
  ['pdfpick-overlay', closePdfPick],
  ['info-overlay', () => closeInfoModal(true)],
  ['parse-overlay', closeParseModal],
  ['tr-overlay', closeTranslateModal],
  ['batch-overlay', closeBatchModal],
  ['skills-overlay', closeSkillsModal],
  ['set-overlay', closeSettingsModal],
  ['docs-overlay', closeDocsModal],
  ['logs-overlay', closeLogsModal],
];

function closeActiveOverlay() {
  if (!$('ask-overlay').hidden) { resolveAsk(false); return true; }
  if (!$('prompt-overlay').hidden) { resolvePrompt(null); return true; }
  for (const [id, handler] of ESC_OVERLAY_ORDER) {
    const node = $(id);
    if (node && !node.hidden) { handler(); return true; }
  }
  return false;
}

function initGlobalKeys() {
  document.addEventListener('mousedown', (event) => {
    if (state.menuEl && !state.menuEl.contains(event.target)) closeMenu();
  });
  window.addEventListener('resize', closeMenu);
  window.addEventListener('blur', closeMenu);
  document.addEventListener('keydown', (event) => {
    const editable = isEditableTarget(event.target);
    const key = (event.key || '').toLowerCase();
    if (event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey && key === 'w') {
      if (hasOpenOverlay()) {
        if (closeActiveOverlay()) {
          event.preventDefault();
          return;
        }
      } else {
        const pane = activeDocPane();
        if (pane) {
          event.preventDefault();
          closePane(pane);
          return;
        }
      }
    }
    if (state.project && !hasOpenOverlay() && event.shiftKey && event.altKey
        && !event.ctrlKey && !event.metaKey && key === 'c') {
      const pdfRel = activePdfRel();
      if (pdfRel) {
        event.preventDefault();
        copyProjectPath(pdfRel);
        return;
      }
    }
    if (state.project && !hasOpenOverlay() && event.ctrlKey && !event.altKey && !event.metaKey && key === 'f') {
      event.preventDefault();
      focusExplorerSearch();
      return;
    }
    if (state.project && !editable && !hasOpenOverlay() && !event.altKey && !event.metaKey) {
      const textSelection = window.getSelection ? String(window.getSelection() || '') : '';
      if (!event.ctrlKey && !event.shiftKey && !event.isComposing
          && (key === 'arrowup' || key === 'arrowdown')) {
        if (moveFileSelection(key === 'arrowdown' ? 1 : -1)) { event.preventDefault(); return; }
      }
      if (explorerVisible()) {
        if (!event.ctrlKey && !event.shiftKey && !event.isComposing && !event.repeat
            && key === 'enter' && !state.menuEl) {
          const control = event.target && event.target.closest
            ? event.target.closest('button, a, [role="button"]') : null;
          const item = selectedListingItem();
          if (item && !control) {
            event.preventDefault();
            if (item.kind === 'dir') enterDir(item.rel);
            else handleAction('view', item.rel, { kind: item.kind });
            return;
          }
        }
        if (event.ctrlKey && !event.shiftKey && key === 'c') {
          if (!textSelection && copySelectedRow(false)) { event.preventDefault(); return; }
        }
        if (event.ctrlKey && !event.shiftKey && key === 'x') {
          if (copySelectedRow(true)) { event.preventDefault(); return; }
        }
        if (event.ctrlKey && !event.shiftKey && key === 'v') {
          if (state.fileClipboard) { event.preventDefault(); pasteFileClipboard(); return; }
        }
        if (!event.ctrlKey && key === 'f2' && selectedListingItem()) {
          event.preventDefault();
          const item = selectedListingItem();
          handleAction('rename', item.rel, { kind: item.kind });
          return;
        }
        if (!event.ctrlKey && key === 'delete' && selectedListingItem()) {
          event.preventDefault();
          const item = selectedListingItem();
          handleAction('delete', item.rel, { kind: item.kind });
          return;
        }
        if (!event.ctrlKey && key === 'backspace' && state.listing && state.listing.can_up) {
          event.preventDefault();
          enterDir(state.listing.parent);
          return;
        }
      }
      if (event.ctrlKey && !event.shiftKey && key === 'z') {
        event.preventDefault();
        $('btn-undo').click();
        return;
      }
    }
    if (event.key === 'Escape') {
      if (state.menuEl) { closeMenu(); return; }
      if (document.querySelector('.pdf-tags-panel')) { closePdfTags(); return; }
      if (!$('ask-overlay').hidden) { resolveAsk(false); return; }
      if (!$('prompt-overlay').hidden) { resolvePrompt(null); return; }
      for (const [id, handler] of ESC_OVERLAY_ORDER) {
        const node = $(id);
        if (node && !node.hidden) {
          event.preventDefault();
          handler();
          return;
        }
      }
      if (state.maxPane) {
        state.maxPane = null;
        syncPanes();
      }
    }
  });
}

async function checkBuildMeta() {
  try {
    const response = await fetch('/api/version', { cache: 'no-store' });
    const data = await response.json();
    const meta = document.querySelector('meta[name="wkn-build"]');
    if (meta && data && data.build && meta.content !== data.build) {
      const key = 'wkn-reloaded-build';
      if (sessionStorage.getItem(key) !== data.build) {
        sessionStorage.setItem(key, data.build);
        location.reload();
      }
    }
  } catch (_) {   }
}

const WK = {
  state, api, notify, askConfirm, promptDialog, openMenu, watchJob, startBackgroundJob,
  refreshList, refreshProject, renderProjectHeader, openDocs, closeDocsModal,
  escapeHtml, clipText, openViewer, handleAction, qs, show, downloadText, copyText,
  openSkills: openSkillsModal,
};
window.WK = WK;

async function boot() {
  const chatPane = $('pane-chat');
  if (chatPane && window.WKAIChat && typeof window.WKAIChat.mount === 'function') {
    window.WKChat = window.WKAIChat.mount(chatPane, { legacyIds: true });
  }
  initAskPrompt();
  initGlobalKeys();
  initExplorer();
  initPanes();
  initInfoModal();
  initParseModal();
  initTranslateModal();
  initBatchModal();
  initSettingsModal();
  initSkillsModal();
  initDocsModal();
  initLogsModal();
  initPdfPick();

  $('empty-open').addEventListener('click', () => pickProject());

  checkBuildMeta();
  const res = await api('/api/bootstrap', null, { silent: true });
  if (!res.ok) {
    notify(res.message || '无法初始化服务。', 'error');
    $('empty-hint').textContent = '无法连接本地服务，请刷新重试。';
    show('empty-view', true);
    return;
  }
  if (Array.isArray(res.text_exts)) state.textExts = new Set(res.text_exts);
  state.lastProject = (res.project && res.project.root) || '';
  if (res.project) {
    applyProject(res.project);
  } else {
    applyProject(null);
  }
  if (window.WKChat) window.WKChat.init();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot);
} else {
  boot();
}
