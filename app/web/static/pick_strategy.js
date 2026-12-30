/* 5/5 全命中 T+1/T+2 策略工作台：9:00 买卖操作清单 + 模拟盘跟踪 + 历史回测对照
   包在 IIFE 里，避免与 app.js / ux.js / p1.js / p2.js 顶层标识符冲突。 */

(() => {
  const ST = window.ST;
  const {
    $, api, post, fmt, signed, cls, esc, card,
    showError, clearError, register, finite, tableRows,
  } = ST;

  function clientId(btn) {
    if (!btn.dataset.cid) {
      btn.dataset.cid = (window.crypto && crypto.randomUUID)
        ? crypto.randomUUID()
        : 'ps-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    }
    return btn.dataset.cid;
  }

  function equitySvg(points, initialCash) {
    const vals = [Number(initialCash || 100000)].concat(
      (points || []).map(p => Number(p.equity)).filter(Number.isFinite)
    );
    if (vals.length < 2) return '<span class="dim">暂无足够结算点绘制曲线</span>';
    const w = 680, h = 180, pad = 24;
    const min = Math.min(...vals), max = Math.max(...vals);
    const span = (max - min) || 1;
    const coords = vals.map((v, i) => {
      const x = pad + (i / (vals.length - 1)) * (w - pad * 2);
      const y = h - pad - ((v - min) / span) * (h - pad * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(' ');
    const up = vals[vals.length - 1] >= vals[0];
    const color = up ? 'var(--up, #f25c54)' : 'var(--down, #2ec4b6)';
    return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" role="img" aria-label="策略权益曲线">
      <polyline fill="none" stroke="${color}" stroke-width="2" points="${coords}" />
      <text x="${pad}" y="14" fill="currentColor" font-size="11" opacity="0.7">最高 ${fmt(max)} · 最低 ${fmt(min)} · 最新 ${fmt(vals[vals.length - 1])}</text>
    </svg>`;
  }

  function jumpToWrite(side, code, name, price, qty) {
    if ($('#w-side')) $('#w-side').value = side;
    if ($('#w-code')) $('#w-code').value = code || '';
    if ($('#w-name')) $('#w-name').value = name || '';
    if ($('#w-price') && price) $('#w-price').value = String(price);
    if ($('#w-qty') && qty) $('#w-qty').value = String(qty);
    if ($('#w-strategy')) $('#w-strategy').value = '5/5全命中T+1';
    if (typeof ST.goTab === 'function') ST.goTab('write');
    if (typeof ST.toast === 'function') ST.toast(`已预填 ${code}，核对后勾选确认即可录入`, 'info');
  }

  function renderAlert(a) {
    const meta = $('#ps-alert-meta');
    if (meta) {
      meta.textContent = a.is_trading_day
        ? `${a.date} · 买 ${a.buy.length} / 卖 ${a.sell.length} · 参考资金 ${fmt(a.capital, 0)} 元`
        : `${a.date} 非交易日，今日无操作`;
    }
    if ($('#ps-buy-sub')) {
      $('#ps-buy-sub').textContent = a.buy_signal_date ? `信号日 ${a.buy_signal_date}` : '';
    }
    if ($('#ps-sell-sub')) {
      $('#ps-sell-sub').textContent = a.sell_entry_date ? `买入日 ${a.sell_entry_date}` : '';
    }

    const buyRows = (a.buy || []).map(b => `<tr class="clickable" data-code="${esc(b.code)}">
      <td>${esc(b.code)}</td>
      <td>${esc(b.name || '')}</td>
      <td class="num">${finite(b.signal_close)}</td>
      <td class="num up"><strong>${b.buy_limit ? finite(b.buy_limit) : '-'}</strong></td>
      <td class="num">${fmt(b.ref_shares, 0)}</td>
      <td><button type="button" class="btn ghost" data-prefill="buy"
        data-code="${esc(b.code)}" data-name="${esc(b.name || '')}"
        data-price="${esc(b.buy_limit || b.signal_close || '')}"
        data-qty="${esc(b.ref_shares || 100)}">去录入</button></td>
    </tr>`).join('');
    tableRows($('#ps-buy-table'), buyRows, 6, a.is_trading_day ? '今日无 5/5 买入信号' : '今日非交易日');

    const sellRows = (a.sell || []).map(s => `<tr class="clickable" data-code="${esc(s.code)}">
      <td>${esc(s.code)}</td>
      <td>${esc(s.name || '')}</td>
      <td class="num">${s.unverified ? '缺失' : finite(s.entry_open)}</td>
      <td class="num">${s.unverified ? '-' : finite(s.prev_close)}</td>
      <td class="num down"><strong>${s.sell_hint ? finite(s.sell_hint) : '开盘价卖'}</strong></td>
      <td><button type="button" class="btn ghost" data-prefill="sell"
        data-code="${esc(s.code)}" data-name="${esc(s.name || '')}"
        data-price="${esc(s.prev_close || '')}" data-qty="100">去录入</button></td>
    </tr>`).join('');
    tableRows($('#ps-sell-table'), sellRows, 6, a.is_trading_day ? '今日无到期卖出持仓' : '今日非交易日');

    const notesEl = $('#ps-alert-notes');
    if (notesEl) {
      const notes = a.notes || [];
      notesEl.innerHTML = notes.length ? 'ℹ️ ' + notes.map(esc).join(' · ') : '';
    }
  }

  function renderSummary(d) {
    const m = d.metrics || {};
    const cfg = d.config || {};
    if ($('#ps-updated')) {
      $('#ps-updated').textContent = d.updated_at
        ? `更新于 ${String(d.updated_at).replace('T', ' ')} · 已登记 ${d.registered_count || 0} 期`
        : '尚未执行跟踪结算';
    }
    if ($('#ps-cards')) {
      $('#ps-cards').innerHTML = [
        card('当前权益', fmt(m.final_equity) + ' 元', cls((m.final_equity || 0) - (m.initial_cash || 0)),
          `初始 ${fmt(m.initial_cash, 0)} 元`),
        card('累计收益率', signed(m.total_return_pct) + '%', cls(m.total_return_pct)),
        card('最大回撤', finite(m.max_drawdown_pct, 2) + '%', 'down'),
        card('胜率', finite(m.win_rate, 1) + '%', 'neutral',
          `${fmt(m.win_count, 0)} / ${fmt(m.trade_count, 0)} 笔`),
        card('盈亏比', finite(m.profit_loss_ratio, 2), 'neutral',
          `均盈 ${signed(m.avg_profit_pct)}% / 均亏 ${finite(m.avg_loss_pct)}%`),
        card('待结算', fmt((d.pending || []).length, 0) + ' 期', 'neutral',
          `口径 ${cfg.slot || 'pm'} · 高开 ≤ ${cfg.max_gap_pct ?? '不限'}%`),
      ].join('');
    }
    if ($('#ps-equity-chart')) {
      $('#ps-equity-chart').innerHTML = equitySvg(d.equity || [], m.initial_cash);
    }

    const pendingRows = (d.pending || []).map(p => {
      const codes = (p.picks || []).map(x => `${x.code}${x.name ? ' ' + x.name : ''}`).join('、');
      return `<tr>
        <td>${esc(p.pick_date)}</td>
        <td>${esc(p.entry_date)}</td>
        <td>${esc(p.exit_date)}</td>
        <td class="num">${fmt((p.picks || []).length, 0)}</td>
        <td>${esc(codes || '-')}</td>
      </tr>`;
    }).join('');
    tableRows($('#ps-pending-table'), pendingRows, 5, '当前无待结算信号');

    const tradeRows = (d.trades || []).map(t => `<tr class="clickable" data-code="${esc(t.code)}">
      <td>${esc(t.pick_date)}</td>
      <td>${esc(t.code)}</td>
      <td>${esc(t.name || '')}</td>
      <td class="num">${finite(t.signal_close)}</td>
      <td class="num">${finite(t.entry_open)}</td>
      <td class="num">${finite(t.exit_open)}</td>
      <td class="num ${cls(t.gap_pct)}">${signed(t.gap_pct)}%</td>
      <td class="num">${fmt(t.shares, 0)}</td>
      <td class="num ${cls(t.return_pct)}">${signed(t.return_pct)}%</td>
      <td class="num ${cls(t.pnl)}">${signed(t.pnl)}</td>
    </tr>`).join('');
    tableRows($('#ps-trades-table'), tradeRows, 10, '暂无策略成交记录，点击「执行今日结算」初始化');
  }

  async function loadPickStrategy() {
    clearError();
    if ($('#ps-alert-hint')) $('#ps-alert-hint').textContent = '加载中…';
    try {
      const [summary, alert] = await Promise.all([
        api('/api/pick-strategy/summary'),
        api('/api/pick-strategy/alert'),
      ]);
      renderSummary(summary);
      renderAlert(alert);
      if ($('#ps-alert-hint')) $('#ps-alert-hint').textContent = '';
    } catch (e) {
      if ($('#ps-alert-hint')) $('#ps-alert-hint').textContent = '加载失败：' + String(e.message || e);
      showError(String(e.message || e));
    }
  }

  async function runTrack() {
    const btn = $('#ps-track-btn');
    clearError();
    if (!$('#ps-track-confirm').checked) {
      showError('请先勾选「确认执行」');
      return;
    }
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '结算中…';
    try {
      const res = await post('/api/write/pick-strategy/track', {
        confirm: true,
        client_id: clientId(btn),
      });
      delete btn.dataset.cid;
      $('#ps-track-confirm').checked = false;
      const r = res.result || {};
      $('#ps-track-hint').textContent =
        `结算完成：新增登记 ${fmt(r.new_registered, 0)} 期，本次成交 ${fmt((r.new_trades || []).length, 0)} 笔`;
      await loadPickStrategy();
    } catch (e) {
      showError(String(e.message || e));
    } finally {
      btn.disabled = false; btn.textContent = orig;
      if (ST.syncConfirmGates) ST.syncConfirmGates();
    }
  }

  async function runBacktestCompare() {
    const btn = $('#ps-bt-run');
    clearError();
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '回测中…';
    if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = '正在重放历史 daily_picks…';
    try {
      const gapRaw = $('#ps-bt-gap').value.trim();
      const d = await post('/api/pick-strategy/backtest', {
        slot: $('#ps-bt-slot').value,
        require_full_match: $('#ps-bt-full').checked,
        max_gap_pct: gapRaw === '' ? null : Number(gapRaw),
        initial_cash: Number($('#ps-bt-cash').value || 100000),
      });
      const days = d.days || [];
      $('#ps-bt-result').innerHTML = `
        <div class="cards">
          ${card('回测收益率', signed(d.total_return_pct) + '%', cls(d.total_return_pct),
            `${fmt(d.initial_cash, 0)} → ${fmt(d.final_equity)} 元`)}
          ${card('最大回撤', finite(d.max_drawdown_pct, 2) + '%', 'down')}
          ${card('胜率', finite(d.win_rate, 1) + '%', 'neutral',
            `${fmt(d.win_count, 0)} / ${fmt(d.trade_count, 0)} 笔`)}
          ${card('盈亏比', finite(d.profit_loss_ratio, 2))}
          ${card('高开放弃', fmt(d.skipped_gap, 0) + ' 笔', 'neutral',
            `费用 ${fmt((d.total_commission || 0) + (d.total_tax || 0))} 元`)}
        </div>
        <div class="result-box">
          <h3>回测每日权益</h3>
          <div class="chart">${equitySvg(days, d.initial_cash)}</div>
        </div>`;
      if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = `完成：共 ${days.length} 个交易批次、${d.trade_count || 0} 笔成交`;
    } catch (e) {
      if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = '回测失败';
      showError(String(e.message || e));
    } finally {
      btn.disabled = false; btn.textContent = orig;
    }
  }

  function handlePrefillClick(e) {
    const btn = e.target && e.target.closest && e.target.closest('button[data-prefill]');
    if (!btn) return;
    e.stopPropagation();
    jumpToWrite(
      btn.dataset.prefill,
      btn.dataset.code,
      btn.dataset.name,
      btn.dataset.price,
      btn.dataset.qty
    );
  }

  register('strategy', loadPickStrategy);
  if ($('#ps-refresh')) $('#ps-refresh').addEventListener('click', loadPickStrategy);
  if ($('#ps-track-btn')) $('#ps-track-btn').addEventListener('click', runTrack);
  if ($('#ps-bt-run')) $('#ps-bt-run').addEventListener('click', runBacktestCompare);
  if ($('#ps-buy-table')) $('#ps-buy-table').addEventListener('click', handlePrefillClick);
  if ($('#ps-sell-table')) $('#ps-sell-table').addEventListener('click', handlePrefillClick);
})();
