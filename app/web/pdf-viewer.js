(function () {
  const BASE = '/static/vendor/pdfjs/';
  const BASE_SCALE = 96 / 72;
  const PAD_X = 16;
  const PAD_Y = 12;
  const SPREAD_GAP = 12;
  const MIN_SCALE = 0.08;
  const MAX_SCALE = 8;
  const ZOOM_PRESETS = [25, 33, 50, 67, 75, 90, 100, 110, 125, 150, 175, 200, 250, 300, 400, 500];
  const ICONS = {
    first: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 5v14"/><path d="M18 6l-8 6 8 6V6z"/></svg>',
    prev: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 6l-6 6 6 6"/></svg>',
    next: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>',
    last: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 5v14"/><path d="M6 6l8 6-8 6V6z"/></svg>',
    zoomOut: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 12h12"/></svg>',
    zoomIn: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 12h12M12 6v12"/></svg>',
    fitWidth: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7v10M21 7v10"/><path d="M7 12h10"/><path d="M9.5 9.5L7 12l2.5 2.5"/><path d="M14.5 9.5L17 12l-2.5 2.5"/></svg>',
    fitPage: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 9V4h5"/><path d="M20 9V4h-5"/><path d="M4 15v5h5"/><path d="M20 15v5h-5"/></svg>',
  };
  let enginePromise = null;
  let activeViewer = null;

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function safeLinkUrl(raw) {
    const text = String(raw || '').trim();
    if (!text) return '';
    try {
      const url = new URL(text);
      if (['http:', 'https:', 'mailto:', 'tel:'].includes(url.protocol)) return url.href;
    } catch (_) {   }
    if (/^(?:www\.|[a-z0-9-]+\.[a-z]{2,})(?:[/?#]|$)/i.test(text)) {
      try {
        const url = new URL('https://' + text);
        if (url.protocol === 'https:') return url.href;
      } catch (_) {   }
    }
    return '';
  }

  function loadEngine() {
    if (window.pdfjsLib) return Promise.resolve(window.pdfjsLib);
    if (!enginePromise) {
      enginePromise = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = BASE + 'pdf.min.js';
        script.onload = () => {
          if (!window.pdfjsLib) {
            reject(new Error('PDF engine unavailable'));
            return;
          }
          window.pdfjsLib.GlobalWorkerOptions.workerSrc = BASE + 'pdf.worker.min.js';
          resolve(window.pdfjsLib);
        };
        script.onerror = () => reject(new Error('PDF engine unavailable'));
        document.head.appendChild(script);
      }).catch((err) => {
        enginePromise = null;
        throw err;
      });
    }
    return enginePromise;
  }

  function mount(container, url, options) {
    options = options || {};
    if (typeof container._wkPdfCleanup === 'function') {
      try { container._wkPdfCleanup(); } catch (_) {   }
    }
    container.innerHTML = '';
    container.classList.add('pdf-body', 'wk-pdf-shell');
    container.tabIndex = -1;
    const standalone = Boolean(options.standalone);
    if (standalone) container.dataset.pdfStandalone = 'true';

    let disposed = false;
    let engine = null;
    let loadingTask = null;
    let pdf = null;
    let pagesEl = null;
    let scroll = null;
    let toolbar = null;
    let pageInput = null;
    let pageTotal = null;
    let zoomInput = null;
    let resizeObserver = null;
    let intersectionObserver = null;
    let resizeTimer = 0;
    let layoutRaf = 0;
    let scrollRaf = 0;
    let anchor = null;
    let ready = false;
    const pages = [];
    const disposers = [];
    const backStack = [];
    let forwardStack = [];
    let totalPages = 0;
    let currentPage = 1;
    let maxBaseWidth = 0;
    let maxBaseHeight = 0;
    let scaleMode = 'fit-width';
    let customScale = BASE_SCALE;
    let activeScale = BASE_SCALE;
    let spread = false;

    const cleanup = () => {
      if (disposed) return;
      disposed = true;
      clearTimeout(resizeTimer);
      if (layoutRaf) cancelAnimationFrame(layoutRaf);
      if (scrollRaf) cancelAnimationFrame(scrollRaf);
      if (resizeObserver) resizeObserver.disconnect();
      if (intersectionObserver) intersectionObserver.disconnect();
      disposers.forEach((fn) => {
        try { fn(); } catch (_) {   }
      });
      pages.forEach((item) => releasePage(item, true));
      try {
        if (pdf) pdf.destroy();
        else if (loadingTask) loadingTask.destroy();
      } catch (_) {   }
      if (activeViewer === container) activeViewer = null;
      container.classList.remove('wk-pdf-shell');
      container._wkPdfCleanup = null;
    };
    container._wkPdfCleanup = cleanup;

    const cancelTasks = (item) => {
      if (item.renderTask) {
        try { item.renderTask.cancel(); } catch (_) {   }
        item.renderTask = null;
      }
      if (item.textTask) {
        try { item.textTask.cancel(); } catch (_) {   }
        item.textTask = null;
      }
    };

    const clearText = (item) => {
      if (item.textTask) {
        try { item.textTask.cancel(); } catch (_) {   }
        item.textTask = null;
      }
      item.text.innerHTML = '';
    };

    const releasePage = (item, force) => {
      item.visible = false;
      item.renderToken += 1;
      item.textToken += 1;
      cancelTasks(item);
      if (item.linksEl) item.linksEl.innerHTML = '';
      if (!force && item.renderedScale === 0) return;
      clearText(item);
      item.canvas.width = 0;
      item.canvas.height = 0;
      item.renderedScale = 0;
    };

    const pageTop = (item) => (
      item.wrap.getBoundingClientRect().top
      - scroll.getBoundingClientRect().top
      + scroll.scrollTop
    );

    const captureAnchor = () => {
      if (!pages.length || !scroll) return;
      const top = scroll.scrollTop;
      for (let index = 0; index < pages.length; index += 1) {
        const item = pages[index];
        const start = pageTop(item);
        const height = Math.max(1, item.wrap.getBoundingClientRect().height);
        if (top < start + height || index === pages.length - 1) {
          anchor = { index, ratio: Math.max(0, Math.min(1, (top - start) / height)) };
          return;
        }
      }
    };

    const restoreAnchor = () => {
      if (!anchor || !pages.length || !scroll) return;
      const item = pages[Math.min(anchor.index, pages.length - 1)];
      if (!item) return;
      const height = item.wrap.getBoundingClientRect().height;
      scroll.scrollTop = Math.max(0, pageTop(item) + anchor.ratio * height);
    };

    const currentLocation = () => {
      captureAnchor();
      return {
        index: anchor ? anchor.index : 0,
        ratio: anchor ? anchor.ratio : 0,
        scrollLeft: scroll ? scroll.scrollLeft : 0,
      };
    };

    const restoreLocation = (location) => {
      if (!location || !pages.length || !scroll) return;
      const index = Math.max(0, Math.min(Number(location.index) || 0, pages.length - 1));
      const item = pages[index];
      const height = item.wrap.getBoundingClientRect().height;
      currentPage = item.num;
      scroll.scrollTop = Math.max(0, pageTop(item) + (location.ratio || 0) * height);
      scroll.scrollLeft = location.scrollLeft || 0;
      updateControls();
    };

    const pushBack = (location) => {
      backStack.push(location || currentLocation());
      if (backStack.length > 80) backStack.shift();
      forwardStack = [];
    };

    const goBack = () => {
      if (!backStack.length) return false;
      forwardStack.push(currentLocation());
      restoreLocation(backStack.pop());
      return true;
    };

    const goForward = () => {
      if (!forwardStack.length) return false;
      backStack.push(currentLocation());
      restoreLocation(forwardStack.pop());
      return true;
    };

    const percentFromScale = (scale) => Math.max(1, Math.round((scale / BASE_SCALE) * 100));

    toolbar = document.createElement('div');
    toolbar.className = 'pdf-toolbar';
    toolbar.setAttribute('role', 'toolbar');
    toolbar.setAttribute('aria-label', 'PDF 工具栏');
    toolbar.innerHTML = `
      <div class="pdf-tool-group">
        <button type="button" class="pdf-tb-btn" data-action="first" title="第一页 (Home)" aria-label="第一页" disabled>${ICONS.first}</button>
        <button type="button" class="pdf-tb-btn" data-action="prev" title="上一页 (←)" aria-label="上一页" aria-keyshortcuts="ArrowLeft" disabled>${ICONS.prev}</button>
        <span class="pdf-page-box"><input class="pdf-page-input" type="text" inputmode="numeric" aria-label="页码" autocomplete="off" value="1" disabled><span class="pdf-page-total">/ 0</span></span>
        <button type="button" class="pdf-tb-btn" data-action="next" title="下一页 (→)" aria-label="下一页" aria-keyshortcuts="ArrowRight" disabled>${ICONS.next}</button>
        <button type="button" class="pdf-tb-btn" data-action="last" title="最后一页 (End)" aria-label="最后一页" disabled>${ICONS.last}</button>
      </div>
      <div class="pdf-tool-group">
        <button type="button" class="pdf-tb-btn" data-action="zoom-out" title="缩小" aria-label="缩小" disabled>${ICONS.zoomOut}</button>
        <input class="pdf-zoom-input" type="text" inputmode="decimal" aria-label="缩放比例" autocomplete="off" value="100%" disabled>
        <button type="button" class="pdf-tb-btn" data-action="zoom-in" title="放大" aria-label="放大" disabled>${ICONS.zoomIn}</button>
        <button type="button" class="pdf-tb-btn" data-action="fit-width" title="适应宽度" aria-label="适应宽度" aria-pressed="true" disabled>${ICONS.fitWidth}</button>
        <button type="button" class="pdf-tb-btn" data-action="fit-page" title="适应页面" aria-label="适应页面" aria-pressed="false" disabled>${ICONS.fitPage}</button>
      </div>`;

    scroll = document.createElement('div');
    scroll.className = 'pdf-scroll';
    scroll.tabIndex = -1;
    const status = document.createElement('div');
    status.className = 'pdf-status';
    status.textContent = '正在加载 PDF…';
    scroll.appendChild(status);
    container.append(toolbar, scroll);

    pageInput = toolbar.querySelector('.pdf-page-input');
    pageTotal = toolbar.querySelector('.pdf-page-total');
    zoomInput = toolbar.querySelector('.pdf-zoom-input');
    const actionBtn = (name) => toolbar.querySelector(`[data-action="${name}"]`);

    const syncZoomInput = () => {
      if (!zoomInput) return;
      if (document.activeElement !== zoomInput) {
        zoomInput.value = `${percentFromScale(activeScale)}%`;
      }
      [['fit-width', 'fit-width'], ['fit-page', 'fit-page']].forEach(([action, mode]) => {
        const btn = actionBtn(action);
        if (!btn) return;
        const active = scaleMode === mode;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
    };

    const syncPageInput = () => {
      if (!pageInput) return;
      if (document.activeElement !== pageInput) pageInput.value = String(currentPage);
      if (pageTotal) pageTotal.textContent = `/ ${totalPages || 0}`;
    };

    const updateControls = () => {
      if (!ready) return;
      syncPageInput();
      const firstBtn = actionBtn('first');
      const prevBtn = actionBtn('prev');
      const nextBtn = actionBtn('next');
      const lastBtn = actionBtn('last');
      const atStart = currentPage <= 1;
      const atEnd = currentPage >= totalPages;
      if (firstBtn) firstBtn.disabled = atStart;
      if (prevBtn) prevBtn.disabled = atStart;
      if (nextBtn) nextBtn.disabled = atEnd;
      if (lastBtn) lastBtn.disabled = atEnd;
      syncZoomInput();
    };

    const renderLinks = (item, scale) => {
      const layer = item.linksEl;
      if (!layer) return;
      layer.innerHTML = '';
      if (!item.annotations || !item.annotations.length || !item.visible) return;
      let viewport;
      try {
        viewport = item.page.getViewport({ scale });
      } catch (_) {
        return;
      }
      const frag = document.createDocumentFragment();
      item.annotations.forEach((annotation) => {
        let rect;
        try {
          rect = viewport.convertToViewportRectangle(annotation.rect);
        } catch (_) {
          return;
        }
        const left = Math.min(rect[0], rect[2]);
        const top = Math.min(rect[1], rect[3]);
        const width = Math.abs(rect[2] - rect[0]);
        const height = Math.abs(rect[3] - rect[1]);
        if (!(width > 0.5) || !(height > 0.5)) return;
        const external = safeLinkUrl(annotation.url || annotation.unsafeUrl || '');
        const hasDest = annotation.dest != null && annotation.dest !== '';
        if (!external && !hasDest) return;
        let el;
        if (external) {
          el = document.createElement('a');
          el.href = external;
          el.target = '_blank';
          el.rel = 'noopener noreferrer';
          el.referrerPolicy = 'no-referrer';
        } else {
          el = document.createElement('button');
          el.type = 'button';
          el.addEventListener('click', (event) => {
            event.preventDefault();
            event.stopPropagation();
            const from = currentLocation();
            resolveDest(annotation.dest).then((target) => {
              if (!target || disposed) return;
              pushBack(from);
              navigateToDestination(target);
            });
          });
        }
        el.className = 'pdf-link';
        el.style.left = `${left}px`;
        el.style.top = `${top}px`;
        el.style.width = `${width}px`;
        el.style.height = `${height}px`;
        if (annotation.title) el.title = annotation.title;
        frag.appendChild(el);
      });
      layer.appendChild(frag);
    };

    const ensureLinks = (item) => {
      if (item.annotations !== null) {
        renderLinks(item, activeScale);
        return;
      }
      if (item.linksLoading) return;
      item.linksLoading = true;
      item.page.getAnnotations({ intent: 'display' }).then((raw) => {
        item.annotations = Array.isArray(raw)
          ? raw.filter((annotation) => annotation && annotation.subtype === 'Link')
          : [];
      }).catch(() => {
        item.annotations = [];
      }).finally(() => {
        item.linksLoading = false;
        if (!disposed && item.visible) renderLinks(item, activeScale);
      });
    };

    const renderPage = async (item) => {
      if (disposed || !ready || !item.visible) return;
      ensureLinks(item);
      const scale = activeScale;
      if (!(scale > 0)) return;
      if (item.renderedScale > 0 && Math.abs(item.renderedScale - scale) < 0.004) return;

      cancelTasks(item);
      const renderToken = ++item.renderToken;
      const textToken = ++item.textToken;
      const viewport = item.page.getViewport({ scale });
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const pixelViewport = item.page.getViewport({ scale: scale * dpr });

      const canvas = document.createElement('canvas');
      canvas.className = 'pdf-canvas';
      canvas.width = Math.max(1, Math.floor(pixelViewport.width));
      canvas.height = Math.max(1, Math.floor(pixelViewport.height));
      const ctx = canvas.getContext('2d', { alpha: false });
      try {
        const task = item.page.render({ canvasContext: ctx, viewport: pixelViewport });
        item.renderTask = task;
        await task.promise;
        if (disposed || renderToken !== item.renderToken || !item.visible) return;
        item.renderTask = null;
        item.canvas.replaceWith(canvas);
        item.canvas = canvas;
        item.renderedScale = scale;
      } catch (err) {
        if (!err || err.name !== 'RenderingCancelledException') {
          console.warn('PDF page render failed', err);
        }
        return;
      }

      clearText(item);
      try {
        const textContent = await item.page.getTextContent();
        if (disposed || textToken !== item.textToken || !item.visible) return;
        item.text.style.setProperty('--scale-factor', String(viewport.scale));
        const textTask = engine.renderTextLayer({
          textContentSource: textContent,
          container: item.text,
          viewport,
          textDivs: [],
          isOffscreenCanvasSupported: false,
        });
        item.textTask = textTask;
        await textTask.promise;
        if (disposed || textToken !== item.textToken || !item.visible) return;
        item.textTask = null;
        const end = document.createElement('div');
        end.className = 'endOfContent';
        item.text.appendChild(end);
      } catch (err) {
        if (!err || (err.name !== 'AbortException' && err.name !== 'RenderingCancelledException')) {
          console.warn('PDF text layer failed', err);
        }
      }
    };

    const applyLayout = (opts) => {
      const preserve = !opts || opts.preserve !== false;
      if (disposed || !ready || !pages.length || !scroll) return;
      const width = scroll.clientWidth;
      const height = scroll.clientHeight;
      if (width <= 0 || height <= 0) return;
      if (preserve) captureAnchor();
      const availW = Math.max(40, width - PAD_X * 2);
      const availH = Math.max(40, height - PAD_Y * 2);
      let scale;
      if (scaleMode === 'fit-width') {
        scale = availW / Math.max(1, maxBaseWidth);
      } else if (scaleMode === 'fit-page') {
        const ref = pages[Math.max(0, Math.min(currentPage - 1, pages.length - 1))];
        scale = Math.min(
          availW / Math.max(1, ref.base.width),
          availH / Math.max(1, ref.base.height),
        );
      } else {
        scale = customScale;
      }
      scale = clamp(scale, MIN_SCALE, MAX_SCALE);
      activeScale = scale;
      if (scaleMode === 'custom') customScale = scale;
      pages.forEach((item) => {
        item.wrap.style.width = `${(item.base.width * scale).toFixed(2)}px`;
        item.wrap.style.height = `${(item.base.height * scale).toFixed(2)}px`;
      });
      const wantSpread = (availW + 0.5) >= (maxBaseWidth * scale * 2 + SPREAD_GAP);
      if (wantSpread !== spread) {
        spread = wantSpread;
        pagesEl.classList.toggle('spread', spread);
      }
      pages.forEach((item) => {
        if (item.annotations && item.annotations.length) renderLinks(item, scale);
        else if (item.linksEl) item.linksEl.innerHTML = '';
      });
      if (preserve) restoreAnchor();
      syncZoomInput();
      updateControls();
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (disposed) return;
        pages.forEach((item) => {
          if (item.visible) renderPage(item);
        });
      }, 70);
    };

    const updateCurrentPage = () => {
      if (!ready || !pages.length || !scroll) return;
      const rows = [];
      pages.forEach((item) => {
        const top = pageTop(item);
        const bottom = top + item.wrap.getBoundingClientRect().height;
        let row = rows.find((candidate) => Math.abs(candidate.top - top) < 1.5);
        if (!row) {
          row = { top, bottom, items: [] };
          rows.push(row);
        }
        row.bottom = Math.max(row.bottom, bottom);
        row.items.push(item);
      });
      if (!rows.length) return;
      const viewTop = scroll.scrollTop;
      const viewBottom = viewTop + scroll.clientHeight;
      let best = rows[0];
      let bestOverlap = -1;
      rows.forEach((row) => {
        row.overlap = Math.max(0, Math.min(row.bottom, viewBottom) - Math.max(row.top, viewTop));
        if (row.overlap > bestOverlap + 0.5) {
          bestOverlap = row.overlap;
          best = row;
        }
      });
      const currentRow = rows.find((row) => row.items.some((item) => item.num === currentPage));
      if (currentRow && currentRow.overlap >= bestOverlap - 1) best = currentRow;
      if (best.items.some((item) => item.num === currentPage)) return;
      currentPage = best.items[0].num;
      updateControls();
    };

    const navigateToDestination = (target) => {
      if (!ready || !target || !pages.length) return;
      const num = clamp(Math.round(Number(target.page) || 1), 1, totalPages);
      currentPage = num;
      const item = pages[num - 1];
      scroll.scrollTop = Math.max(0, pageTop(item) + (target.yOffset || 0) - 4);
      scroll.scrollLeft = 0;
      updateControls();
      updateCurrentPage();
    };

    const jumpToPage = (raw) => {
      if (!ready) return;
      const num = clamp(Math.round(Number(raw) || 1), 1, totalPages);
      pushBack();
      navigateToDestination({ page: num, yOffset: 0 });
    };

    const stepPage = (delta) => {
      if (!ready || !totalPages) return;
      const num = clamp(currentPage + delta, 1, totalPages);
      if (num === currentPage) return;
      jumpToPage(num);
    };

    const resolveDest = async (dest) => {
      if (!pdf || dest == null) return null;
      let explicit = dest;
      if (typeof dest === 'string') {
        try {
          explicit = await pdf.getDestination(dest);
        } catch (_) {
          explicit = null;
        }
      }
      if (!Array.isArray(explicit) || !explicit.length) return null;
      let pageIndex = null;
      if (typeof explicit[0] === 'number') {
        pageIndex = explicit[0];
      } else {
        try {
          pageIndex = await pdf.getPageIndex(explicit[0]);
        } catch (_) {
          pageIndex = null;
        }
      }
      if (!Number.isInteger(pageIndex) || pageIndex < 0 || pageIndex >= pages.length) return null;
      const item = pages[pageIndex];
      let yOffset = 0;
      const kind = explicit[1] && explicit[1].name;
      let topPdf = null;
      if (kind === 'XYZ' && typeof explicit[3] === 'number') topPdf = explicit[3];
      else if ((kind === 'FitH' || kind === 'FitBH') && typeof explicit[2] === 'number') topPdf = explicit[2];
      else if (kind === 'FitR' && typeof explicit[5] === 'number') topPdf = explicit[5];
      if (topPdf != null) {
        const fromTopPt = Math.max(0, item.base.height - topPdf);
        yOffset = fromTopPt * activeScale;
      }
      return { page: pageIndex + 1, yOffset };
    };

    const setZoomPercent = (pct) => {
      const value = clamp(Number(pct) || 100, 10, 500);
      customScale = (value / 100) * BASE_SCALE;
      scaleMode = 'custom';
      applyLayout({ preserve: true });
    };

    const stepZoom = (direction) => {
      if (!ready) return;
      const currentPercent = percentFromScale(activeScale);
      let target = null;
      if (direction > 0) target = ZOOM_PRESETS.find((pct) => pct > currentPercent + 1);
      else target = [...ZOOM_PRESETS].reverse().find((pct) => pct < currentPercent - 1);
      if (!target) {
        target = direction > 0
          ? Math.min(500, Math.round(currentPercent * 1.15))
          : Math.max(10, Math.round(currentPercent / 1.15));
      }
      setZoomPercent(target);
    };

    const setScaleMode = (mode) => {
      if (!ready) return;
      scaleMode = mode;
      applyLayout({ preserve: true });
    };

    const pointerDown = () => {
      activeViewer = container;
    };
    container.addEventListener('pointerdown', pointerDown, true);
    disposers.push(() => container.removeEventListener('pointerdown', pointerDown, true));

    toolbar.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-action]');
      if (!btn || btn.disabled) return;
      const action = btn.dataset.action;
      if (action === 'first') jumpToPage(1);
      else if (action === 'prev') stepPage(-1);
      else if (action === 'next') stepPage(1);
      else if (action === 'last') jumpToPage(totalPages);
      else if (action === 'zoom-out') stepZoom(-1);
      else if (action === 'zoom-in') stepZoom(1);
      else if (action === 'fit-width') setScaleMode('fit-width');
      else if (action === 'fit-page') setScaleMode('fit-page');
    });

    pageInput.addEventListener('focus', () => pageInput.select());
    pageInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        const value = parseInt(pageInput.value, 10);
        if (Number.isFinite(value)) jumpToPage(value);
        else syncPageInput();
        pageInput.blur();
      } else if (event.key === 'Escape') {
        syncPageInput();
        pageInput.blur();
      }
    });
    pageInput.addEventListener('blur', () => {
      if (ready) syncPageInput();
    });

    zoomInput.addEventListener('focus', () => zoomInput.select());
    zoomInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        const value = parseFloat(String(zoomInput.value).replace(/[^\d.]/g, ''));
        if (Number.isFinite(value) && value > 0) setZoomPercent(value);
        else syncZoomInput();
        zoomInput.blur();
      } else if (event.key === 'Escape') {
        syncZoomInput();
        zoomInput.blur();
      }
    });
    zoomInput.addEventListener('blur', () => {
      if (ready) syncZoomInput();
    });

    const onWheel = (event) => {
      if (!ready || !event.ctrlKey) return;
      event.preventDefault();
      setZoomPercent(percentFromScale(activeScale) * (event.deltaY < 0 ? 1.1 : 1 / 1.1));
    };
    scroll.addEventListener('wheel', onWheel, { passive: false });
    disposers.push(() => scroll.removeEventListener('wheel', onWheel));

    const onKeyDown = (event) => {
      if (event.defaultPrevented) return;
      const active = standalone
        || activeViewer === container
        || container.contains(document.activeElement);
      if (!active) return;
      if (!standalone) {
        if (!container.isConnected || container.getClientRects().length === 0) return;
        if (document.querySelector('.overlay:not([hidden])')) return;
      }
      if (event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
        if (event.key === 'ArrowLeft') {
          event.preventDefault();
          goBack();
          return;
        }
        if (event.key === 'ArrowRight') {
          event.preventDefault();
          goForward();
          return;
        }
      }
      if (!ready) return;
      const target = event.target;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) return;
      if (!event.ctrlKey && !event.altKey && !event.metaKey) {
        if (!event.shiftKey && event.key === 'ArrowLeft') {
          event.preventDefault();
          stepPage(-1);
        } else if (!event.shiftKey && event.key === 'ArrowRight') {
          event.preventDefault();
          stepPage(1);
        } else if (event.key === 'Home') {
          event.preventDefault();
          jumpToPage(1);
        } else if (event.key === 'End') {
          event.preventDefault();
          jumpToPage(totalPages);
        }
      }
    };
    document.addEventListener('keydown', onKeyDown);
    disposers.push(() => document.removeEventListener('keydown', onKeyDown));

    const showError = (message) => {
      if (disposed) return;
      status.textContent = message;
      status.classList.add('pdf-status-error');
    };

    loadEngine().then(async (lib) => {
      if (disposed) return;
      engine = lib;
      loadingTask = engine.getDocument({
        url,
        cMapUrl: BASE + 'cmaps/',
        cMapPacked: true,
        standardFontDataUrl: BASE + 'standard_fonts/',
      });
      pdf = await loadingTask.promise;
      if (disposed) return;

      totalPages = pdf.numPages;
      pagesEl = document.createElement('div');
      pagesEl.className = 'pdf-pages';
      for (let number = 1; number <= totalPages; number += 1) {
        if (disposed) return;
        const page = await pdf.getPage(number);
        const base = page.getViewport({ scale: 1 });
        const wrap = document.createElement('div');
        wrap.className = 'pdf-page';
        wrap.dataset.index = String(pages.length);
        wrap.dataset.page = String(number);
        const canvas = document.createElement('canvas');
        canvas.className = 'pdf-canvas';
        const text = document.createElement('div');
        text.className = 'textLayer';
        const links = document.createElement('div');
        links.className = 'pdf-links';
        wrap.append(canvas, text, links);
        pagesEl.appendChild(wrap);
        pages.push({
          num: number,
          page,
          base,
          wrap,
          canvas,
          text,
          linksEl: links,
          visible: false,
          renderedScale: 0,
          renderTask: null,
          textTask: null,
          renderToken: 0,
          textToken: 0,
          annotations: null,
          linksLoading: false,
        });
        maxBaseWidth = Math.max(maxBaseWidth, base.width);
        maxBaseHeight = Math.max(maxBaseHeight, base.height);
        if (number % 10 === 0) status.textContent = `正在加载 ${number} / ${totalPages}…`;
      }
      if (disposed) return;

      scroll.appendChild(pagesEl);
      status.remove();
      ready = true;
      pageInput.disabled = false;
      zoomInput.disabled = false;
      toolbar.querySelectorAll('button').forEach((btn) => { btn.disabled = false; });
      activeViewer = container;
      if (standalone || !document.activeElement || document.activeElement === document.body || container.contains(document.activeElement)) {
        try { container.focus({ preventScroll: true }); } catch (_) {   }
      }

      const onScroll = () => {
        if (disposed || !ready || scrollRaf) return;
        scrollRaf = requestAnimationFrame(() => {
          scrollRaf = 0;
          if (!disposed) updateCurrentPage();
        });
      };
      scroll.addEventListener('scroll', onScroll, { passive: true });
      disposers.push(() => scroll.removeEventListener('scroll', onScroll));

      intersectionObserver = new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          const item = pages[Number(entry.target.dataset.index)];
          if (!item) return;
          item.visible = entry.isIntersecting;
          if (item.visible) renderPage(item);
          else releasePage(item, false);
        });
      }, { root: scroll, rootMargin: '900px 0px', threshold: 0 });
      pages.forEach((item) => intersectionObserver.observe(item.wrap));

      resizeObserver = new ResizeObserver(() => {
        if (disposed || !ready) return;
        if (layoutRaf) cancelAnimationFrame(layoutRaf);
        layoutRaf = requestAnimationFrame(() => {
          layoutRaf = 0;
          if (!disposed) applyLayout({ preserve: true });
        });
      });
      resizeObserver.observe(scroll);

      applyLayout({ preserve: false });
      updateCurrentPage();
      updateControls();
    }).catch((err) => {
      if (disposed) return;
      showError('PDF 加载失败');
      console.warn('PDF load failed', err);
    });
  }

  window.WKPdfViewer = { mount };
})();
