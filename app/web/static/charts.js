/* 零 CDN 交互式 SVG 图表模块（离线本机可用）
   暴露 window.STCharts：
     - renderCandlestick(container, rows, opts): OHLC 蜡烛图 + MA5/10/20 + 成交量 + 窗口缩放 + 十字光标提示
     - renderMultiLine(container, seriesList, opts): 多策略叠加净值/收益曲线 + 图例开关 + 十字光标对比
   包在 IIFE 中，避免污染经典脚本共享词法作用域。 */

(() => {
  const PALETTE = [
    '#4f8ef7', '#e5484d', '#30a46c', '#f5a623', '#a78bfa', '#06b6d4',
  ];

  function escHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function fmtNum(v, digits = 2) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '-';
    return n.toLocaleString('zh-CN', {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function fmtVol(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) return '-';
    if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿';
    if (n >= 1e4) return (n / 1e4).toFixed(1) + '万';
    return String(Math.round(n));
  }

  function calcMA(closes, period) {
    const out = new Array(closes.length).fill(null);
    let sum = 0;
    for (let i = 0; i < closes.length; i++) {
      sum += closes[i];
      if (i >= period) sum -= closes[i - period];
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }

  function bindSvgHover(svg, count, padL, plotW, onIndex, onLeave) {
    if (!svg || typeof svg.addEventListener !== 'function' || count < 1) return;
    svg.addEventListener('mousemove', (e) => {
      if (typeof svg.getBoundingClientRect !== 'function') return;
      const rect = svg.getBoundingClientRect();
      if (!rect || !rect.width) return;
      const vb = (svg.getAttribute && svg.getAttribute('viewBox')) || '0 0 820 300';
      const vbW = Number(vb.split(/\s+/)[2]) || 820;
      const mx = ((e.clientX - rect.left) / rect.width) * vbW;
      const ratio = Math.max(0, Math.min(1, (mx - padL) / Math.max(1, plotW)));
      const idx = Math.max(0, Math.min(count - 1, Math.round(ratio * Math.max(0, count - 1))));
      onIndex(idx, e.clientX - rect.left, e.clientY - rect.top, rect.width);
    });
    svg.addEventListener('mouseleave', () => {
      if (onLeave) onLeave();
    });
  }

  /* ==================== 1. 交互式蜡烛图 + MA + 成交量 ==================== */
  function renderCandlestick(container, allRows, opts = {}) {
    if (!container) return;
    const clean = (allRows || [])
      .filter(r => r && Number.isFinite(Number(r.close)))
      .map(r => {
        const close = Number(r.close);
        const open = Number.isFinite(Number(r.open)) ? Number(r.open) : close;
        const high = Number.isFinite(Number(r.high)) ? Number(r.high) : Math.max(open, close);
        const low = Number.isFinite(Number(r.low)) ? Number(r.low) : Math.min(open, close);
        const volume = Number.isFinite(Number(r.volume)) ? Number(r.volume) : 0;
        return { date: String(r.date || ''), open, high, low, close, volume };
      });

    if (clean.length < 2) {
      container.innerHTML = '<span class="dim">K 线数据不足</span>';
      return;
    }

    const closesAll = clean.map(r => r.close);
    const ma5All = calcMA(closesAll, 5);
    const ma10All = calcMA(closesAll, 10);
    const ma20All = calcMA(closesAll, 20);

    let winSize = Number(opts.initialWindow || (clean.length > 90 ? 90 : clean.length));

    function draw() {
      const start = winSize > 0 && winSize < clean.length ? clean.length - winSize : 0;
      const rows = clean.slice(start);
      const ma5 = ma5All.slice(start);
      const ma10 = ma10All.slice(start);
      const ma20 = ma20All.slice(start);

      const W = 820, H = 300;
      const padL = 14, padR = 62, padT = 16;
      const priceH = 192, volGap = 14, volTop = padT + priceH + volGap, volH = 56;
      const plotW = W - padL - padR;

      let pMin = Infinity, pMax = -Infinity, vMax = 1;
      for (let i = 0; i < rows.length; i++) {
        pMin = Math.min(pMin, rows[i].low);
        pMax = Math.max(pMax, rows[i].high);
        if (ma5[i] !== null) { pMin = Math.min(pMin, ma5[i]); pMax = Math.max(pMax, ma5[i]); }
        if (ma10[i] !== null) { pMin = Math.min(pMin, ma10[i]); pMax = Math.max(pMax, ma10[i]); }
        if (ma20[i] !== null) { pMin = Math.min(pMin, ma20[i]); pMax = Math.max(pMax, ma20[i]); }
        if (rows[i].volume > vMax) vMax = rows[i].volume;
      }
      const pMargin = ((pMax - pMin) || 1) * 0.06;
      pMin -= pMargin; pMax += pMargin;
      const pSpan = (pMax - pMin) || 1;

      const step = plotW / rows.length;
      const bodyW = Math.max(1.5, Math.min(10, step * 0.68));
      const xOf = (i) => padL + (i + 0.5) * step;
      const yPrice = (v) => padT + priceH - ((v - pMin) / pSpan) * priceH;

      // 价格网格线与右轴刻度
      const grids = [];
      for (let g = 0; g <= 4; g++) {
        const y = padT + (priceH * g) / 4;
        const val = pMax - (pSpan * g) / 4;
        grids.push(
          `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" ` +
          `stroke="currentColor" stroke-opacity="0.09" stroke-dasharray="3 3"/>` +
          `<text x="${W - padR + 6}" y="${(y + 4).toFixed(1)}" fill="#8b95a5" font-size="10">${fmtNum(val)}</text>`
        );
      }

      // 蜡烛 + 成交量柱
      const candles = [];
      const vols = [];
      for (let i = 0; i < rows.length; i++) {
        const r = rows[i];
        const up = r.close >= r.open;
        const color = up ? '#e5484d' : '#30a46c';
        const cx = xOf(i);
        const yH = yPrice(r.high), yL = yPrice(r.low);
        const yO = yPrice(r.open), yC = yPrice(r.close);
        const top = Math.min(yO, yC);
        const bh = Math.max(1.2, Math.abs(yC - yO));
        candles.push(
          `<line x1="${cx.toFixed(1)}" y1="${yH.toFixed(1)}" x2="${cx.toFixed(1)}" y2="${yL.toFixed(1)}" stroke="${color}" stroke-width="1"/>` +
          `<rect x="${(cx - bodyW / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${bodyW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${color}"/>`
        );
        const vh = (r.volume / vMax) * volH;
        const vy = volTop + volH - vh;
        vols.push(
          `<rect x="${(cx - bodyW / 2).toFixed(1)}" y="${vy.toFixed(1)}" width="${bodyW.toFixed(1)}" height="${Math.max(0.8, vh).toFixed(1)}" fill="${color}" fill-opacity="0.48"/>`
        );
      }

      const maPath = (arr, color) => {
        const segs = [];
        for (let i = 0; i < arr.length; i++) {
          if (arr[i] === null) continue;
          segs.push(`${segs.length ? 'L' : 'M'}${xOf(i).toFixed(1)},${yPrice(arr[i]).toFixed(1)}`);
        }
        return segs.length > 1
          ? `<path d="${segs.join(' ')}" fill="none" stroke="${color}" stroke-width="1.35" opacity="0.92"/>`
          : '';
      };

      // X 轴首/中/尾日期
      const tickIdxs = [0, Math.floor(rows.length / 2), rows.length - 1];
      const dateLabels = tickIdxs.map((idx, pos) => {
        const anchor = pos === 0 ? 'start' : (pos === 2 ? 'end' : 'middle');
        return `<text x="${xOf(idx).toFixed(1)}" y="${H - 4}" fill="#8b95a5" font-size="10" text-anchor="${anchor}">${escHtml(rows[idx].date)}</text>`;
      }).join('');

      const winButtons = [30, 60, 120, 0].map(n => {
        const label = n === 0 ? `全部(${clean.length})` : `${n}日`;
        const active = (n === 0 && start === 0 && (winSize === 0 || winSize >= clean.length)) ||
          (n > 0 && winSize === n);
        return `<button type="button" class="btn ghost st-zoom-btn${active ? ' active' : ''}" data-win="${n}">${label}</button>`;
      }).join('');

      const last = rows[rows.length - 1];
      const prevClose = rows.length >= 2 ? rows[rows.length - 2].close : last.open;
      const lastChg = prevClose > 0 ? ((last.close / prevClose - 1) * 100) : 0;

      container.innerHTML = `<div class="st-chart-wrap">
        <div class="st-chart-head">
          <div class="st-chart-title">
            <strong>${escHtml(opts.code || 'K 线')}</strong>
            <span class="${lastChg >= 0 ? 'up' : 'down'}">${fmtNum(last.close)} (${lastChg >= 0 ? '+' : ''}${lastChg.toFixed(2)}%)</span>
            <span class="st-ma-legend">
              <i style="background:#f5a623"></i>MA5
              <i style="background:#4f8ef7"></i>MA10
              <i style="background:#a78bfa"></i>MA20
            </span>
          </div>
          <div class="st-chart-zoom">${winButtons}</div>
        </div>
        <div class="st-chart-stage">
          <svg class="st-chart-svg" viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="交互式 K 线图">
            ${grids.join('')}
            <line x1="${padL}" y1="${volTop - 4}" x2="${W - padR}" y2="${volTop - 4}" stroke="currentColor" stroke-opacity="0.12"/>
            ${candles.join('')}
            ${maPath(ma5, '#f5a623')}
            ${maPath(ma10, '#4f8ef7')}
            ${maPath(ma20, '#a78bfa')}
            ${vols.join('')}
            ${dateLabels}
            <line class="st-cross-x" x1="0" y1="${padT}" x2="0" y2="${volTop + volH}" stroke="#94a3b8" stroke-dasharray="3 3" visibility="hidden"/>
            <line class="st-cross-y" x1="${padL}" y1="0" x2="${W - padR}" y2="0" stroke="#94a3b8" stroke-dasharray="3 3" visibility="hidden"/>
          </svg>
          <div class="st-chart-tip hidden"></div>
        </div>
      </div>`;

      // 绑定缩放按钮
      const zoomBtns = container.querySelectorAll ? container.querySelectorAll('.st-zoom-btn') : [];
      zoomBtns.forEach(btn => {
        btn.addEventListener('click', () => {
          winSize = Number(btn.dataset.win || 0);
          draw();
        });
      });

      // 绑定十字光标悬浮
      const svg = container.querySelector && container.querySelector('.st-chart-svg');
      const tip = container.querySelector && container.querySelector('.st-chart-tip');
      const crossX = svg && svg.querySelector && svg.querySelector('.st-cross-x');
      const crossY = svg && svg.querySelector && svg.querySelector('.st-cross-y');

      bindSvgHover(svg, rows.length, padL, plotW, (idx, px, py, rectW) => {
        const r = rows[idx];
        const prev = idx > 0 ? rows[idx - 1].close : r.open;
        const chg = prev > 0 ? ((r.close / prev - 1) * 100) : 0;
        const cx = xOf(idx).toFixed(1);
        const cy = yPrice(r.close).toFixed(1);
        if (crossX && crossX.setAttribute) {
          crossX.setAttribute('x1', cx); crossX.setAttribute('x2', cx);
          crossX.setAttribute('visibility', 'visible');
        }
        if (crossY && crossY.setAttribute) {
          crossY.setAttribute('y1', cy); crossY.setAttribute('y2', cy);
          crossY.setAttribute('visibility', 'visible');
        }
        if (tip) {
          tip.innerHTML = `<div class="st-tip-date">${escHtml(r.date)}</div>
            <div>开 ${fmtNum(r.open)} · 高 ${fmtNum(r.high)} · 低 ${fmtNum(r.low)} · 收 <b>${fmtNum(r.close)}</b>
              <span class="${chg >= 0 ? 'up' : 'down'}">(${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%)</span></div>
            <div>量 ${fmtVol(r.volume)} · MA5 ${ma5[idx] !== null ? fmtNum(ma5[idx]) : '-'} · MA20 ${ma20[idx] !== null ? fmtNum(ma20[idx]) : '-'}</div>`;
          tip.classList.remove('hidden');
          const onRight = px < rectW * 0.58;
          tip.style.left = onRight ? (px + 14) + 'px' : 'auto';
          tip.style.right = onRight ? 'auto' : (rectW - px + 14) + 'px';
          tip.style.top = Math.max(6, Math.min(py - 10, 180)) + 'px';
        }
      }, () => {
        if (crossX && crossX.setAttribute) crossX.setAttribute('visibility', 'hidden');
        if (crossY && crossY.setAttribute) crossY.setAttribute('visibility', 'hidden');
        if (tip) tip.classList.add('hidden');
      });
    }

    draw();
  }

  /* ==================== 2. 多策略叠加净值/收益曲线 ==================== */
  function renderMultiLine(container, rawSeries, opts = {}) {
    if (!container) return;
    const series = (rawSeries || [])
      .filter(s => s && Array.isArray(s.points) && s.points.length >= 1)
      .map((s, idx) => ({
        name: String(s.name || `曲线 ${idx + 1}`),
        color: s.color || PALETTE[idx % PALETTE.length],
        points: s.points.map(p => ({
          date: String(p.date || p.exit_date || p.pick_date || ''),
          value: Number(
            opts.valueField && p[opts.valueField] !== undefined
              ? p[opts.valueField]
              : (p.return_pct !== undefined ? p.return_pct : p.equity)
          ),
          equity: Number.isFinite(Number(p.equity)) ? Number(p.equity) : null,
          return_pct: Number.isFinite(Number(p.return_pct)) ? Number(p.return_pct) : null,
        })).filter(p => Number.isFinite(p.value)),
        visible: true,
      }))
      .filter(s => s.points.length >= 2);

    if (!series.length) {
      container.innerHTML = `<span class="dim">${escHtml(opts.emptyText || '暂无足够结算点绘制曲线')}</span>`;
      return;
    }

    const isPct = opts.unit === '%' || opts.valueField === 'return_pct';
    const suffix = isPct ? '%' : (opts.unit || '');

    // 统一日期轴：把「初始」基准点固定排在最左侧，避免 Unicode 排序把它放到末尾
    const dateSet = new Set();
    series.forEach(s => s.points.forEach((p, idx) => dateSet.add(p.date || `#${idx}`)));
    const dates = Array.from(dateSet).sort((a, b) => {
      if (a === '初始') return -1;
      if (b === '初始') return 1;
      return a.localeCompare(b);
    });

    function draw() {
      const active = series.filter(s => s.visible);
      const W = 780, H = Number(opts.height || 230);
      const padL = 16, padR = 66, padT = 16, padB = 26;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;

      let vMin = Infinity, vMax = -Infinity;
      active.forEach(s => s.points.forEach(p => {
        if (p.value < vMin) vMin = p.value;
        if (p.value > vMax) vMax = p.value;
      }));
      if (isPct) {
        vMin = Math.min(vMin, 0);
        vMax = Math.max(vMax, 0);
      }
      if (!Number.isFinite(vMin) || !Number.isFinite(vMax)) { vMin = 0; vMax = 1; }
      const margin = ((vMax - vMin) || 1) * 0.08;
      vMin -= margin; vMax += margin;
      const span = (vMax - vMin) || 1;

      const xOf = (idx) => padL + (dates.length > 1 ? (idx / (dates.length - 1)) * plotW : plotW / 2);
      const yOf = (v) => padT + plotH - ((v - vMin) / span) * plotH;

      const grids = [];
      for (let g = 0; g <= 4; g++) {
        const y = padT + (plotH * g) / 4;
        const val = vMax - (span * g) / 4;
        grids.push(
          `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" ` +
          `stroke="currentColor" stroke-opacity="0.09" stroke-dasharray="3 3"/>` +
          `<text x="${W - padR + 6}" y="${(y + 4).toFixed(1)}" fill="#8b95a5" font-size="10">${fmtNum(val)}${escHtml(suffix)}</text>`
        );
      }

      let zeroLine = '';
      if (isPct && vMin < 0 && vMax > 0) {
        const zy = yOf(0).toFixed(1);
        zeroLine = `<line x1="${padL}" y1="${zy}" x2="${W - padR}" y2="${zy}" stroke="#94a3b8" stroke-opacity="0.45" stroke-dasharray="4 3"/>`;
      }

      // 构建每条曲线的对齐值数组
      const aligned = series.map(s => {
        const byDate = new Map();
        s.points.forEach((p, idx) => byDate.set(p.date || `#${idx}`, p));
        let last = null;
        return dates.map(d => {
          if (byDate.has(d)) last = byDate.get(d);
          return last;
        });
      });

      const paths = series.map((s, si) => {
        if (!s.visible) return '';
        const pts = [];
        aligned[si].forEach((p, di) => {
          if (!p) return;
          pts.push(`${pts.length ? 'L' : 'M'}${xOf(di).toFixed(1)},${yOf(p.value).toFixed(1)}`);
        });
        return pts.length > 1
          ? `<path d="${pts.join(' ')}" fill="none" stroke="${s.color}" stroke-width="2.1"/>`
          : '';
      }).join('');

      const tickIdxs = [0, Math.floor(dates.length / 2), dates.length - 1];
      const dateLabels = tickIdxs.map((idx, pos) => {
        const anchor = pos === 0 ? 'start' : (pos === 2 ? 'end' : 'middle');
        return `<text x="${xOf(idx).toFixed(1)}" y="${H - 6}" fill="#8b95a5" font-size="10" text-anchor="${anchor}">${escHtml(dates[idx])}</text>`;
      }).join('');

      const legend = series.map((s, idx) => {
        const last = s.points[s.points.length - 1];
        const vTxt = isPct ? `${last.value >= 0 ? '+' : ''}${last.value.toFixed(2)}%` : fmtNum(last.value);
        return `<button type="button" class="st-legend-item${s.visible ? '' : ' off'}" data-si="${idx}">
          <i style="background:${s.color}"></i><span>${escHtml(s.name)}</span><b>${vTxt}</b>
        </button>`;
      }).join('');

      container.innerHTML = `<div class="st-chart-wrap">
        <div class="st-legend">${legend}</div>
        <div class="st-chart-stage">
          <svg class="st-chart-svg" viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="${escHtml(opts.label || '多曲线对比图')}">
            ${grids.join('')}
            ${zeroLine}
            ${paths}
            ${dateLabels}
            <line class="st-cross-x" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="#94a3b8" stroke-dasharray="3 3" visibility="hidden"/>
          </svg>
          <div class="st-chart-tip hidden"></div>
        </div>
      </div>`;

      const legBtns = container.querySelectorAll ? container.querySelectorAll('.st-legend-item') : [];
      legBtns.forEach(btn => {
        btn.addEventListener('click', () => {
          const i = Number(btn.dataset.si);
          if (Number.isInteger(i) && series[i]) {
            series[i].visible = !series[i].visible;
            draw();
          }
        });
      });

      const svg = container.querySelector && container.querySelector('.st-chart-svg');
      const tip = container.querySelector && container.querySelector('.st-chart-tip');
      const crossX = svg && svg.querySelector && svg.querySelector('.st-cross-x');

      bindSvgHover(svg, dates.length, padL, plotW, (idx, px, py, rectW) => {
        const cx = xOf(idx).toFixed(1);
        if (crossX && crossX.setAttribute) {
          crossX.setAttribute('x1', cx); crossX.setAttribute('x2', cx);
          crossX.setAttribute('visibility', 'visible');
        }
        if (tip) {
          const rowsHtml = series.map((s, si) => {
            if (!s.visible) return '';
            const pt = aligned[si][idx];
            if (!pt) return '';
            const vTxt = isPct
              ? `${pt.value >= 0 ? '+' : ''}${pt.value.toFixed(2)}%`
              : fmtNum(pt.value) + (suffix ? ' ' + escHtml(suffix) : '');
            return `<div><i class="st-dot" style="background:${s.color}"></i>${escHtml(s.name)}：<b>${vTxt}</b></div>`;
          }).join('');
          tip.innerHTML = `<div class="st-tip-date">${escHtml(dates[idx])}</div>${rowsHtml}`;
          tip.classList.remove('hidden');
          const onRight = px < rectW * 0.58;
          tip.style.left = onRight ? (px + 14) + 'px' : 'auto';
          tip.style.right = onRight ? 'auto' : (rectW - px + 14) + 'px';
          tip.style.top = Math.max(6, Math.min(py - 10, 140)) + 'px';
        }
      }, () => {
        if (crossX && crossX.setAttribute) crossX.setAttribute('visibility', 'hidden');
        if (tip) tip.classList.add('hidden');
      });
    }

    draw();
  }

  window.STCharts = { renderCandlestick, renderMultiLine };
})();
