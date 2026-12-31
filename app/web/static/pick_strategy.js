/* 5/5 全命中 T+1/T+2 策略工作台（v0.5.0）
   功能：9:00 买卖操作清单 + 候选一键排雷 + 人工挂单草稿(dry-run) +
        多档模拟盘跟踪 + 实盘偏差复盘 + 多参数回测 & 一键多方案叠加对比。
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

  function equitySvgFallback(points, initialCash) {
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

  function renderEquityChart(container, points, initialCash, title = '模拟盘权益') {
    if (!container) return;
    const base = Number(initialCash || 100000);
    const list = [{ date: '初始', equity: base, return_pct: 0 }].concat(
      (points || []).filter(p => Number.isFinite(Number(p.equity))).map(p => ({
        date: p.exit_date || p.pick_date || p.date || '',
        equity: Number(p.equity),
        return_pct: base > 0 ? Number(((Number(p.equity) / base - 1) * 100).toFixed(2)) : 0,
      }))
    );
    if (window.STCharts && typeof window.STCharts.renderMultiLine === 'function' && list.length >= 2) {
      window.STCharts.renderMultiLine(container, [{ name: title, points: list }], {
        valueField: 'equity',
        unit: '元',
        height: 200,
        label: title,
      });
      return;
    }
    container.innerHTML = equitySvgFallback(points, initialCash);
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

  function currentProfile() {
    const sel = $('#ps-profile');
    return (sel && sel.value) ? sel.value : 'default';
  }

  function riskTag(level, score, flags) {
    if (!level) return '<span class="dim">—</span>';
    const title = (flags && flags.length) ? esc(flags.join('；')) : '规则全部放行';
    if (level === 'high') return `<span class="tag bad" title="${title}">高危 ${fmt(score, 0)}</span>`;
    if (level === 'medium') return `<span class="tag warn" title="${title}">中危 ${fmt(score, 0)}</span>`;
    return `<span class="tag good" title="${title}">低危 ${fmt(score, 0)}</span>`;
  }

  function renderAlert(a) {
    const meta = $('#ps-alert-meta');
    if (meta) {
      meta.textContent = a.is_trading_day
        ? `${a.date} · 买 ${a.buy.length} / 卖 ${a.sell.length} · 参考资金 ${fmt(a.capital, 0)} 元`
        : `${a.date} 非交易日，今日无操作`;
    }
    const banner = $('#ps-regime-banner');
    if (banner) {
      const mr = a.market_regime;
      if (mr && mr.advice) {
        const regCls = mr.regime === 'bull' ? 'bull' : (mr.regime === 'bear' ? 'bear' : '');
        const nums = (mr.bench_close != null && mr.bench_ma != null)
          ? `${esc(mr.benchmark_code || 'sh000001')}（${esc(mr.signal_date || '')}）：收盘 ${finite(mr.bench_close)} vs MA${esc(mr.ma_period || 20)} ${finite(mr.bench_ma)}`
          : '';
        banner.className = `regime-banner ${regCls}`.trim();
        banner.innerHTML = `<strong>${esc(mr.advice)}</strong>` +
          (nums ? `<span class="regime-nums">${nums}</span>` : '');
        banner.classList.remove('hidden');
      } else {
        banner.classList.add('hidden');
        banner.innerHTML = '';
      }
    }
    if ($('#ps-buy-sub')) {
      $('#ps-buy-sub').textContent = a.buy_signal_date ? `信号日 ${a.buy_signal_date}` : '';
    }
    if ($('#ps-sell-sub')) {
      $('#ps-sell-sub').textContent = a.sell_entry_date ? `买入日 ${a.sell_entry_date}` : '';
    }

    const buyRows = (a.buy || []).map(b => {
      const p75 = b.target_p75 ? finite(b.target_p75) : '-';
      const sl = b.stop_loss_ref ? finite(b.stop_loss_ref) : '-';
      const fcCell = (b.target_p75 || b.stop_loss_ref) ? `${p75} / ${sl}` : '<span class="dim">—</span>';
      return `<tr class="clickable" data-code="${esc(b.code)}">
        <td>${esc(b.code)}</td>
        <td>${esc(b.name || '')}</td>
        <td class="num">${finite(b.signal_close)}</td>
        <td class="num up"><strong>${b.buy_limit ? finite(b.buy_limit) : '-'}</strong></td>
        <td class="num">${fmt(b.ref_shares, 0)}</td>
        <td>${riskTag(b.risk_level, b.risk_score, b.risk_flags)}</td>
        <td class="num">${fcCell}</td>
        <td><button type="button" class="btn ghost" data-prefill="buy"
          data-code="${esc(b.code)}" data-name="${esc(b.name || '')}"
          data-price="${esc(b.buy_limit || b.signal_close || '')}"
          data-qty="${esc(b.ref_shares || 100)}">去录入</button></td>
      </tr>`;
    }).join('');
    tableRows($('#ps-buy-table'), buyRows, 8, a.is_trading_day ? '今日无 5/5 买入信号' : '今日非交易日');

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
    const profSel = $('#ps-profile');
    if (profSel && Array.isArray(d.profiles) && d.profiles.length) {
      const cur = d.profile || profSel.value || 'default';
      profSel.innerHTML = d.profiles.map(p =>
        `<option value="${esc(p.profile)}"${p.profile === cur ? ' selected' : ''}>${esc(p.profile)}</option>`
      ).join('');
    }
    if ($('#ps-updated')) {
      $('#ps-updated').textContent = d.updated_at
        ? `档位 ${d.profile || 'default'} · 更新于 ${String(d.updated_at).replace('T', ' ')} · 已登记 ${d.registered_count || 0} 期`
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
    renderEquityChart($('#ps-equity-chart'), d.equity || [], m.initial_cash, `模拟盘(${d.profile || 'default'})`);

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

  function renderReconcile(rec) {
    const cardsEl = $('#ps-reconcile-cards');
    if (cardsEl && rec) {
      cardsEl.innerHTML = [
        card('策略成交', fmt(rec.sim_count, 0) + ' 笔', 'neutral',
          `实盘完整匹配 ${fmt(rec.matched_full_count, 0)} 笔`),
        card('信号捕获率', finite(rec.capture_rate_pct, 1) + '%', 'neutral',
          `买入匹配 ${fmt(rec.matched_buy_count, 0)} 笔`),
        card('平均买入滑点',
          rec.avg_entry_slippage_pct == null ? '—' : signed(rec.avg_entry_slippage_pct) + '%',
          rec.avg_entry_slippage_pct == null ? 'neutral' : cls(-rec.avg_entry_slippage_pct)),
        card('平均卖出滑点',
          rec.avg_exit_slippage_pct == null ? '—' : signed(rec.avg_exit_slippage_pct) + '%',
          rec.avg_exit_slippage_pct == null ? 'neutral' : cls(rec.avg_exit_slippage_pct)),
        card('模拟 vs 实盘均收益',
          `${signed(rec.sim_avg_return_pct)}% / ${rec.real_avg_return_pct == null ? '—' : signed(rec.real_avg_return_pct) + '%'}`,
          'neutral'),
      ].join('');
    }
    const statusMap = {
      matched: '<span class="tag good">完整匹配</span>',
      buy_only: '<span class="tag warn">仅买匹配</span>',
      missed: '<span class="tag">未实盘</span>',
    };
    const rows = ((rec && rec.rows) || []).map(r => `<tr class="clickable" data-code="${esc(r.code)}">
      <td>${esc(r.pick_date)}</td>
      <td>${esc(r.code)}</td>
      <td>${esc(r.name || '')}</td>
      <td class="num">${finite(r.sim_entry)}</td>
      <td class="num">${r.real_entry == null ? '-' : finite(r.real_entry)}</td>
      <td class="num ${r.entry_slippage_pct == null ? '' : cls(-r.entry_slippage_pct)}">${r.entry_slippage_pct == null ? '-' : signed(r.entry_slippage_pct) + '%'}</td>
      <td class="num">${finite(r.sim_exit)}</td>
      <td class="num">${r.real_exit == null ? '-' : finite(r.real_exit)}</td>
      <td class="num ${r.exit_slippage_pct == null ? '' : cls(r.exit_slippage_pct)}">${r.exit_slippage_pct == null ? '-' : signed(r.exit_slippage_pct) + '%'}</td>
      <td class="num ${r.return_delta_pct == null ? '' : cls(r.return_delta_pct)}">${r.return_delta_pct == null ? '-' : signed(r.return_delta_pct) + '%'}</td>
      <td>${statusMap[r.status] || esc(r.status)}</td>
    </tr>`).join('');
    tableRows($('#ps-reconcile-table'), rows, 11, '暂无可对比记录（录入真实交易后自动匹配）');
  }

  function renderRace(race) {
    const board = (race && race.leaderboard) || [];
    const medals = { 1: '🥇', 2: '🥈', 3: '🥉' };
    const rows = board.map((r, idx) => `<tr>
      <td>${medals[idx + 1] || (idx + 1)}</td>
      <td><code>${esc(r.profile)}</code></td>
      <td><strong>${esc(r.label || r.profile)}</strong>${r.state_exists ? '' : ' <span class="tag">待初始化</span>'}</td>
      <td class="num">${fmt(r.final_equity)}</td>
      <td class="num ${cls(r.total_return_pct)}"><strong>${signed(r.total_return_pct)}%</strong></td>
      <td class="num down">${finite(r.max_drawdown_pct, 2)}%</td>
      <td class="num">${finite(r.win_rate, 1)}%</td>
      <td class="num">${fmt(r.trade_count, 0)}</td>
      <td class="num">${fmt(r.pending_count, 0)}</td>
      <td><button type="button" class="btn ghost" data-race-profile="${esc(r.profile)}">切换查看</button></td>
    </tr>`).join('');
    tableRows($('#ps-race-table'), rows, 10, '暂无赛马档位数据');

    const chartEl = $('#ps-race-chart');
    if (chartEl && window.STCharts && typeof window.STCharts.renderMultiLine === 'function') {
      const seriesWithInit = ((race && race.series) || [])
        .filter(s => Array.isArray(s.points) && s.points.length >= 1)
        .map(s => ({
          name: s.name,
          points: [{ date: '初始', return_pct: 0, equity: 100000 }].concat(s.points),
        }));
      if (seriesWithInit.length) {
        window.STCharts.renderMultiLine(chartEl, seriesWithInit, {
          valueField: 'return_pct',
          unit: '%',
          height: 230,
          label: '多档策略模拟盘赛马曲线',
        });
      } else {
        chartEl.innerHTML = '<span class="dim">点击「一键结算全部赛马档位」初始化多档模拟盘净值曲线</span>';
      }
    }
  }

  async function loadPickStrategy() {
    clearError();
    if ($('#ps-alert-hint')) $('#ps-alert-hint').textContent = '加载中…';
    const prof = encodeURIComponent(currentProfile());
    try {
      const [summary, alert, reconcile, race] = await Promise.all([
        api('/api/pick-strategy/summary?profile=' + prof),
        api('/api/pick-strategy/alert?enrich=true'),
        api('/api/pick-strategy/reconcile?profile=' + prof).catch(() => null),
        api('/api/pick-strategy/race').catch(() => null),
      ]);
      renderSummary(summary);
      renderAlert(alert);
      if (reconcile) renderReconcile(reconcile);
      if (race) renderRace(race);
      if ($('#ps-alert-hint')) $('#ps-alert-hint').textContent = '';
    } catch (e) {
      if ($('#ps-alert-hint')) $('#ps-alert-hint').textContent = '加载失败：' + String(e.message || e);
      showError(String(e.message || e));
    }
  }

  async function runRaceSettle() {
    const btn = $('#ps-race-settle-btn');
    clearError();
    if (!$('#ps-race-confirm').checked) {
      showError('请先勾选「确认一键并行结算全部赛马档位」');
      return;
    }
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '赛马结算中…';
    if ($('#ps-race-hint')) $('#ps-race-hint').textContent = '正在并行结算全部赛马档位…';
    try {
      const res = await post('/api/write/pick-strategy/race-settle', {
        confirm: true,
        client_id: clientId(btn),
      });
      delete btn.dataset.cid;
      $('#ps-race-confirm').checked = false;
      const r = res.result || {};
      if ($('#ps-race-hint')) {
        $('#ps-race-hint').textContent =
          `赛马结算完成：共 ${(r.leaderboard || []).length} 档 · 本次新增成交 ${fmt(r.new_trades_total, 0)} 笔`;
      }
      await loadPickStrategy();
    } catch (e) {
      if ($('#ps-race-hint')) $('#ps-race-hint').textContent = '赛马结算失败';
      showError(String(e.message || e));
    } finally {
      btn.disabled = false; btn.textContent = orig;
      if (ST.syncConfirmGates) ST.syncConfirmGates();
    }
  }

  async function runRiskCheck() {
    const btn = $('#ps-risk-btn');
    const box = $('#ps-risk-result');
    clearError();
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '排雷中…';
    try {
      const codes = ($('#ps-risk-codes') && $('#ps-risk-codes').value.trim()) || '';
      const useLlm = !!($('#ps-risk-llm') && $('#ps-risk-llm').checked);
      const q = `?codes=${encodeURIComponent(codes)}&use_llm=${useLlm}`;
      const res = await api('/api/pick-strategy/risk-check' + q);
      const items = res.items || [];
      if (!items.length) {
        box.innerHTML = `<div class="result-box dim">${esc(res.note || '无可扫描标的（请先输入代码或等待今日买入信号）')}</div>`;
        box.classList.remove('hidden');
        return;
      }
      const badge = lv => {
        if (lv === 'high') return '<span class="tag bad">高危</span>';
        if (lv === 'medium') return '<span class="tag warn">中危</span>';
        return '<span class="tag good">低危</span>';
      };
      const rows = items.map(it => `<tr class="clickable" data-code="${esc(it.code)}">
        <td>${esc(it.code)}</td>
        <td>${esc(it.name || '')}</td>
        <td>${badge(it.risk_level)}</td>
        <td class="num">${fmt(it.risk_score, 0)}</td>
        <td>${esc(it.verdict || '')}</td>
        <td>${(it.flags || []).length ? it.flags.map(f => esc(f.message)).join('<br>') : '<span class="dim">规则全部放行</span>'}${it.llm_note ? `<div class="dim">${esc(it.llm_note)}</div>` : ''}</td>
      </tr>`).join('');
      box.innerHTML = `<div class="result-box">
        <div class="section-head">
          <h3>🛡️ 候选股排雷结果</h3>
          <span class="dim">共 ${res.total} 只 · 高危 ${res.high_count} / 中危 ${res.medium_count} / 低危 ${res.low_count}</span>
        </div>
        <div class="table-wrap"><table>
          <thead><tr><th>代码</th><th>名称</th><th>等级</th><th class="num">风险分</th><th>结论</th><th>命中详情</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
      </div>`;
      box.classList.remove('hidden');
    } catch (e) {
      showError(String(e.message || e));
    } finally {
      btn.disabled = false; btn.textContent = orig;
    }
  }

  async function runGenerateDrafts() {
    const btn = $('#ps-draft-btn');
    clearError();
    if (!$('#ps-draft-confirm').checked) {
      showError('请先勾选「确认生成人工挂单草稿」');
      return;
    }
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '生成中…';
    try {
      const res = await post('/api/write/pick-strategy/drafts', {
        confirm: true,
        client_id: clientId(btn),
        include_sell: true,
      });
      delete btn.dataset.cid;
      $('#ps-draft-confirm').checked = false;
      const r = res.result || {};
      const files = (r.draft_files || []).join(' · ');
      $('#ps-draft-hint').textContent =
        `已生成人工挂单草稿（dry_run=True）：新建 ${fmt(r.created, 0)} / 已有 ${fmt(r.duplicated, 0)}` +
        (files ? ` · 文件：${files}` : '');
    } catch (e) {
      showError(String(e.message || e));
    } finally {
      btn.disabled = false; btn.textContent = orig;
      if (ST.syncConfirmGates) ST.syncConfirmGates();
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
        profile: currentProfile(),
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

  function numOrNull(id) {
    const el = $(id);
    if (!el) return null;
    const raw = String(el.value || '').trim();
    return raw === '' ? null : Number(raw);
  }

  async function runBacktestSingle() {
    const btn = $('#ps-bt-run');
    clearError();
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '回测中…';
    if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = '正在重放历史 daily_picks…';
    try {
      const d = await post('/api/pick-strategy/backtest', {
        slot: $('#ps-bt-slot').value,
        require_full_match: $('#ps-bt-full').checked,
        max_gap_pct: numOrNull('#ps-bt-gap'),
        hold_days: Number(($('#ps-bt-hold') && $('#ps-bt-hold').value) || 1),
        stop_loss_pct: numOrNull('#ps-bt-sl'),
        take_profit_pct: numOrNull('#ps-bt-tp'),
        market_filter_ma: numOrNull('#ps-bt-ma'),
        bear_position_scale: Number(($('#ps-bt-bear') && $('#ps-bt-bear').value) || 0),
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
          ${card('过滤统计', `高开 ${fmt(d.skipped_gap, 0)} / 弱市 ${fmt(d.skipped_market, 0)}`, 'neutral',
            `费用 ${fmt((d.total_commission || 0) + (d.total_tax || 0))} 元`)}
        </div>
        <div class="result-box">
          <h3>回测每日权益</h3>
          <div id="ps-bt-chart" class="chart"></div>
        </div>`;
      renderEquityChart($('#ps-bt-chart'), days, d.initial_cash, '回测方案权益');
      if ($('#ps-bt-hint')) {
        $('#ps-bt-hint').textContent = `完成：共 ${days.length} 个交易批次、${d.trade_count || 0} 笔成交`;
      }
    } catch (e) {
      if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = '回测失败';
      showError(String(e.message || e));
    } finally {
      btn.disabled = false; btn.textContent = orig;
    }
  }

  async function runMultiCompare() {
    const btn = $('#ps-bt-compare');
    const out = $('#ps-compare-result');
    clearError();
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '对比中…';
    if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = '正在并行对比 4 套策略参数…';
    try {
      const comp = await post('/api/pick-strategy/compare', {
        slot: $('#ps-bt-slot').value,
        initial_cash: Number($('#ps-bt-cash').value || 100000),
      });
      const profiles = comp.profiles || [];
      const rows = profiles.map(p => `<tr>
        <td><strong>${esc(p.name)}</strong></td>
        <td class="num ${cls(p.total_return_pct)}">${signed(p.total_return_pct)}%</td>
        <td class="num down">${finite(p.max_drawdown_pct, 2)}%</td>
        <td class="num">${fmt(p.trade_count, 0)}</td>
        <td class="num">${finite(p.win_rate, 1)}%</td>
        <td class="num">${finite(p.profit_loss_ratio, 2)}</td>
        <td class="num">${fmt(p.skipped_gap, 0)}</td>
        <td class="num">${fmt(p.skipped_market, 0)}</td>
      </tr>`).join('');
      out.innerHTML = `<div class="result-box">
        <h3>📊 多方案收益曲线叠加对比（点击图例可单独显隐）</h3>
        <div id="ps-compare-chart" class="chart"></div>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>方案</th><th class="num">累计收益</th><th class="num">最大回撤</th>
          <th class="num">成交笔数</th><th class="num">胜率</th><th class="num">盈亏比</th>
          <th class="num">高开放弃</th><th class="num">弱市跳过</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>`;

      const chartEl = $('#ps-compare-chart');
      if (window.STCharts && typeof window.STCharts.renderMultiLine === 'function') {
        const seriesWithInit = (comp.series || []).map(s => ({
          name: s.name,
          points: [{ date: '初始', return_pct: 0, equity: Number($('#ps-bt-cash').value || 100000) }].concat(s.points || []),
        }));
        window.STCharts.renderMultiLine(chartEl, seriesWithInit, {
          valueField: 'return_pct',
          unit: '%',
          height: 240,
          label: '多策略收益率对比',
        });
      }
      if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = `对比完成：已生成 ${profiles.length} 套方案叠加曲线`;
    } catch (e) {
      if ($('#ps-bt-hint')) $('#ps-bt-hint').textContent = '对比失败';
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
  if ($('#ps-profile')) $('#ps-profile').addEventListener('change', loadPickStrategy);
  if ($('#ps-risk-btn')) $('#ps-risk-btn').addEventListener('click', runRiskCheck);
  if ($('#ps-draft-btn')) $('#ps-draft-btn').addEventListener('click', runGenerateDrafts);
  if ($('#ps-track-btn')) $('#ps-track-btn').addEventListener('click', runTrack);
  if ($('#ps-race-settle-btn')) $('#ps-race-settle-btn').addEventListener('click', runRaceSettle);
  if ($('#ps-race-table')) {
    $('#ps-race-table').addEventListener('click', e => {
      const btn = e.target && e.target.closest && e.target.closest('button[data-race-profile]');
      if (!btn) return;
      const sel = $('#ps-profile');
      if (sel) sel.value = btn.dataset.raceProfile;
      if (typeof ST.goSubtab === 'function') ST.goSubtab('strategy', 'detail');
      loadPickStrategy();
    });
  }
  if ($('#ps-bt-run')) $('#ps-bt-run').addEventListener('click', runBacktestSingle);
  if ($('#ps-bt-compare')) $('#ps-bt-compare').addEventListener('click', runMultiCompare);
  if ($('#ps-buy-table')) $('#ps-buy-table').addEventListener('click', handlePrefillClick);
  if ($('#ps-sell-table')) $('#ps-sell-table').addEventListener('click', handlePrefillClick);
})();
