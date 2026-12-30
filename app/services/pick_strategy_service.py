"""每日摘选策略：5/5 全命中组合回测 + 模拟盘跟踪

策略口径（A 股 T+1）：
    1. 信号：收盘版（pm 15:30）摘选中 matched_count == total_rules 的股票（默认 5/5）
    2. 买入：信号日的下一个交易日（T+1）开盘，等权分配；高开幅度 > max_gap_pct 放弃
    3. 卖出：T+2 开盘全部卖出（T+1 制度下 T+1 开盘买入最早只能 T+2 卖出）
    4. 费用：与回测/模拟盘共用 FeeModel（佣金最低 5 元 + 卖出印花税），按 100 股整手

backtest() 复用 daily_picks 记录 + K 线重放历史；track() 把已登记的摘选逐日结算到
data/pick_strategy_account.json，可重复运行且幂等。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd
from sqlalchemy import select

from app.config import get_config, get_data_dir
from app.db.database import session_scope
from app.domain.calendar import get_calendar
from app.domain.fees import FeeModel
from app.models.daily_pick import DailyPick
from app.services.daily_pick_service import normalize_slot
from app.services.market_service import MarketService

logger = logging.getLogger(__name__)

DEFAULT_PICK_STRATEGY = {
    "slot": "pm",
    "require_full_match": True,
    "max_gap_pct": 3.0,
    "initial_cash": 100000.0,
    "lot_size": 100,
    "settle_after": "15:00",
    "state_file": "pick_strategy_account.json",
}


class PickStrategyService:
    """5/5 全命中摘选的组合回测与模拟盘跟踪"""

    def __init__(self, config: Optional[dict] = None, scope=None, market=None,
                 calendar=None, fees: Optional[FeeModel] = None,
                 state_path: Optional[str] = None):
        cfg = dict(DEFAULT_PICK_STRATEGY)
        cfg.update(get_config().get("pick_strategy", {}) or {})
        cfg.update(config or {})
        self.cfg = cfg
        self.slot = normalize_slot(cfg.get("slot"))
        self.require_full_match = bool(cfg.get("require_full_match", True))
        gap = cfg.get("max_gap_pct")
        self.max_gap_pct = float(gap) if gap is not None else None
        self.initial_cash = float(cfg.get("initial_cash", 100000.0))
        self.lot_size = int(cfg.get("lot_size", 100))
        self.settle_after = str(cfg.get("settle_after") or "15:00")
        self._scope = scope
        self._market = market
        self._calendar = calendar
        self._fees = fees
        if state_path:
            self.state_path = Path(state_path)
        else:
            self.state_path = get_data_dir() / str(cfg.get("state_file"))

    @property
    def scope(self):
        return self._scope or session_scope

    @property
    def market(self):
        if self._market is None:
            self._market = MarketService()
        return self._market

    @property
    def calendar(self):
        if self._calendar is None:
            self._calendar = get_calendar()
        return self._calendar

    @property
    def fees(self):
        if self._fees is None:
            self._fees = FeeModel.from_config(get_config())
        return self._fees

    # ==================== 数据与过滤 ====================

    @staticmethod
    def _to_record(row: DailyPick) -> dict:
        return {
            "id": row.id,
            "pick_date": row.pick_date,
            "slot": row.slot or "pm",
            "status": row.status,
            "picks": json.loads(row.picks_json or "[]"),
        }

    def _load_records(self) -> list[dict]:
        with self.scope() as s:
            rows = s.execute(
                select(DailyPick)
                .where(DailyPick.slot == self.slot)
                .order_by(DailyPick.pick_date.asc())
            ).scalars().all()
            return [self._to_record(r) for r in rows]

    def eligible_picks(self, picks: list[dict]) -> list[dict]:
        """过滤出符合策略的摘选：默认只保留 matched_count == total_rules"""
        if not self.require_full_match:
            return list(picks)
        out = []
        for p in picks:
            matched = int(p.get("matched_count") or 0)
            total = int(p.get("total_rules") or 5)
            if total > 0 and matched >= total:
                out.append(p)
        return out

    def schedule(self, pick_date: str) -> tuple[str, str]:
        """信号日 → (T+1 买入日, T+2 卖出日)"""
        day = date.fromisoformat(pick_date)
        entry = self.calendar.next_trading_day(day + timedelta(days=1)).isoformat()
        exit_day = self.calendar.next_trading_day(
            date.fromisoformat(entry) + timedelta(days=1)
        ).isoformat()
        return entry, exit_day

    def _is_ready(self, exit_date: str) -> bool:
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if exit_date < today:
            return True
        if exit_date > today:
            return False
        return now.strftime("%H:%M") >= self.settle_after

    @staticmethod
    def _rows_by_date(df: Optional[pd.DataFrame]) -> dict:
        if df is None or df.empty or "date" not in df.columns:
            return {}
        out = {}
        for _, row in df.iterrows():
            try:
                day = pd.to_datetime(row["date"]).strftime("%Y-%m-%d")
            except (TypeError, ValueError):
                continue
            out[day] = row.to_dict()
        return out

    def _load_prices(self, code: str, pick_date: str, entry_date: str,
                     exit_date: str) -> Optional[dict]:
        """取同一 qfq 序列上的信号日收盘 / T+1 开盘 / T+2 开盘"""
        # 历史回测跨度超过 30 个交易日时，动态放大拉取根数，避免早期记录变成 kline_missing
        try:
            days_ago = max(0, (datetime.now().date() - date.fromisoformat(pick_date)).days)
        except ValueError:
            days_ago = 0
        count = max(30, min(2000, days_ago + 30))
        try:
            df = self.market.get_kline_df(
                code, period="day", count=count, adjust="qfq", min_date=exit_date
            )
        except Exception as e:
            logger.warning(f"策略行情获取失败 {code}: {e}")
            return None
        rows = self._rows_by_date(df)
        sig, ent, ext = rows.get(pick_date), rows.get(entry_date), rows.get(exit_date)
        if not sig or not ent or not ext:
            return None
        try:
            signal_close = float(sig.get("close") or 0)
            entry_open = float(ent.get("open") or 0)
            exit_open = float(ext.get("open") or 0)
        except (TypeError, ValueError):
            return None
        if signal_close <= 0 or entry_open <= 0 or exit_open <= 0:
            return None
        return {
            "signal_close": signal_close,
            "entry_open": entry_open,
            "exit_open": exit_open,
            "gap_pct": (entry_open / signal_close - 1) * 100,
        }

    # ==================== 撮合 ====================

    def _max_shares(self, budget: float, price: float) -> int:
        if budget <= 0 or price <= 0:
            return 0
        rate = self.fees.commission_rate
        shares = int(budget / (price * (1 + rate)) / self.lot_size) * self.lot_size
        while shares >= self.lot_size:
            gross = shares * price
            if gross + self.fees.commission(gross) <= budget:
                break
            shares -= self.lot_size
        return max(shares, 0)

    def _simulate_trades(self, picks: list[dict], cash: float) -> tuple[list[dict], float, int]:
        """对同一天可交易的 picks 等权买入（T+1 开盘）并全部卖出（T+2 开盘）"""
        if not picks or cash <= 0:
            return [], cash, 0
        budget = cash / len(picks)
        cash_left = cash
        trades = []
        skipped_lot = 0
        for p in picks:
            price = float(p["entry_open"])
            shares = self._max_shares(min(budget, cash_left), price)
            if shares < self.lot_size:
                skipped_lot += 1
                continue
            buy_gross = shares * price
            buy_fee = self.fees.commission(buy_gross)
            cost = buy_gross + buy_fee
            if cost > cash_left:
                skipped_lot += 1
                continue
            sell_gross = shares * float(p["exit_open"])
            sell_fee = self.fees.commission(sell_gross)
            tax = self.fees.tax(sell_gross, action="sell")
            proceeds = sell_gross - sell_fee - tax
            pnl = proceeds - cost
            cash_left += proceeds - cost
            trades.append({
                "pick_date": p["pick_date"],
                "entry_date": p["entry_date"],
                "exit_date": p["exit_date"],
                "code": p["code"],
                "name": p.get("name", ""),
                "matched_count": p.get("matched_count"),
                "total_rules": p.get("total_rules"),
                "signal_close": round(float(p["signal_close"]), 4),
                "entry_open": round(price, 4),
                "exit_open": round(float(p["exit_open"]), 4),
                "gap_pct": round(float(p["gap_pct"]), 2),
                "shares": shares,
                "cost": round(cost, 2),
                "proceeds": round(proceeds, 2),
                "pnl": round(pnl, 2),
                "return_pct": round(pnl / cost * 100, 2) if cost else 0.0,
                "buy_commission": round(buy_fee, 2),
                "sell_commission": round(sell_fee, 2),
                "tax": round(tax, 2),
            })
        return trades, cash_left, skipped_lot

    def _prepare_day(self, record: dict, picks: list[dict]) -> dict:
        """整理某条摘选记录的排期与可交易股票；缺失行情放入 missing"""
        entry_date, exit_date = self.schedule(record["pick_date"])
        out = {
            "pick_date": record["pick_date"],
            "slot": record["slot"],
            "entry_date": entry_date,
            "exit_date": exit_date,
            "picked": [],
            "missing": [],
        }
        for p in picks:
            code = p.get("code", "")
            prices = self._load_prices(code, record["pick_date"], entry_date, exit_date)
            if prices is None:
                out["missing"].append(code)
                continue
            out["picked"].append({
                "pick_date": record["pick_date"],
                "entry_date": entry_date,
                "exit_date": exit_date,
                "code": code,
                "name": p.get("name", ""),
                "matched_count": p.get("matched_count"),
                "total_rules": p.get("total_rules"),
                **prices,
            })
        return out

    # ==================== 回测 ====================

    def backtest(self) -> dict:
        """用 daily_picks 历史记录重放组合回测"""
        records = self._load_records()
        cash = self.initial_cash
        trades: list[dict] = []
        days: list[dict] = []
        pending: list[dict] = []
        skipped_gap_total = 0
        skipped_lot_total = 0

        for record in records:
            picks = self.eligible_picks(record.get("picks") or [])
            if not picks:
                continue
            entry_date, exit_date = self.schedule(record["pick_date"])
            if not self._is_ready(exit_date):
                pending.append({
                    "pick_date": record["pick_date"], "entry_date": entry_date,
                    "exit_date": exit_date, "count": len(picks), "reason": "exit_not_ready",
                })
                continue
            day = self._prepare_day(record, picks)
            if day["missing"]:
                pending.append({
                    "pick_date": record["pick_date"], "entry_date": entry_date,
                    "exit_date": exit_date, "count": len(picks), "reason": "kline_missing",
                })
                continue

            tradable = []
            skipped_gap = []
            for item in day["picked"]:
                if self.max_gap_pct is not None and item["gap_pct"] > self.max_gap_pct:
                    skipped_gap.append(item["code"])
                else:
                    tradable.append(item)

            equity_before = cash
            day_trades, cash, skipped_lot = self._simulate_trades(tradable, cash)
            trades.extend(day_trades)
            skipped_gap_total += len(skipped_gap)
            skipped_lot_total += skipped_lot
            pnl = sum(t["pnl"] for t in day_trades)
            days.append({
                "pick_date": record["pick_date"],
                "entry_date": entry_date,
                "exit_date": exit_date,
                "signal_count": len(picks),
                "traded_count": len(day_trades),
                "skipped_gap": skipped_gap,
                "skipped_lot": skipped_lot,
                "pnl": round(pnl, 2),
                "equity": round(cash, 2),
                "daily_return_pct": round(pnl / equity_before * 100, 2) if equity_before else 0.0,
            })

        summary = self._metrics(
            self.initial_cash, cash, trades, [d["equity"] for d in days]
        )
        summary.update({
            "config": {
                "slot": self.slot,
                "require_full_match": self.require_full_match,
                "max_gap_pct": self.max_gap_pct,
                "initial_cash": self.initial_cash,
                "entry": "T+1 open",
                "exit": "T+2 open",
            },
            "trades": trades,
            "days": days,
            "pending": pending,
            "skipped_gap": skipped_gap_total,
            "skipped_lot": skipped_lot_total,
        })
        return summary

    @staticmethod
    def _metrics(initial_cash: float, final_equity: float,
                 trades: list[dict], curve_points: list[float]) -> dict:
        curve = [initial_cash] + list(curve_points)
        peak = curve[0] if curve else initial_cash
        max_dd = 0.0
        for value in curve:
            peak = max(peak, value)
            if peak > 0:
                max_dd = min(max_dd, (value / peak - 1) * 100)
        wins = [t for t in trades if t["pnl"] > 0]
        losses = [t for t in trades if t["pnl"] <= 0]
        avg_win = sum(t["return_pct"] for t in wins) / len(wins) if wins else 0.0
        avg_loss = sum(t["return_pct"] for t in losses) / len(losses) if losses else 0.0
        return {
            "initial_cash": round(initial_cash, 2),
            "final_equity": round(final_equity, 2),
            "total_return_pct": round((final_equity / initial_cash - 1) * 100, 2) if initial_cash else 0.0,
            "max_drawdown_pct": round(max_dd, 2),
            "trade_count": len(trades),
            "win_count": len(wins),
            "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else 0.0,
            "avg_trade_return_pct": round(sum(t["return_pct"] for t in trades) / len(trades), 2) if trades else 0.0,
            "avg_profit_pct": round(avg_win, 2),
            "avg_loss_pct": round(avg_loss, 2),
            "profit_loss_ratio": round(avg_win / abs(avg_loss), 2) if avg_loss < 0 else 0.0,
            "total_commission": round(sum(t["buy_commission"] + t["sell_commission"] for t in trades), 2),
            "total_tax": round(sum(t["tax"] for t in trades), 2),
        }

    # ==================== 模拟盘跟踪 ====================

    def _new_state(self) -> dict:
        return {
            "initial_cash": self.initial_cash,
            "cash": self.initial_cash,
            "registered": [],
            "pending": [],
            "trades": [],
            "equity": [],
            "updated_at": "",
        }

    def _load_state(self) -> dict:
        if not self.state_path.exists():
            return self._new_state()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"策略模拟盘状态读取失败，使用空账户: {e}")
            return self._new_state()
        state = self._new_state()
        for key in state:
            if key in raw:
                state[key] = raw[key]
        return state

    def _save_state(self, state: dict) -> None:
        state["updated_at"] = datetime.now().isoformat(timespec="seconds")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def track(self, reset: bool = False, dry_run: bool = False, since: str = "") -> dict:
        """登记最新摘选并结算已到卖出日的信号（幂等，可重复运行）"""
        state = self._new_state() if reset else self._load_state()
        if reset and not dry_run:
            self.state_path.unlink(missing_ok=True)

        registered = set(state.get("registered") or [])
        new_registered = 0
        changed = reset
        for record in self._load_records():
            key = f"{record['pick_date']}:{record['slot']}"
            if key in registered:
                continue
            if since and record["pick_date"] < since:
                state["registered"].append(key)
                registered.add(key)
                changed = True
                continue
            picks = self.eligible_picks(record.get("picks") or [])
            if picks:
                entry_date, exit_date = self.schedule(record["pick_date"])
                state["pending"].append({
                    "pick_date": record["pick_date"],
                    "slot": record["slot"],
                    "entry_date": entry_date,
                    "exit_date": exit_date,
                    "picks": [{
                        "code": p.get("code", ""),
                        "name": p.get("name", ""),
                        "matched_count": p.get("matched_count"),
                        "total_rules": p.get("total_rules"),
                    } for p in picks],
                })
            state["registered"].append(key)
            registered.add(key)
            new_registered += 1
            changed = True

        new_trades: list[dict] = []
        settled_days: list[dict] = []
        remaining: list[dict] = []
        pending_sorted = sorted(
            state.get("pending") or [],
            key=lambda p: (p.get("exit_date", ""), p.get("entry_date", ""), p.get("pick_date", "")),
        )
        for item in pending_sorted:
            exit_date = item.get("exit_date", "")
            if not self._is_ready(exit_date):
                remaining.append(item)
                continue
            record = {
                "pick_date": item["pick_date"], "slot": item.get("slot", self.slot),
                "picks": item.get("picks") or [],
            }
            day = self._prepare_day(record, record["picks"])
            if day["missing"]:
                remaining.append(item)
                continue
            tradable = []
            skipped_gap = []
            for picked in day["picked"]:
                if self.max_gap_pct is not None and picked["gap_pct"] > self.max_gap_pct:
                    skipped_gap.append(picked["code"])
                else:
                    tradable.append(picked)
            equity_before = float(state["cash"])
            day_trades, cash_after, skipped_lot = self._simulate_trades(tradable, equity_before)
            state["cash"] = cash_after
            state["trades"].extend(day_trades)
            new_trades.extend(day_trades)
            pnl = sum(t["pnl"] for t in day_trades)
            state["equity"].append({
                "pick_date": item["pick_date"],
                "entry_date": item.get("entry_date", ""),
                "exit_date": exit_date,
                "equity": round(cash_after, 2),
                "pnl": round(pnl, 2),
                "traded_count": len(day_trades),
                "skipped_gap": skipped_gap,
                "skipped_lot": skipped_lot,
                "daily_return_pct": round(pnl / equity_before * 100, 2) if equity_before else 0.0,
            })
            settled_days.append(state["equity"][-1])
            changed = True
        state["pending"] = remaining
        if changed and not dry_run:
            self._save_state(state)

        metrics = self._metrics(
            float(state.get("initial_cash", self.initial_cash)),
            float(state.get("cash", self.initial_cash)),
            state.get("trades") or [],
            [e.get("equity", self.initial_cash) for e in (state.get("equity") or [])],
        )
        return {
            **metrics,
            "registered": len(state.get("registered") or []),
            "new_registered": new_registered,
            "pending": state.get("pending") or [],
            "pending_count": len(remaining),
            "new_trades": new_trades,
            "settled_days": settled_days,
            "state_path": str(self.state_path),
            "reset": reset,
            "dry_run": dry_run,
        }


def format_backtest_report(result: dict) -> str:
    cfg = result.get("config") or {}
    lines = [
        "## 5/5 全命中策略回测（T+1 开盘买 / T+2 开盘卖）",
        "",
        f"- 口径：时段 `{cfg.get('slot')}` · 全命中={cfg.get('require_full_match')} · "
        f"高开阈值 {cfg.get('max_gap_pct')}% · 初始资金 {cfg.get('initial_cash'):,.0f} 元",
        f"- 权益：{result['initial_cash']:,.2f} → {result['final_equity']:,.2f} 元"
        f"（**{result['total_return_pct']:+.2f}%**），最大回撤 {result['max_drawdown_pct']:.2f}%",
        f"- 交易：{result['trade_count']} 笔，胜率 {result['win_rate']:.1f}%，"
        f"平均盈亏 {result['avg_trade_return_pct']:+.2f}%，盈亏比 {result['profit_loss_ratio']:.2f}",
        f"- 过滤：高开放弃 {result['skipped_gap']} 笔，资金不足 1 手 {result['skipped_lot']} 笔，"
        f"费用 {result['total_commission']:,.2f} + 税 {result['total_tax']:,.2f}",
    ]
    if result.get("pending"):
        pending = result["pending"]
        lines.append(
            f"- 待结算 {len(pending)} 期："
            + "、".join(f"{p['pick_date']}({p['reason']})" for p in pending)
        )
    if result.get("days"):
        lines += ["", "| 信号日 | 买入日 | 卖出日 | 信号 | 成交 | 高开放弃 | 盈亏 | 权益 | 日收益 |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for d in result["days"]:
            skipped = ",".join(d.get("skipped_gap") or []) or "-"
            lines.append(
                f"| {d['pick_date']} | {d['entry_date']} | {d['exit_date']} | "
                f"{d['signal_count']} | {d['traded_count']} | {skipped} | "
                f"{d['pnl']:+,.2f} | {d['equity']:,.2f} | {d['daily_return_pct']:+.2f}% |"
            )
    if result.get("trades"):
        lines += ["", "| 信号日 | 代码 | 名称 | 信号收盘 | 买入开盘 | 卖出开盘 | 高开 | 股数 | 收益率 | 盈亏 |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for t in result["trades"]:
            lines.append(
                f"| {t['pick_date']} | `{t['code']}` | {t['name']} | {t['signal_close']:.2f} | "
                f"{t['entry_open']:.2f} | {t['exit_open']:.2f} | {t['gap_pct']:+.2f}% | "
                f"{t['shares']} | {t['return_pct']:+.2f}% | {t['pnl']:+,.2f} |"
            )
    lines += ["", "*技术面统计口径，不构成投资建议。*"]
    return "\n".join(lines)


def format_track_report(result: dict) -> str:
    lines = [
        "## 5/5 全命中策略 · 模拟盘跟踪",
        "",
        f"- 状态文件：`{result['state_path']}`",
        f"- 权益：{result['initial_cash']:,.2f} → {result['final_equity']:,.2f} 元"
        f"（**{result['total_return_pct']:+.2f}%**），最大回撤 {result['max_drawdown_pct']:.2f}%",
        f"- 交易：{result['trade_count']} 笔，胜率 {result['win_rate']:.1f}%，"
        f"平均盈亏 {result['avg_trade_return_pct']:+.2f}%，盈亏比 {result['profit_loss_ratio']:.2f}",
        f"- 登记 {result['registered']} 期（本次新增 {result['new_registered']}），"
        f"待结算 {result['pending_count']} 期",
    ]
    if result["pending"]:
        lines.append("- 待结算：" + "、".join(
            f"{p['pick_date']}→{p['exit_date']}" for p in result["pending"]
        ))
    if result["settled_days"]:
        lines += ["", "| 信号日 | 买入日 | 卖出日 | 成交 | 盈亏 | 权益 | 日收益 |",
                  "|---|---|---|---|---|---|---|"]
        for d in result["settled_days"]:
            lines.append(
                f"| {d['pick_date']} | {d['entry_date']} | {d['exit_date']} | "
                f"{d['traded_count']} | {d['pnl']:+,.2f} | {d['equity']:,.2f} | "
                f"{d['daily_return_pct']:+.2f}% |"
            )
    if result["new_trades"]:
        lines += ["", "| 信号日 | 代码 | 名称 | 买入 | 卖出 | 股数 | 收益率 | 盈亏 |",
                  "|---|---|---|---|---|---|---|---|"]
        for t in result["new_trades"]:
            lines.append(
                f"| {t['pick_date']} | `{t['code']}` | {t['name']} | {t['entry_open']:.2f} | "
                f"{t['exit_open']:.2f} | {t['shares']} | {t['return_pct']:+.2f}% | {t['pnl']:+,.2f} |"
            )
    lines += ["", "*技术面统计口径，不构成投资建议。*"]
    return "\n".join(lines)
