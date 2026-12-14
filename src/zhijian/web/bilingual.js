/* bilingual.js —— 「双语对照稿」页面：列表、上传、轮询、阅读器。
 *
 * 原生 JS，无构建、无依赖。对接的接口（后端由另一位同事实现）：
 *   GET    /api/bilingual                    -> 数组，或 {items:[...]}
 *   POST   /api/bilingual                    FormData 字段名 file -> {id}
 *   GET    /api/bilingual/{id}               -> {id,title,status,progress,pages,metrics,error,...}
 *   GET    /api/bilingual/{id}/html          -> {html,title,metrics}（也兼容直接返回整份 HTML 文档）
 *   GET    /api/bilingual/{id}/markdown      -> Markdown 文件（<a download> 直接下载）
 *   GET    /api/bilingual/{id}/image/{name}  -> 公式/图片（后端 HTML 里可能是相对路径，注入后统一改写）
 *   DELETE /api/bilingual/{id}               -> 删除对照稿（不删除原 PDF）
 *
 * 后端未就绪时，所有请求都以「服务暂时不可用」兜底，页面不白屏、不抛未捕获异常。
 */
(() => {
  'use strict';

  const POLL_MS = 2000;
  const POLL_MAX_MS = 30 * 60 * 1000; // 最多轮询 30 分钟
  const FAILED = new Set(['failed', 'partial', 'interrupted', 'cancelled', 'canceled', 'error']);
  const STATUS_TEXT = {
    queued: '排队中',
    running: '生成中',
    done: '已完成',
    failed: '失败',
    partial: '已中断',
    interrupted: '已中断',
    cancelled: '已取消',
    canceled: '已取消',
    error: '失败',
  };

  const state = {
    items: [],
    currentId: null,
    token: 0,
    listTimer: null,
    pollTimer: null,
    pollStart: 0,
  };

  const byId = (id) => document.getElementById(id);

  // ==================== 通用小工具 ====================
  function apiUrl(id, suffix = '') {
    return `/api/bilingual/${encodeURIComponent(id)}${suffix}`;
  }

  function createPlaceholder(text) {
    const node = document.createElement('div');
    node.className = 'bili-placeholder';
    node.textContent = text;
    return node;
  }

  function setListStatus(text) {
    const node = byId('bili-list-status');
    if (node) node.textContent = text || '';
  }

  function footer(text) {
    const node = byId('bili-footer-status');
    if (node) node.textContent = text || '';
  }

  function setQueryParam(id) {
    try {
      const url = new URL(window.location.href);
      if (id) url.searchParams.set('id', id);
      else url.searchParams.delete('id');
      window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
    } catch (error) {
      /* file:// 等环境不支持 history 时忽略 */
    }
  }

  function clampPercent(value) {
    return Math.max(0, Math.min(100, Math.round(value * 10) / 10));
  }

  // 后端进度字段可能是字符串（"3/12 页"）或对象（{percent,text}），统一成 {percent,text}
  function progressInfo(progress) {
    if (progress && typeof progress === 'object') {
      const text = progress.text || progress.message || progress.label || progress.phase || '';
      let percent = Number(progress.percent ?? progress.percentage);
      if (!Number.isFinite(percent) && Number.isFinite(Number(progress.ratio))) {
        percent = Number(progress.ratio) * 100;
      }
      if (!Number.isFinite(percent) && Number(progress.total) > 0 && Number.isFinite(Number(progress.done))) {
        percent = (Number(progress.done) / Number(progress.total)) * 100;
      }
      return {
        percent: Number.isFinite(percent) ? clampPercent(percent) : null,
        text: String(text || ''),
      };
    }
    const text = String(progress ?? '').trim();
    if (!text) return { percent: null, text: '' };
    const match = text.match(/(\d{1,3}(?:\.\d+)?)\s*%/);
    if (match) return { percent: clampPercent(parseFloat(match[1])), text };
    const fraction = text.match(/(\d{1,6})\s*\/\s*(\d{1,6})/);
    if (fraction) {
      const done = Number(fraction[1]);
      const total = Number(fraction[2]);
      if (total > 0) return { percent: clampPercent((done / total) * 100), text };
    }
    if (/^\d{1,3}(?:\.\d+)?$/.test(text)) {
      const value = parseFloat(text);
      return { percent: clampPercent(value), text: `生成中 · ${Math.round(value)}%` };
    }
    return { percent: null, text };
  }

  function formatTime(value) {
    if (value === undefined || value === null || value === '') return '';
    if (typeof value === 'number' && Number.isFinite(value)) {
      const date = new Date(value > 1e12 ? value : value * 1000);
      return Number.isNaN(date.getTime()) ? String(value) : formatDate(date);
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return formatDate(date);
  }

  function formatDate(date) {
    const pad = (n) => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} `
      + `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  function normalizeStatus(value) {
    const key = String(value || 'queued').toLowerCase();
    if (['pending', 'waiting', 'new', 'queued'].includes(key)) return 'queued';
    if (['processing', 'translating', 'rendering', 'parsing', 'ocr', 'running'].includes(key)) return 'running';
    if (['success', 'completed', 'complete', 'ready', 'done'].includes(key)) return 'done';
    if (['failure'].includes(key)) return 'failed';
    return key;
  }

  function normalizeItem(raw) {
    const source = raw && typeof raw === 'object' ? raw : {};
    return {
      id: String(source.id ?? source.job_id ?? source.key ?? ''),
      title: String(source.title || source.name || source.paper_title || '未命名论文'),
      status: normalizeStatus(source.status || source.state || 'queued'),
      pages: source.pages ?? source.total ?? source.page_count ?? source.pageCount ?? null,
      metrics: source.metrics && typeof source.metrics === 'object' ? source.metrics : {},
      createdAt: source.created ?? source.created_at ?? source.createdAt ?? source.time ?? '',
      progress: source.progress ?? source.progress_text ?? source.progressText ?? '',
      phase: source.phase || source.stage || '',
      error: typeof source.error === 'string' ? source.error : '',
      babelUrl: source.babel_url || source.babelUrl || source.babel_pdf || source.translated_pdf || '',
    };
  }

  function isTerminal(status) {
    return status === 'done' || FAILED.has(status);
  }

  // ==================== 网络请求 ====================
  async function requestJson(url, options) {
    let response;
    try {
      response = await fetch(url, options);
    } catch (error) {
      const networkError = new Error('服务暂时不可用，请确认本地服务已启动。');
      networkError.retryable = true;
      throw networkError;
    }
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null; // 204 / 非 JSON 响应
    }
    if (!response.ok) {
      const detail = data && typeof data.detail === 'string'
        ? data.detail
        : (data && typeof data.message === 'string' ? data.message : '');
      const httpError = new Error(detail || `服务暂时不可用（HTTP ${response.status}）`);
      httpError.status = response.status;
      httpError.retryable = response.status >= 500;
      throw httpError;
    }
    return data;
  }

  // ==================== 列表 ====================
  function scheduleListRefresh(hasRunning) {
    clearTimeout(state.listTimer);
    state.listTimer = null;
    if (state.currentId) return; // 阅读器打开时由单任务轮询负责，列表等返回时再刷新
    if (hasRunning) {
      state.listTimer = setTimeout(() => loadList({ silent: true }), POLL_MS);
    }
  }

  async function loadList(options = {}) {
    clearTimeout(state.listTimer);
    state.listTimer = null;
    if (!options.silent) setListStatus('正在读取对照稿…');
    try {
      const data = await requestJson('/api/bilingual');
      const rawItems = Array.isArray(data)
        ? data
        : (data && (data.items || data.jobs || data.data)) || [];
      state.items = rawItems.map(normalizeItem).filter((item) => item.id);
      renderList();
      const running = state.items.filter((item) => item.status === 'running' || item.status === 'queued').length;
      if (!state.items.length) footer('还没有对照稿，上传一篇 PDF 试试。');
      else footer(`对照稿已同步 · 共 ${state.items.length} 份${running ? `，${running} 份生成中` : ''}`);
      setListStatus(state.items.length
        ? `共 ${state.items.length} 份对照稿${running ? ` · ${running} 份生成中` : ''}`
        : '');
      scheduleListRefresh(running > 0);
    } catch (error) {
      state.items = [];
      renderList(error.message);
      setListStatus(error.message);
      footer(error.message);
      scheduleListRefresh(false);
      if (error.retryable && !state.currentId) {
        state.listTimer = setTimeout(() => loadList({ silent: true }), 8000);
      }
    }
  }

  function renderList(errorMessage) {
    const list = byId('bili-list');
    if (!list) return;
    list.replaceChildren();
    if (!state.items.length) {
      const empty = document.createElement('div');
      empty.className = 'bili-empty';
      empty.textContent = errorMessage || '还没有对照稿，上传一篇 PDF 试试。';
      list.append(empty);
      return;
    }
    for (const item of state.items) list.append(renderCard(item));
  }

  function renderCard(item) {
    const card = document.createElement('article');
    card.className = 'bili-card';
    card.dataset.id = item.id;
    card.setAttribute('role', 'listitem');

    const head = document.createElement('div');
    head.className = 'bili-card-head';
    const title = document.createElement('h3');
    title.className = 'bili-card-title';
    title.textContent = item.title;
    title.title = item.title;
    head.append(title, renderBadge(item.status));

    const metaParts = [];
    if (item.pages !== null && item.pages !== undefined && item.pages !== '') metaParts.push(`${item.pages} 页`);
    const created = formatTime(item.createdAt);
    if (created) metaParts.push(created);
    const meta = document.createElement('p');
    meta.className = 'bili-card-meta';
    meta.textContent = metaParts.join(' · ') || '异步生成，完成后自动刷新';
    card.append(head, meta);

    const metrics = document.createElement('div');
    metrics.className = 'bili-metrics';
    if (renderMetrics(item.metrics, metrics)) card.append(metrics);

    if (item.status === 'running' || item.status === 'queued') card.append(renderCardProgress(item));
    if (FAILED.has(item.status) && item.error) {
      const error = document.createElement('p');
      error.className = 'bili-card-error';
      error.textContent = item.error;
      card.append(error);
    }

    const actions = document.createElement('div');
    actions.className = 'bili-card-actions';

    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'bili-open';
    open.textContent = '打开对照';
    open.addEventListener('click', () => openTask(item.id));
    actions.append(open);

    if (item.status === 'done') {
      const markdown = document.createElement('a');
      markdown.className = 'bili-action';
      markdown.href = apiUrl(item.id, '/markdown');
      markdown.setAttribute('download', '');
      markdown.textContent = '下载 Markdown ↓';
      markdown.title = `下载「${item.title}」的对照 Markdown`;
      actions.append(markdown);
    }

    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'bili-delete';
    remove.textContent = '删除';
    remove.addEventListener('click', () => deleteTask(item.id, remove));
    actions.append(remove);

    card.append(actions);
    return card;
  }

  function renderBadge(status) {
    const badge = document.createElement('span');
    let modifier = '';
    if (status === 'running') modifier = 'running';
    else if (status === 'done') modifier = 'done';
    else if (FAILED.has(status)) modifier = 'failed';
    badge.className = `bili-badge${modifier ? ` ${modifier}` : ''}`;
    badge.textContent = STATUS_TEXT[status] || '等待中';
    return badge;
  }

  function renderCardProgress(item) {
    const wrap = document.createElement('div');
    wrap.className = 'bili-progress';
    const info = progressInfo(item.progress);
    const text = document.createElement('p');
    text.className = 'bili-progress-text';
    text.textContent = info.text || (item.status === 'queued'
      ? '已排队，稍后自动开始…'
      : (item.phase ? `正在${item.phase}…` : '正在解析版面、逐段翻译并截取公式，请稍候…'));
    const bar = document.createElement('progress');
    bar.max = 100;
    if (info.percent !== null) bar.value = info.percent;
    else {
      bar.removeAttribute('value');
      bar.dataset.indeterminate = 'true';
    }
    wrap.append(text, bar);
    return wrap;
  }

  // ==================== 指标小标签 ====================
  function pickMetric(metrics, keys) {
    for (const key of keys) {
      const value = metrics[key];
      if (value !== undefined && value !== null && value !== '') return value;
    }
    return null;
  }

  function renderMetrics(metrics, target) {
    target.replaceChildren();
    if (!metrics || typeof metrics !== 'object') {
      target.hidden = true;
      return false;
    }
    const rows = [
      [['pairs'], '对'],
      [['headings', 'heading_lines', 'headingLines'], '标题'],
      [['images', 'image_count'], '图'],
      [['fragments', 'fragment_lines'], '碎片'],
    ];
    let count = 0;
    for (const [keys, unit] of rows) {
      const value = pickMetric(metrics, keys);
      if (value === null || typeof value === 'object') continue;
      const chip = document.createElement('span');
      const strong = document.createElement('strong');
      strong.textContent = String(value);
      chip.append(strong, document.createTextNode(` ${unit}`));
      target.append(chip);
      count += 1;
    }
    target.hidden = count === 0;
    return count > 0;
  }

  // ==================== 阅读器 ====================
  function stopPolling() {
    state.token += 1;
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  function showList(options = {}) {
    stopPolling();
    state.currentId = null;
    setQueryParam(null);
    byId('bili-reader').hidden = true;
    byId('bili-list-view').hidden = false;
    byId('bili-reader-progress').hidden = true;
    const content = byId('bili-content');
    content.classList.add('bili-empty-state');
    content.replaceChildren(createPlaceholder('正在准备对照稿…'));
    document.title = '纸间 · 双语对照稿';
    if (options.reload !== false) loadList();
  }

  function findItem(id) {
    return state.items.find((item) => item.id === id) || null;
  }

  function openTask(rawId) {
    const id = String(rawId ?? '');
    if (!id) return;
    stopPolling();
    state.currentId = id;
    state.pollStart = Date.now();
    setQueryParam(id);

    const item = findItem(id);
    byId('bili-list-view').hidden = true;
    byId('bili-reader').hidden = false;

    const title = item ? item.title : '双语对照稿';
    byId('bili-reader-title').textContent = title;
    document.title = `${title} · 纸间`;
    renderMetrics(item ? item.metrics : null, byId('bili-reader-metrics'));

    const markdown = byId('bili-download-md');
    markdown.href = apiUrl(id, '/markdown');
    markdown.hidden = !(item && item.status === 'done');

    const babel = byId('bili-open-babel');
    if (item && item.babelUrl) {
      babel.href = item.babelUrl;
      babel.hidden = false;
    } else {
      babel.hidden = true;
      babel.removeAttribute('href');
    }

    const content = byId('bili-content');
    content.classList.add('bili-empty-state');
    content.replaceChildren(createPlaceholder('正在读取对照稿…'));
    byId('bili-reader-progress').hidden = true;
    window.scrollTo(0, 0);
    pollTask(id);
  }

  async function pollTask(id) {
    stopPolling();
    const token = state.token;
    let failures = 0;

    const tick = async () => {
      if (token !== state.token || state.currentId !== id) return;
      try {
        const data = await requestJson(apiUrl(id));
        if (token !== state.token) return;
        failures = 0;
        const item = normalizeItem((data && (data.item || data.job || data.data)) || data);
        if (item.title && item.title !== '未命名论文') {
          byId('bili-reader-title').textContent = item.title;
          document.title = `${item.title} · 纸间`;
        }
        if (Object.keys(item.metrics).length) renderMetrics(item.metrics, byId('bili-reader-metrics'));

        if (item.status === 'done') {
          byId('bili-reader-progress').hidden = true;
          const loaded = await loadReaderHtml(id, token);
          if (loaded && token === state.token) {
            loadList({ silent: true });
            footer(`对照稿已就绪 · ${item.title}`);
          }
          return;
        }

        if (FAILED.has(item.status)) {
          showReaderError(item.error || '对照稿生成失败，请重新上传这篇 PDF。');
          return;
        }

        if (Date.now() - state.pollStart > POLL_MAX_MS) {
          showReaderError('等待超时：对照稿仍在后台生成，稍后可刷新页面重试。');
          return;
        }

        updateReaderProgress(item);
        state.pollTimer = setTimeout(tick, POLL_MS);
      } catch (error) {
        if (token !== state.token) return;
        if (error.status === 404) {
          showReaderError('找不到这份对照稿，它可能已经被删除。');
          return;
        }
        if (Date.now() - state.pollStart > POLL_MAX_MS) {
          showReaderError('等待超时：对照稿仍在后台生成，稍后可刷新页面重试。');
          return;
        }
        failures += 1;
        if (failures >= 5) {
          showReaderError(error.message);
          return;
        }
        updateReaderProgress({ status: 'running', progress: '连接中断，正在重试…' });
        state.pollTimer = setTimeout(tick, POLL_MS);
      }
    };

    tick();
  }

  function updateReaderProgress(item) {
    const box = byId('bili-reader-progress');
    const text = byId('bili-reader-progress-text');
    const bar = byId('bili-reader-progress-bar');
    box.hidden = false;
    const info = progressInfo(item.progress);
    let label = info.text;
    if (!label) {
      if (item.status === 'queued') label = '已排队，正在等待后台开始…';
      else if (item.phase) label = `正在${item.phase}…`;
      else label = '正在解析版面、逐段翻译并截取公式，请稍候…';
    }
    text.textContent = label;
    if (info.percent !== null) {
      bar.value = info.percent;
      delete bar.dataset.indeterminate;
    } else {
      bar.removeAttribute('value');
      bar.dataset.indeterminate = 'true';
    }
  }

  async function loadReaderHtml(id, token) {
    let response;
    try {
      response = await fetch(apiUrl(id, '/html'));
    } catch (error) {
      if (token === state.token) showReaderError('服务暂时不可用，请确认本地服务已启动。');
      return false;
    }
    if (!response.ok) {
      if (token === state.token) {
        const message = response.status === 404
          ? '对照稿正文还没有生成（HTTP 404）。任务完成后再点「重新读取」试试。'
          : `正文读取失败（HTTP ${response.status}）。`;
        showReaderError(message);
      }
      return false;
    }

    let rawHtml = '';
    let title = '';
    let metrics = null;
    const contentType = (response.headers.get('content-type') || '').toLowerCase();
    try {
      if (contentType.includes('json')) {
        const data = await response.json();
        if (!data || typeof data.html !== 'string') throw new Error('正文接口返回格式不正确。');
        rawHtml = data.html;
        title = typeof data.title === 'string' ? data.title : '';
        metrics = data.metrics && typeof data.metrics === 'object' ? data.metrics : null;
      } else {
        rawHtml = await response.text(); // 兼容直接返回整份 HTML 文档的接口
      }
    } catch (error) {
      if (token === state.token) showReaderError(error.message);
      return false;
    }
    if (token !== state.token) return false;

    if (title) {
      byId('bili-reader-title').textContent = title;
      document.title = `${title} · 纸间`;
    }
    if (metrics && Object.keys(metrics).length) renderMetrics(metrics, byId('bili-reader-metrics'));
    const mounted = mountReaderHtml(id, rawHtml);
    byId('bili-reader-progress').hidden = true;
    byId('bili-download-md').hidden = false;
    return mounted;
  }

  // /html 可能是 JSON 里的 HTML 片段，也可能直接是 render_html 产出的整份文档：
  // 统一取 <main class="doc"> 内部（或 body 内部），并丢掉后端自带 <style>（避免覆盖本页样式）。
  function extractFragment(rawHtml) {
    const text = String(rawHtml || '').trim();
    if (!text) return '';
    if (!/<(?:!doctype|html|body|main|section|div|p|h[1-6])[\s>]/i.test(text)) return text;
    const doc = new DOMParser().parseFromString(text, 'text/html');
    doc.querySelectorAll('style,link[rel="stylesheet"],script').forEach((node) => node.remove());
    const main = doc.querySelector('main.doc') || doc.body;
    return main ? main.innerHTML : text;
  }

  function mountReaderHtml(id, rawHtml) {
    const content = byId('bili-content');
    const fragment = extractFragment(rawHtml);
    if (!fragment.trim()) {
      content.classList.add('bili-empty-state');
      content.replaceChildren(createPlaceholder('对照稿正文为空。'));
      return false;
    }
    content.classList.remove('bili-empty-state');
    content.innerHTML = fragment; // 内容来自本地服务，可信，直接注入
    rewriteImageSources(id, content);
    return true;
  }

  // 后端 HTML 里的公式图可能写成 formulas/EQ1.png 这种相对路径，统一改写到图片接口。
  function rewriteImageSources(id, root) {
    root.querySelectorAll('img').forEach((img) => {
      const src = img.getAttribute('src') || '';
      if (!src) return;
      if (/^(?:[a-z][a-z0-9+.-]*:|\/|data:)/i.test(src)) return; // 绝对地址保持原样
      const file = src.split('/').pop().split('?')[0].split('#')[0];
      if (!file) return;
      img.src = apiUrl(id, `/image/${encodeURIComponent(file)}`);
      img.loading = 'lazy';
      img.decoding = 'async';
    });
  }

  function showReaderError(message) {
    stopPolling();
    byId('bili-reader-progress').hidden = true;
    const content = byId('bili-content');
    content.replaceChildren();
    content.classList.add('bili-empty-state');
    const box = document.createElement('div');
    box.className = 'bili-reader-error';
    const text = document.createElement('p');
    text.textContent = message || '服务暂时不可用';
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.textContent = '重新读取';
    retry.addEventListener('click', () => {
      if (state.currentId) pollTask(state.currentId);
    });
    const back = document.createElement('button');
    back.type = 'button';
    back.textContent = '← 返回列表';
    back.addEventListener('click', () => showList());
    box.append(text, retry, back);
    content.append(box);
    footer(message);
  }

  // ==================== 上传 / 删除 ====================
  async function handleUpload(file) {
    if (!file) return;
    if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
      footer('只支持 PDF 文件，请重新选择。');
      return;
    }
    const input = byId('bili-upload');
    input.disabled = true;
    footer(`正在上传「${file.name}」…`);
    setListStatus('正在上传 PDF…');
    try {
      const form = new FormData();
      form.append('file', file);
      const data = await requestJson('/api/bilingual', { method: 'POST', body: form });
      const payload = (data && (data.item || data.job || data.data)) || data || {};
      const id = payload.id ?? payload.job_id ?? (data && data.id);
      if (!id) throw new Error('上传成功，但没有返回任务编号。');
      footer('已提交，正在生成段落级对照稿…');
      await loadList({ silent: true });
      openTask(id);
    } catch (error) {
      footer(`上传失败：${error.message}`);
      setListStatus(`上传失败：${error.message}`);
    } finally {
      input.disabled = false;
      input.value = '';
    }
  }

  async function deleteTask(rawId, button) {
    const id = String(rawId ?? '');
    const item = findItem(id);
    const name = item ? item.title : '这份对照稿';
    if (!window.confirm(`删除「${name}」？\n只删除对照稿，不会删除原 PDF。`)) return;
    if (button) button.disabled = true;
    try {
      let response;
      try {
        response = await fetch(apiUrl(id), { method: 'DELETE' });
      } catch (error) {
        throw new Error('服务暂时不可用，请确认本地服务已启动。');
      }
      if (!response.ok && response.status !== 404) {
        let detail = '';
        try {
          const data = await response.json();
          if (data && typeof data.detail === 'string') detail = data.detail;
        } catch (error) {
          detail = '';
        }
        throw new Error(detail || `删除失败（HTTP ${response.status}）。`);
      }
      state.items = state.items.filter((entry) => entry.id !== id);
      if (state.currentId === id) showList({ reload: false });
      renderList();
      loadList({ silent: true });
      footer('对照稿已删除，原 PDF 仍保留。');
    } catch (error) {
      footer(error.message);
      if (button) button.disabled = false;
    }
  }

  // ==================== 初始化 ====================
  function bind() {
    byId('bili-upload').addEventListener('change', (event) => {
      const file = event.target.files && event.target.files[0];
      handleUpload(file);
    });
    byId('bili-back').addEventListener('click', () => showList());
  }

  async function init() {
    bind();
    const queryId = new URLSearchParams(window.location.search).get('id');
    await loadList();
    if (queryId) openTask(queryId);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
