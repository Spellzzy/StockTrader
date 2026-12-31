/* UX 增强层：toast / 超时取消 / 慢任务缓存 / 骨架屏 / 表格工具条 /
   空状态引导 / 通用代码选择器 / 自动刷新 / 命令面板 / 记住上次 tab /
   左侧分组导航的展开态与组折叠

   必须在 app.js 之后、p1.js 与 p2.js 之前加载：p1/p2 从 window.ST
   解构公共能力，这里覆盖后它们拿到的就是增强版。
   包在 IIFE 里，避免与其它经典 script 的顶层 const 重名。 */

(() => {
  const ST = window.ST;
  const $ = ST.$, esc = ST.esc;
  const LS = window.localStorage;
  const PAGE_SIZE = 20;
  const CACHE_TTL = 10 * 60 * 1000;
  /* 只缓存真正耗时且结果可复用的端点。必须是精确白名单：
     早期写成 /^\/api\/(backtest\/|lab\/|predict)/ 会把
     /api/predict/train/status（训练轮询）和 /api/predict/model-status
     也当成慢任务，导致轮询每 1.5s 都命中缓存、提示刷屏且状态永不更新。 */
  const CACHE_PATHS = /^\/api\/(?:backtest\/(?:run|compare)|lab\/(?:signals|optimize)|predict)(?:\?|$)/;
  const SLOW_TIMEOUT_PATHS = /^\/api\/(?:pick-strategy\/(?:backtest|compare|risk-check|alert)|write\/pick-strategy\/race-settle)(?:\?|$)/;
  const PICKER_IDS = [
    'wl-code', 'codes', 'kline-code', 'bt-code', 'lab-code',
    'pos-code', 'w-code', 'a-code', 'p-code',
  ];
  /* 已有专用分组下拉、只需要补「详情」按钮的输入框 */
  const DETAIL_ONLY_IDS = ['predict-code'];
  const TABS = [
    ['overview', '总览'], ['market', '行情'], ['analysis', '统计'],
    ['backtest', '回测'], ['lab', '策略实验室'], ['scan', '市场摘选'],
    ['strategy', '5/5 策略'], ['predict', 'AI 预测'],
    ['trades', '交易持仓'], ['write', '录入交易'], ['alerts', '预警'],
    ['paper', '模拟盘'], ['settings', '设置'], ['reports', '报告'],
  ];
  const EMPTY_ACTIONS = {
    'holdings': [['去录入交易', 'write']],
    'trades-holdings': [['录入一笔交易', 'write'], ['新增持仓', 'trades']],
    'trades-list': [['录入交易', 'write']],
    'watchlist-quotes': [['添加自选', 'market']],
    'alert-list': [['新增预警', 'alerts']],
    'paper-positions': [['虚拟下单', 'paper']],
    'paper-orders': [['虚拟下单', 'paper']],
    'quotes': [['查询行情', 'market']],
  };

  /* ==================== 1. toast ==================== */
  function toast(msg, type = 'info', ms = 3200) {
    const box = $('toast-box');
    if (!box) return;
    /* 复用固定节点池，只隐藏不 remove：
       预览 WebView 的注入脚本会对「刚被移出 DOM 的元素」再做测量，
       短生命周期的 toast 最容易触发 getBoundingClientRect 空指针。 */
    let item = box.querySelector('.toast.free');
    if (!item) {
      item = document.createElement('div');
      box.appendChild(item);
      // 点一下立即关闭；节点仍留在池里复用
      item.addEventListener('click', () => {
        clearTimeout(item._hideTimer);
        item.className = 'toast free hidden';
        item.textContent = '';
      });
    }
    item.className = 'toast ' + type;
    item.textContent = msg;
    item.style.display = '';
    clearTimeout(item._hideTimer);
    item._hideTimer = setTimeout(() => {
      item.className = 'toast free hidden';
      item.textContent = '';
    }, ms);
  }
  ST.toast = toast;

  /* ==================== 2. 请求：超时 / 取消 / 缓存 ==================== */
  const cache = new Map();
  let activeReq = null;

  function setBusy(on, text) {
    const bar = $('busy-bar');
    if (!bar) return;
    bar.classList.toggle('hidden', !on);
    if (on) $('busy-text').textContent = text || '加载中…';
  }

  const inflight = new Map();
  const cacheHinted = new Set();   // 同一 key 的缓存提示只弹一次，避免轮询刷屏

  async function performRequest(path, options, method, body, key) {
    const cacheable = CACHE_PATHS.test(path);

    if (cacheable && cache.has(key)) {
      const hit = cache.get(key);
      if (Date.now() - hit.ts < CACHE_TTL) {
        if (!cacheHinted.has(key)) {
          cacheHinted.add(key);
          toast('使用缓存结果（相同参数 10 分钟内不重跑）', 'info', 2400);
        }
        return hit.data;
      }
      cache.delete(key);
      cacheHinted.delete(key);
    }

    const ctrl = new AbortController();
    let timedOut = false;
    const isSlow = cacheable || SLOW_TIMEOUT_PATHS.test(path);
    const timer = setTimeout(() => { timedOut = true; ctrl.abort(); },
      isSlow ? 120000 : 30000);
    activeReq = { ctrl, timer };
    if (isSlow) setBusy(true, '计算中…可点「取消」中止');

    try {
      const meta = document.querySelector && document.querySelector('meta[name="stock-ai-token"]');
      const res = await fetch(path, Object.assign({}, options, {
        method, signal: ctrl.signal,
        headers: Object.assign({
          'Content-Type': 'application/json',
          'X-StockAI-Token': (meta && meta.content) || '',
        }, options.headers || {}),
      }));
      let payload;
      try { payload = await res.json(); }
      catch (e) { throw new Error('服务返回格式异常'); }
      if (!res.ok || !payload.ok) throw new Error(payload.error || ('HTTP ' + res.status));
      /* 业务错误（如 /api/predict 返回「未找到模型」）不能缓存：
         否则模型训练完成后重新预测仍会拿到这条失败结果。 */
      const data = payload.data;
      const hasBusinessError = data && typeof data === 'object' && !!data.error;
      if (cacheable && !hasBusinessError) {
        cache.set(key, { data, ts: Date.now() });
      }
      return data;
    } catch (e) {
      if (e.name === 'AbortError') {
        throw new Error(timedOut ? '请求超时，请缩小参数后重试' : '已取消本次请求');
      }
      throw e;
    } finally {
      clearTimeout(timer);
      activeReq = null;
      setBusy(false);
    }
  }

  /* 并发的相同 GET 合并为一个请求（自动刷新 + 切 tab 常同时触发），
     POST 写操作不做合并，仍由 confirm + 幂等键保护。 */
  async function request(path, options) {
    options = options || {};
    const method = options.method || 'GET';
    const body = options.body || '';
    const key = method + '|' + path + '|' + body;
    if (method === 'GET' && inflight.has(key)) return inflight.get(key);

    const task = performRequest(path, options, method, body, key);
    if (method === 'GET') {
      inflight.set(key, task);
      task.then(() => inflight.delete(key), () => inflight.delete(key));
    }
    return task;
  }

  ST.api = (path) => request(path, {});
  ST.post = (path, body) => request(path, {
    method: 'POST', body: JSON.stringify(body || {}),
  });
  ST.cancelActive = () => { if (activeReq) activeReq.ctrl.abort(); };
  ST.clearCache = () => { cache.clear(); cacheHinted.clear(); };
  /* 按路径片段精确失效：训练完成后用它清掉该股票的预测缓存 */
  ST.invalidate = (fragment) => {
    for (const k of Array.from(cache.keys())) {
      if (k.indexOf(fragment) !== -1) {
        cache.delete(k);
        cacheHinted.delete(k);
      }
    }
  };
  /* 只读策略探针，供冒烟测试锁住白名单，防止再次误伤轮询接口 */
  ST.cachePolicy = Object.freeze({ isCacheable: (path) => CACHE_PATHS.test(path) });
  /* 手动刷新：清掉服务端行情缓存与前端慢任务缓存，确保真的拉到新数据。
     自动刷新走 window.refresh()，让 20 秒 TTL 自然过期，避免反复起子进程。 */
  ST.forceRefresh = async () => {
    try { await ST.post('/api/cache/clear-quotes', {}); }
    catch (e) { /* 清缓存失败不阻塞刷新 */ }
    ST.clearCache();
    await window.refresh();
  };
  $('busy-cancel').addEventListener('click', () => {
    ST.cancelActive();
    toast('已取消本次请求', 'info', 1800);
  });

  /* ==================== 3. 错误条 + 重试 / 首次加载包装 ==================== */
  const baseShowError = window.showError;
  function showErrorEx(err) {
    baseShowError(err);
    const el = $('alert');
    if (!el || el.querySelector('.retry-btn')) return;
    const btn = document.createElement('button');
    btn.className = 'btn ghost retry-btn';
    btn.textContent = '重试';
    btn.addEventListener('click', () => { ST.clearError(); window.refresh(); });
    el.appendChild(btn);
  }
  window.showError = showErrorEx;
  ST.showError = showErrorEx;

  function goTab(name) {
    const btn = document.querySelector('.tab[data-tab="' + name + '"]');
    if (btn) btn.click();
  }
  ST.goTab = goTab;

  function showSkeleton() {
    const panel = $('panel-' + activeTab);
    if (!panel) return;
    panel.querySelectorAll('table').forEach(t => {
      const tbody = t.querySelector('tbody');
      if (!tbody || tbody.querySelector('tr:not(.skeleton-row.hidden)')) return;
      const cols = t.querySelectorAll('thead th').length || 4;
      let html = '';
      for (let i = 0; i < 3; i++) {
        html += `<tr class="skeleton-row"><td colspan="${cols}"><span class="skeleton-bar"></span></td></tr>`;
      }
      tbody.innerHTML = html;
    });
  }
  function hideSkeleton() {
    // 只隐藏不移除，避免宿主脚本持有的节点引用失效
    document.querySelectorAll('.skeleton-row').forEach(tr => tr.classList.add('hidden'));
  }
  function stampUpdate() {
    const el = $('last-update');
    if (el) el.textContent = '更新于 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }

  const baseRefresh = window.refresh;
  window.refresh = async function () {
    showSkeleton();
    try { await baseRefresh(); }
    finally {
      hideSkeleton();
      stampUpdate();
      /* 覆盖总览 / 行情等直接用 innerHTML 渲染、没走 tableRows 的表格 */
      linkifyCodes();
    }
  };

  /* ==================== 4. 表格：排序 / 筛选 / 分页 / CSV / 空状态 ==================== */
  function emptyRowEx(table, colspan, text) {
    const tbody = table.querySelector('tbody');
    const actions = EMPTY_ACTIONS[table.id] || [];
    const btns = actions.map(([label, tab]) =>
      `<button type="button" class="btn ghost empty-action" data-tab="${tab}">${esc(label)}</button>`
    ).join('');
    tbody.innerHTML = `<tr><td class="empty" colspan="${colspan}">${esc(text || '暂无数据')}`
      + (btns ? `<div class="empty-actions">${btns}</div>` : '') + '</td></tr>';
    bindEmptyActions(tbody);
  }
  function bindEmptyActions(tbody) {
    tbody.querySelectorAll('.empty-action').forEach(b =>
      b.addEventListener('click', () => goTab(b.dataset.tab)));
  }
  window.emptyRow = emptyRowEx;
  ST.emptyRow = emptyRowEx;

  /* 把任意表格里合法的股票代码变成详情入口。
     不依赖某个页面用哪种渲染方式（tableRows / 直接 innerHTML 都覆盖），
     也不限第一列；数值列、已含交互元素的单元格跳过，避免误伤。 */
  function linkifyCodes(scope) {
    const root = scope || document.querySelector('main');
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('td').forEach(td => {
      if (td.closest && td.closest('tr.digest-evidence-row')) return;
      if (td.classList.contains('stock-link') || td.classList.contains('empty')
          || td.classList.contains('num')) return;
      if (td.querySelector('a, button, input')) return;
      const text = (td.textContent || '').trim();
      const prefixed = /^(sh|sz|hk|bj|us)\d{6}$/i.test(text);
      const firstColBare = td.cellIndex === 0 && /^\d{6}$/.test(text);
      if (!prefixed && !firstColBare) return;
      td.classList.add('stock-link');
      td.dataset.code = text;
      td.title = '点击查看个股详情';
    });
  }

  function cellText(tr, idx) {
    const td = tr.children[idx];
    return td ? td.textContent.trim() : '';
  }

  function exportCsv(table) {
    const heads = Array.from(table.querySelectorAll('thead th'))
      .map(th => th.textContent.trim());
    const rows = (table._allRows || []).filter(tr => !tr.querySelector('td.empty'));
    const lines = [heads.map(h => '"' + h.replace(/"/g, '""') + '"').join(',')]
      .concat(rows.map(tr => Array.from(tr.children)
        .map(td => '"' + td.textContent.trim().replace(/"/g, '""') + '"').join(',')));
    const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (table.id || 'table') + '_' + new Date().toISOString().slice(0, 10) + '.csv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    toast('已导出 ' + rows.length + ' 行 CSV', 'ok');
  }

  function applyTable(table) {
    const tbody = table.querySelector('tbody');
    if (!tbody || typeof tbody.replaceChildren !== 'function') return;
    const all = table._allRows || [];
    if (!all.length) return;
    const bar = table.parentNode.querySelector('.table-tools');

    if (all.length === 1 && all[0].querySelector('td.empty')) {
      tbody.replaceChildren(all[0].cloneNode(true));
      bindEmptyActions(tbody);
      if (bar) bar.classList.add('hidden');
      return;
    }
    if (bar) bar.classList.remove('hidden');

    let rows = all.slice();
    const kw = (table.dataset.filter || '').toLowerCase();
    if (kw) rows = rows.filter(tr => tr.textContent.toLowerCase().includes(kw));

    if (table.dataset.sortCol !== undefined && table.dataset.sortDir) {
      const col = Number(table.dataset.sortCol);
      const dir = table.dataset.sortDir === 'asc' ? 1 : -1;
      rows.sort((a, b) => {
        const av = cellText(a, col), bv = cellText(b, col);
        const an = Number(av.replace(/[,%+\s]/g, '')), bn = Number(bv.replace(/[,%+\s]/g, ''));
        if (av && bv && !Number.isNaN(an) && !Number.isNaN(bn)) return (an - bn) * dir;
        return av.localeCompare(bv, 'zh-CN') * dir;
      });
    }

    const size = Number(table.dataset.pageSize || PAGE_SIZE);
    const pages = Math.max(1, Math.ceil(rows.length / size));
    const page = Math.min(Math.max(0, Number(table.dataset.page || 0)), pages - 1);
    table.dataset.page = String(page);
    tbody.replaceChildren(...rows.slice(page * size, (page + 1) * size)
      .map(tr => tr.cloneNode(true)));
    linkifyCodes(table);

    if (bar) {
      bar.querySelector('.table-count').textContent = '共 ' + rows.length + ' 行';
      bar.querySelector('.table-page').textContent = (page + 1) + '/' + pages;
      bar.querySelector('.table-prev').disabled = page === 0;
      bar.querySelector('.table-next').disabled = page >= pages - 1;
    }
  }

  function enhanceTable(table) {
    if (!table) return;
    table._allRows = Array.from(table.querySelector('tbody').children)
      .filter(tr => !tr.classList.contains('skeleton-row'))
      .map(tr => tr.cloneNode(true));
    if (table.dataset.enhanced) { applyTable(table); return; }
    table.dataset.enhanced = '1';

    const bar = document.createElement('div');
    bar.className = 'table-tools';
    bar.innerHTML = `<input type="text" class="table-filter" placeholder="筛选…">
      <button type="button" class="btn ghost table-export">导出 CSV</button>
      <span class="table-count dim"></span>
      <span class="table-pager">
        <button type="button" class="btn ghost table-prev">‹</button>
        <span class="table-page">1/1</span>
        <button type="button" class="btn ghost table-next">›</button>
      </span>`;
    table.parentNode.insertBefore(bar, table);
    const filter = bar.querySelector('.table-filter');
    filter.addEventListener('input', () => {
      table.dataset.filter = filter.value.trim().toLowerCase();
      table.dataset.page = '0';
      applyTable(table);
    });
    bar.querySelector('.table-export').addEventListener('click', () => exportCsv(table));
    bar.querySelector('.table-prev').addEventListener('click', () => {
      table.dataset.page = String(Math.max(0, Number(table.dataset.page || 0) - 1));
      applyTable(table);
    });
    bar.querySelector('.table-next').addEventListener('click', () => {
      table.dataset.page = String(Number(table.dataset.page || 0) + 1);
      applyTable(table);
    });
    table.querySelectorAll('thead th').forEach((th, idx) => {
      th.classList.add('sortable');
      th.title = '点击排序';
      th.addEventListener('click', () => {
        const dir = table.dataset.sortDir === 'asc'
          && table.dataset.sortCol === String(idx) ? 'desc' : 'asc';
        table.dataset.sortCol = String(idx);
        table.dataset.sortDir = dir;
        table.dataset.page = '0';
        applyTable(table);
      });
    });
    applyTable(table);
  }

  const baseTableRows = ST.tableRows;
  ST.tableRows = function (table, rows, cols, emptyText) {
    baseTableRows(table, rows, cols, emptyText);
    enhanceTable(table);
  };

  /* 捕获阶段拦截代码单元格点击，避免同时触发「点击行填入代码」等冒泡监听 */
  document.addEventListener('click', e => {
    const target = e.target;
    const td = target && target.closest && target.closest('td.stock-link');
    if (td && ST.openStockDetail) {
      const digestRow = td.closest && td.closest('tr.digest-evidence-row');
      e.stopPropagation();
      e.preventDefault();
      if (digestRow && typeof ST.activateDigestEvidenceRow === 'function') {
        ST.activateDigestEvidenceRow(digestRow);
        return;
      }
      ST.openStockDetail(td.dataset.code);
    }
  }, true);

  /* ==================== 5. 通用代码选择器 ==================== */
  let pickerData = null;
  async function ensurePickerData() {
    if (pickerData) return pickerData;
    try { pickerData = await ST.api('/api/code-picker'); }
    catch (e) { pickerData = { watchlist: [], holdings: [] }; }
    return pickerData;
  }

  function attachDetailButton(wrap, input) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn ghost picker-detail';
    btn.textContent = '详情';
    btn.title = '打开该股票的个股详情';
    btn.addEventListener('click', () => {
      const code = input.value.trim().split(/[\s,]+/).pop();
      if (code && ST.openStockDetail) ST.openStockDetail(code);
      else ST.toast('请先填股票代码', 'info');
    });
    wrap.appendChild(btn);
  }

  function attachCodePicker(input, withPicker = true) {
    if (!input || !input.parentNode) return;
    const wrap = document.createElement('span');
    wrap.className = 'picker-wrap';
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);

    if (!withPicker) {          // 已有专用下拉的输入框：只挂「详情」按钮
      attachDetailButton(wrap, input);
      return;
    }

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn ghost picker-btn';
    btn.textContent = '自选/持仓';
    btn.title = '从已收藏或持仓中选代码';
    wrap.appendChild(btn);

    attachDetailButton(wrap, input);

    const pop = document.createElement('div');
    pop.className = 'picker-pop hidden';
    pop.innerHTML = '<input type="text" class="picker-search" placeholder="搜索代码或名称…">'
      + '<div class="picker-items"></div>';
    wrap.appendChild(pop);
    const search = pop.querySelector('.picker-search');
    const items = pop.querySelector('.picker-items');

    /* 选项只构建一次，搜索时仅切换 hidden：
       每次按键都 innerHTML 重建会不断增删 DOM 节点，预览 WebView 注入脚本
       容易在节点消失后拿到 null 并调 getBoundingClientRect。 */
    async function buildItems() {
      if (items.dataset.built === '1') return;
      const d = await ensurePickerData();
      let html = '';
      for (const [label, rows] of [['我的自选', d.watchlist || []], ['当前持仓', d.holdings || []]]) {
        html += '<div class="picker-group">' + esc(label)
          + ' (<span class="picker-count">0</span>)</div>';
        html += rows.map(x => '<button type="button" class="picker-item" data-code="'
          + esc(x.code) + '" data-name="' + esc(x.name || '')
          + '"><code>' + esc(x.code) + '</code> ' + esc(x.name || '') + '</button>').join('');
      }
      html += '<div class="dim picker-empty hidden">没有匹配的股票</div>';
      items.innerHTML = html;
      items.dataset.built = '1';

      items.querySelectorAll('.picker-item').forEach(b => b.addEventListener('click', () => {
        const code = b.dataset.code;
        if (input.id === 'codes') {
          const cur = input.value.trim();
          input.value = cur ? cur + ',' + code : code;
        } else {
          input.value = code;
        }
        pop.classList.add('hidden');
        toast('已选择 ' + code, 'ok', 1600);
        // 让表单的「代码 → 名称」自动填充也能在选择后触发
        if (input.dispatchEvent) {
          input.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }));
    }

    function applyFilter() {
      const kw = search.value.trim().toLowerCase();
      let visible = 0;
      items.querySelectorAll('.picker-item').forEach(b => {
        const hay = (b.dataset.code + ' ' + (b.dataset.name || '')).toLowerCase();
        const show = !kw || hay.includes(kw);
        b.classList.toggle('hidden', !show);
        if (show) visible += 1;
      });
      items.querySelectorAll('.picker-group').forEach(g => {
        let n = 0;
        let node = g.nextElementSibling;
        while (node && node.classList && node.classList.contains('picker-item')) {
          if (!node.classList.contains('hidden')) n += 1;
          node = node.nextElementSibling;
        }
        g.classList.toggle('hidden', n === 0);
        const count = g.querySelector('.picker-count');
        if (count) count.textContent = String(n);
      });
      const empty = items.querySelector('.picker-empty');
      if (empty) empty.classList.toggle('hidden', visible > 0);
    }

    async function render() {
      await buildItems();
      applyFilter();
    }

    btn.addEventListener('click', async e => {
      e.stopPropagation();
      const willOpen = pop.classList.contains('hidden');
      document.querySelectorAll('.picker-pop').forEach(p => p.classList.add('hidden'));
      if (willOpen) { pop.classList.remove('hidden'); await render(); search.focus(); }
    });
    search.addEventListener('input', applyFilter);
    search.addEventListener('keydown', e => {
      const visible = Array.from(items.querySelectorAll('.picker-item'))
        .filter(b => !b.classList.contains('hidden'));
      if (!visible.length) return;
      let idx = visible.findIndex(b => b.classList.contains('kbd-active'));
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (idx >= 0) visible[idx].classList.remove('kbd-active');
        idx = e.key === 'ArrowDown'
          ? (idx + 1) % visible.length
          : (idx <= 0 ? visible.length - 1 : idx - 1);
        visible[idx].classList.add('kbd-active');
      } else if (e.key === 'Enter') {
        e.preventDefault();
        (idx >= 0 ? visible[idx] : visible[0]).click();
      } else if (e.key === 'Escape') {
        pop.classList.add('hidden');
        input.focus();
      }
    });
    pop.addEventListener('click', e => e.stopPropagation());
  }
  /* 延后到 DOM 就绪再改结构：文档解析期间搬动 input 会让宿主 WebView
     持有的元素引用失效（曾出现注入脚本对 null 调 getBoundingClientRect）。 */
  let pickersMounted = false;
  function mountPickers() {
    if (pickersMounted) return;
    pickersMounted = true;
    PICKER_IDS.forEach(id => attachCodePicker($(id), true));
    DETAIL_ONLY_IDS.forEach(id => attachCodePicker($(id), false));
  }
  document.addEventListener('click', () =>
    document.querySelectorAll('.picker-pop').forEach(p => p.classList.add('hidden')));

  /* ==================== 6. 自动刷新（可暂停 + 更新时间） ==================== */
  const autoBox = $('auto-refresh'), intervalSel = $('auto-interval');
  let autoTimer = null;
  function applyAuto() {
    if (autoTimer) clearInterval(autoTimer);
    autoTimer = null;
    if (!autoBox.checked) return;
    autoTimer = setInterval(() => { if (!document.hidden) window.refresh(); },
      Number(intervalSel.value || 30000));
  }
  try {
    autoBox.checked = LS.getItem('st.auto') === '1';
    intervalSel.value = LS.getItem('st.interval') || '30000';
  } catch (e) { /* localStorage 不可用时用默认值 */ }
  autoBox.addEventListener('change', () => {
    try { LS.setItem('st.auto', autoBox.checked ? '1' : '0'); } catch (e) { /* ignore */ }
    applyAuto();
    toast(autoBox.checked ? '自动刷新已开启' : '自动刷新已暂停', 'info', 1800);
  });
  intervalSel.addEventListener('change', () => {
    try { LS.setItem('st.interval', intervalSel.value); } catch (e) { /* ignore */ }
    applyAuto();
  });
  applyAuto();

  /* ==================== 7. 命令面板 + 记住上次 tab ==================== */
  const COMMANDS = TABS.map(([id, label]) => ({
    label: '打开 ' + label, hint: '页面', run: () => goTab(id),
  })).concat([
    { label: '刷新当前页', hint: '强制拉新行情', run: () => ST.forceRefresh() },
    { label: '清除慢任务缓存', hint: '回测 / 寻优 / 预测',
      run: () => {
        ST.clearCache();
        ST.post('/api/cache/clear-quotes', {}).catch(() => {});
        toast('缓存已清除', 'ok');
      } },
    { label: '导出当前页表格 CSV', hint: '第一张表',
      run: () => {
        const panel = $('panel-' + activeTab);
        const table = panel && panel.querySelector('table');
        if (table) exportCsv(table); else toast('当前页没有表格', 'info');
      } },
    { label: '切换自动刷新', hint: '开 / 关',
      run: () => { autoBox.checked = !autoBox.checked; applyAuto();
        toast(autoBox.checked ? '自动刷新已开启' : '自动刷新已暂停', 'info', 1800); } },
    { label: '查看个股详情', hint: '取当前代码框的股票',
      run: () => {
        const ids = ['codes', 'kline-code', 'bt-code', 'lab-code', 'predict-code',
                     'w-code', 'a-code', 'p-code', 'wl-code', 'pos-code'];
        let picked = '';
        for (const id of ids) {
          const el = $(id);
          if (!el) continue;
          const v = el.value.trim().split(/[\s,]+/).pop();
          if (/^(sh|sz|hk|bj|us)?\d{6}$/i.test(v)) { picked = v; break; }
        }
        if (picked && ST.openStockDetail) ST.openStockDetail(picked);
        else toast('先在任意代码框填一个股票代码', 'info');
      } },
  ]);
  let cmdIndex = 0, cmdFiltered = COMMANDS.slice();

  function renderCmd() {
    const kw = $('cmd-input').value.trim().toLowerCase();
    cmdFiltered = COMMANDS.filter(c => !kw || (c.label + c.hint).toLowerCase().includes(kw));
    cmdIndex = Math.min(cmdIndex, Math.max(0, cmdFiltered.length - 1));
    $('cmd-list').innerHTML = cmdFiltered.length
      ? cmdFiltered.map((c, i) => '<div class="cmd-item ' + (i === cmdIndex ? 'active' : '')
          + '" data-i="' + i + '"><span>' + esc(c.label) + '</span><span class="dim">'
          + esc(c.hint) + '</span></div>').join('')
      : '<div class="dim cmd-empty">没有匹配的命令</div>';
    $('cmd-list').querySelectorAll('.cmd-item').forEach(el =>
      el.addEventListener('click', () => { cmdIndex = Number(el.dataset.i); runCmd(); }));
  }
  function openCmd(help) {
    $('cmd-panel').classList.remove('hidden');
    const input = $('cmd-input');
    input.value = '';
    input.placeholder = help ? '快捷键：Ctrl+K 命令面板 · ? 帮助 · Esc 关闭'
      : '输入页面名或动作，回车执行…';
    cmdIndex = 0;
    renderCmd();
    input.focus();
  }
  function closeCmd() { $('cmd-panel').classList.add('hidden'); }
  function runCmd() {
    const c = cmdFiltered[cmdIndex];
    if (!c) return;
    closeCmd();
    c.run();
  }
  $('cmd-input').addEventListener('input', () => { cmdIndex = 0; renderCmd(); });
  $('cmd-input').addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') {
      cmdIndex = Math.min(cmdIndex + 1, cmdFiltered.length - 1); renderCmd(); e.preventDefault();
    } else if (e.key === 'ArrowUp') {
      cmdIndex = Math.max(cmdIndex - 1, 0); renderCmd(); e.preventDefault();
    } else if (e.key === 'Enter') { runCmd(); }
    else if (e.key === 'Escape') { closeCmd(); }
  });
  $('cmd-open').addEventListener('click', () => openCmd(false));
  $('cmd-panel').addEventListener('click', e => { if (e.target.id === 'cmd-panel') closeCmd(); });
  document.addEventListener('keydown', e => {
    const tag = (e.target && e.target.tagName) || '';
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(tag);
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault(); openCmd(false);
    } else if (e.key === 'Escape') { closeCmd(); }
    else if (e.key === '?' && !typing) { e.preventDefault(); openCmd(true); }
  });

  /* ==================== 7. 布局偏好与操作手感 ==================== */

  const densityBox = $('density-compact');
  function applyDensity(compact) {
    if (document.body) document.body.classList.toggle('density-compact', compact);
    if (densityBox) densityBox.checked = compact;
    try { LS.setItem('st.density', compact ? 'compact' : 'comfortable'); } catch (e) { /* ignore */ }
  }
  if (densityBox) densityBox.addEventListener('change', () => applyDensity(densityBox.checked));

  const toTop = $('to-top');
  function syncToTop() {
    if (toTop) toTop.classList.toggle('hidden', (window.scrollY || 0) < 400);
  }
  if (toTop) toTop.addEventListener('click', () => {
    if (window.scrollTo) window.scrollTo({ top: 0, behavior: 'smooth' });
  });
  if (window.addEventListener) {
    window.addEventListener('scroll', syncToTop, { passive: true });
  }

  /* 表单回车提交：容器 data-enter 指向默认按钮。
     picker 搜索框与命令面板有各自的 Enter 语义，必须排除。 */
  document.addEventListener('keydown', e => {
    if (e.key !== 'Enter' || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const el = e.target;
    if (!el || !/^(INPUT|SELECT)$/.test(el.tagName || '')) return;
    if (el.closest('.picker-pop') || el.closest('#cmd-panel')) return;
    const host = el.closest('[data-enter]');
    if (!host) return;
    const btn = $(host.dataset.enter);
    if (!btn || btn.disabled) return;
    e.preventDefault();
    btn.click();
  });

  /* 确认勾选门禁：没勾「确认执行」时提交按钮不可用，写完后自动重新禁用 */
  function syncConfirmGates() {
    document.querySelectorAll('.confirm[data-gate]').forEach(label => {
      const box = label.querySelector('input[type=checkbox]');
      if (!box) return;
      (label.dataset.gate || '').split(',').forEach(id => {
        const btn = $(id.trim());
        if (!btn) return;
        btn.disabled = !box.checked;
        btn.title = box.checked ? '' : '请先勾选「确认执行」';
      });
    });
  }
  ST.syncConfirmGates = syncConfirmGates;
  document.querySelectorAll('.confirm[data-gate] input[type=checkbox]').forEach(box =>
    box.addEventListener('change', syncConfirmGates));

  /* 侧栏：宽屏默认展开，窄于 960px 默认图标轨。用户手动选择写入 st.side，
     组折叠写入 st.nav.groups。两者都不动 st.tab / st.density。 */
  const NAV_GROUP_IDS = ['daily', 'analysis', 'trade', 'system'];
  const NARROW_MQ = '(max-width: 959px)';

  function readGroupMap() {
    try {
      const raw = LS.getItem('st.nav.groups');
      const parsed = raw ? JSON.parse(raw) : {};
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
      return parsed;
    } catch (e) { return {}; }
  }
  function narrowViewport() {
    try {
      return !!(window.matchMedia && window.matchMedia(NARROW_MQ).matches);
    } catch (e) { return false; }
  }
  function explicitExpanded() {
    if (!document.body) return null;
    if (document.body.classList.contains('side-expanded')) return true;
    if (document.body.classList.contains('side-rail')) return false;
    return null;
  }
  function syncToggleButton(expanded) {
    const btn = $('side-toggle');
    if (!btn) return;
    if (btn.setAttribute) btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    btn.title = expanded ? '收起导航' : '展开导航';
  }
  function applySide(expanded, persist) {
    if (!document.body) return;
    document.body.classList.toggle('side-expanded', !!expanded);
    document.body.classList.toggle('side-rail', !expanded);
    syncToggleButton(!!expanded);
    if (persist) {
      try { LS.setItem('st.side', expanded ? 'expanded' : 'rail'); } catch (e) { /* ignore */ }
    }
  }
  function applyGroupMap(map) {
    NAV_GROUP_IDS.forEach(id => {
      const el = document.getElementById('nav-group-' + id);
      if (!el) return;
      const collapsed = !!map[id];
      el.classList.toggle('is-collapsed', collapsed);
      const toggle = el.querySelector && el.querySelector('.nav-group-toggle');
      if (toggle && toggle.setAttribute) {
        toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      }
    });
  }
  function setGroupCollapsed(id, collapsed) {
    if (NAV_GROUP_IDS.indexOf(id) === -1) return;
    const map = readGroupMap();
    if (collapsed) map[id] = true;
    else delete map[id];
    try { LS.setItem('st.nav.groups', JSON.stringify(map)); } catch (e) { /* ignore */ }
    applyGroupMap(map);
  }
  function restoreNav() {
    let side = null;
    try { side = LS.getItem('st.side'); } catch (e) { /* ignore */ }
    if (side === 'expanded') applySide(true, false);
    else if (side === 'rail') applySide(false, false);
    else syncToggleButton(!narrowViewport());
    applyGroupMap(readGroupMap());
  }
  function markActiveGroup() {
    document.querySelectorAll('.nav-group').forEach(group => {
      const on = !!(group.querySelector && group.querySelector('.tab.active'));
      group.classList.toggle('has-active', on);
    });
  }
  ST.nav = {
    setExpanded(on) { applySide(!!on, true); },
    setGroupCollapsed(id, collapsed) { setGroupCollapsed(id, !!collapsed); },
    restore: restoreNav,
  };

  const sideToggle = $('side-toggle');
  if (sideToggle) {
    sideToggle.addEventListener('click', () => {
      const explicit = explicitExpanded();
      const next = explicit === null ? narrowViewport() : !explicit;
      applySide(next, true);
    });
  }
  document.querySelectorAll('.nav-group-toggle').forEach(btn => {
    btn.addEventListener('click', () => {
      const group = btn.closest && btn.closest('.nav-group');
      const id = group && group.dataset && group.dataset.group;
      if (!id) return;
      setGroupCollapsed(id, !group.classList.contains('is-collapsed'));
    });
  });
  if (window.matchMedia) {
    try {
      const mq = window.matchMedia(NARROW_MQ);
      const onChange = () => { if (explicitExpanded() === null) syncToggleButton(!narrowViewport()); };
      if (mq.addEventListener) mq.addEventListener('change', onChange);
      else if (mq.addListener) mq.addListener(onChange);
    } catch (e) { /* 宿主没有 matchMedia 时沿用宽屏默认 */ }
  }

  /* 侧栏里让当前页保持在可视区域（组很长或刚展开时） */
  function scrollActiveTabIntoView() {
    const btn = document.querySelector('.tab.active');
    const bar = $('side-nav');
    if (!btn || !bar || !btn.scrollIntoView) return;
    const top = btn.offsetTop || 0;
    const bottom = top + (btn.offsetHeight || btn.offsetWidth || 0);
    const viewTop = bar.scrollTop || 0;
    const viewBottom = viewTop + (bar.clientHeight || bar.clientWidth || 0);
    if (top < viewTop || bottom > viewBottom) {
      // 延后一帧再滚动，避开预览容器注入脚本在加载期测量 DOM 的窗口
      const run = () => btn.scrollIntoView({
        behavior: 'smooth', block: 'nearest', inline: 'nearest',
      });
      if (window.requestAnimationFrame) window.requestAnimationFrame(run);
      else run();
    }
  }

  /* ==================== 8. 页内分段子标签（渐进展开，减少单页堆叠） ==================== */
  function goSubtab(group, key, persist = true) {
    if (!group || !key) return;
    const bar = document.querySelector(`.subtabs[data-subtabs="${group}"]`);
    if (bar && bar.querySelectorAll) {
      bar.querySelectorAll('.subtab[data-sub]').forEach(btn => {
        const on = btn.dataset.sub === key;
        btn.classList.toggle('active', on);
        if (btn.setAttribute) btn.setAttribute('aria-selected', on ? 'true' : 'false');
      });
    }
    document.querySelectorAll(`.subpane[data-subpane-group="${group}"]`).forEach(pane => {
      pane.classList.toggle('hidden', pane.dataset.subpane !== key);
    });
    if (persist) {
      try { LS.setItem('st.subtab.' + group, key); } catch (e) { /* ignore */ }
    }
  }
  ST.goSubtab = goSubtab;

  function initSubtabs() {
    document.querySelectorAll('.subtabs[data-subtabs]').forEach(bar => {
      const group = bar.dataset && bar.dataset.subtabs;
      if (!group) return;
      const btns = Array.from(bar.querySelectorAll('.subtab[data-sub]'));
      if (!btns.length) return;
      btns.forEach(btn => {
        btn.addEventListener('click', () => goSubtab(group, btn.dataset.sub, true));
      });
      let saved = null;
      try { saved = LS.getItem('st.subtab.' + group); } catch (e) { /* ignore */ }
      const valid = saved && btns.some(b => b.dataset.sub === saved);
      const fallback = (btns.find(b => b.classList.contains('active')) || btns[0]).dataset.sub;
      goSubtab(group, valid ? saved : fallback, false);
    });

    // 点外部自动收起顶栏「偏好」下拉卡片
    document.addEventListener('click', e => {
      const prefs = $('topbar-prefs');
      if (!prefs || !prefs.open) return;
      const inside = e.target && e.target.closest && e.target.closest('#topbar-prefs');
      if (!inside) prefs.open = false;
    });
  }

  document.querySelectorAll('.tab').forEach(btn => btn.addEventListener('click', () => {
    try { LS.setItem('st.tab', btn.dataset.tab); } catch (e) { /* ignore */ }
    markActiveGroup();
    scrollActiveTabIntoView();
  }));
  function initAfterDom() {
    mountPickers();
    initSubtabs();
    let saved = null, compact = false;
    try {
      saved = LS.getItem('st.tab');
      compact = LS.getItem('st.density') === 'compact';
    } catch (e) { /* ignore */ }
    applyDensity(compact);
    restoreNav();
    syncConfirmGates();
    syncToTop();
    if (saved && document.querySelector('.tab[data-tab="' + saved + '"]')) {
      goTab(saved);
      scrollActiveTabIntoView();
    }
    markActiveGroup();
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAfterDom);
  } else {
    initAfterDom();
  }
})();
