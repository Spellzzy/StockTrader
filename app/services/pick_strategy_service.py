"""每日摘选策略：5/5 全命中组合回测 + 多参数对比 + 模拟盘跟踪 + 实盘偏差复盘

策略口径（A 股 T+1）：
    1. 信号：收盘版（pm 15:30）摘选中 matched_count == total_rules 的股票（默认 5/5）
    2. 买入：信号日的下一个交易日（T+1）开盘，等权分配；高开幅度 > max_gap_pct 放弃
    3. 大盘过滤（可选）：信号日基准指数收盘 < MA(market_filter_ma) 时按 bear_position_scale 缩仓/空仓
    4. 卖出：默认 T+2 开盘全部卖出；支持配置 hold_days（持仓交易日数，如 T+3/T+4）及
       止损/止盈（stop_loss_pct / take_profit_pct，严格遵守 A 股 T+1，自 T+2 起日内触发）
    5. 费用：与回测/模拟盘共用 FeeModel（佣金最低 5 元 + 卖出印花税），按 100 股整手

backtest() 复用 daily_picks 记录 + K 线重放历史；
compare_profiles() 一键对比多组参数并输出可叠加净值曲线；
track() 把已登记的摘选逐日结算到 data/pick_strategy_account[_<profile>].json（幂等）；
reconcile_real_trades() 对比模拟盘与 trades 表真实成交，统计捕获率与滑点偏差。
"""

from __future__ import annotations

import json
import logging
import re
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
from app.models.stock import normalize_stock_code
from app.models.trade import Trade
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
    "hold_days": 1,
    "stop_loss_pct": None,
    "take_profit_pct": None,
    "market_filter_ma": None,
    "benchmark_code": "sh000001",
    "bear_position_scale": 0.0,
    "profile": "default",
}

DEFAULT_COMPARE_PRESETS = [
    {
        "name": "基准 T+2 开盘卖 (高开≤3%)",
        "slot": "pm",
        "require_full_match": True,
        "max_gap_pct": 3.0,
        "hold_days": 1,
    },
    {
        "name": "持仓 T+3 开盘卖",
        "slot": "pm",
        "require_full_match": True,
        "max_gap_pct": 3.0,
        "hold_days": 2,
    },
    {
        "name": "T+3 + 止损5%/止盈8%",
        "slot": "pm",
        "require_full_match": True,
        "max_gap_pct": 3.0,
        "hold_days": 2,
        "stop_loss_pct": 5.0,
        "take_profit_pct": 8.0,
    },
    {
        "name": "大盘 MA20 过滤 (弱市空仓)",
        "slot": "pm",
        "require_full_match": True,
        "max_gap_pct": 3.0,
        "hold_days": 1,
        "market_filter_ma": 20,
        "bear_position_scale": 0.0,
    },
]


DEFAULT_RACE_PROFILES = [
    {
        "profile": "default",
        "label": "基准 T+2 开盘卖",
        "slot": "pm",
        "require_full_match": True,
        "max_gap_pct": 3.0,
        "hold_days": 1,
    },
    {
        "profile": "ma20",
        "label": "大盘 MA20 过滤 (弱市空仓)",
        "slot": "pm",
        "require_full_match": True,
        "max_gap_pct": 3.0,
        "hold_days": 1,
        "market_filter_ma": 20,
        "bear_position_scale": 0.0,
    },
    {
        "profile": "t3_sl5",
        "label": "持仓 T+3 + 止损5%/止盈8%",
        "slot": "pm",
        "require_full_match": True,
        "max_gap_pct": 3.0,
        "hold_days": 2,
        "stop_loss_pct": 5.0,
        "take_profit_pct": 8.0,
    },
]


def _sanitize_profile(name: Optional[str]) -> str:
    raw = str(name or "default").strip().lower()
    if not raw or raw == "default":
        return "default"
    clean = re.sub(r"[^a-z0-9_-]", "_", raw)[:32]
    return clean or "default"


class _CachedMarketProxy:
    """多方案对比时复用单次拉取的 K 线 DataFrame，避免重复子进程请求"""

    def __init__(self, inner):
        self._inner = inner
        self._kline_cache: dict[tuple, Optional[pd.DataFrame]] = {}

    def get_kline_df(self, code: str, period: str = "day", count: int = 120,
                     adjust: str = "qfq", min_date: Optional[str] = None):
        key = (code, period, adjust)
        cached = self._kline_cache.get(key)
        if cached is not None and len(cached) >= min(count, 10):
            return cached
        df = self._inner.get_kline_df(
            code, period=period, count=count, adjust=adjust, min_date=min_date
        )
        self._kline_cache[key] = df
        return df

    def __getattr__(self, item):
        return getattr(self._inner, item)


class PickStrategyService:
    """5/5 全命中摘选的组合回测、多方案对比、模拟盘跟踪与实盘复盘"""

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
        self.hold_days = max(1, int(cfg.get("hold_days") or 1))

        sl = cfg.get("stop_loss_pct")
        self.stop_loss_pct = float(sl) if sl is not None and float(sl) > 0 else None
        tp = cfg.get("take_profit_pct")
        self.take_profit_pct = float(tp) if tp is not None and float(tp) > 0 else None

        ma = cfg.get("market_filter_ma")
        self.market_filter_ma = int(ma) if ma is not None and int(ma) > 0 else None
        self.benchmark_code = str(cfg.get("benchmark_code") or "sh000001").strip()
        scale = cfg.get("bear_position_scale", 0.0)
        self.bear_position_scale = max(0.0, min(1.0, float(scale if scale is not None else 0.0)))
        self.profile = _sanitize_profile(cfg.get("profile"))

        self._scope = scope
        self._market = market
        self._calendar = calendar
        self._fees = fees
        self._bench_ma_cache: Optional[dict[str, tuple[float, float]]] = None

        if state_path:
            self.state_path = Path(state_path)
        elif self.profile != "default":
            self.state_path = get_data_dir() / f"pick_strategy_account_{self.profile}.json"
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
        """信号日 → (T+1 买入日, T+(1+hold_days) 卖出日)"""
        day = date.fromisoformat(pick_date)
        entry = self.calendar.next_trading_day(day + timedelta(days=1))
        cur = entry
        for _ in range(self.hold_days):
            cur = self.calendar.next_trading_day(cur + timedelta(days=1))
        return entry.isoformat(), cur.isoformat()

    def _holding_dates(self, entry_date: str, exit_date: str) -> list[str]:
        """返回自 T+2 起至 exit_date（含）的所有交易日列表（遵守 A 股 T+1）"""
        cur = self.calendar.next_trading_day(date.fromisoformat(entry_date) + timedelta(days=1))
        end = date.fromisoformat(exit_date)
        out: list[str] = []
        while cur <= end:
            out.append(cur.isoformat())
            cur = self.calendar.next_trading_day(cur + timedelta(days=1))
        return out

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

    def _load_benchmark_ma(self) -> dict[str, tuple[float, float]]:
        if self._bench_ma_cache is not None:
            return self._bench_ma_cache
        cache: dict[str, tuple[float, float]] = {}
        if not self.market_filter_ma:
            self._bench_ma_cache = cache
            return cache
        try:
            df = self.market.get_kline_df(
                self.benchmark_code, period="day", count=max(300, self.market_filter_ma + 120), adjust="qfq"
            )
            if df is not None and not df.empty and "date" in df.columns and "close" in df.columns:
                df = df.copy()
                df["close"] = pd.to_numeric(df["close"], errors="coerce")
                df["ma"] = df["close"].rolling(self.market_filter_ma, min_periods=self.market_filter_ma).mean()
                for _, row in df.iterrows():
                    if pd.isna(row["close"]) or pd.isna(row["ma"]):
                        continue
                    try:
                        d = pd.to_datetime(row["date"]).strftime("%Y-%m-%d")
                    except (TypeError, ValueError):
                        continue
                    cache[d] = (float(row["close"]), float(row["ma"]))
        except Exception as e:
            logger.warning(f"大盘均线过滤数据获取失败 ({self.benchmark_code}): {e}")
        self._bench_ma_cache = cache
        return cache

    def _market_scale(self, pick_date: str) -> tuple[float, Optional[dict]]:
        """返回 (仓位缩放系数, 大盘状态信息)；未启用过滤器时返回 (1.0, None)"""
        if not self.market_filter_ma:
            return 1.0, None
        bench = self._load_benchmark_ma()
        pair = bench.get(pick_date)
        if not pair:
            return 1.0, {"regime": "unknown", "ma_period": self.market_filter_ma}
        close_val, ma_val = pair
        if close_val < ma_val:
            return self.bear_position_scale, {
                "regime": "bear",
                "ma_period": self.market_filter_ma,
                "bench_close": round(close_val, 2),
                "bench_ma": round(ma_val, 2),
            }
        return 1.0, {
            "regime": "bull",
            "ma_period": self.market_filter_ma,
            "bench_close": round(close_val, 2),
            "bench_ma": round(ma_val, 2),
        }

    def _load_prices(self, code: str, pick_date: str, entry_date: str,
                     exit_date: str) -> Optional[dict]:
        """取同一 qfq 序列上的信号日收盘 / T+1 开盘 / 实际卖出价与卖出原因"""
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

        actual_exit_date = exit_date
        actual_exit_price = exit_open
        exit_reason = "open_exit"

        # 启用止损或止盈时，自 T+2 起逐日检查（严格遵守 A 股 T+1，绝不在买入当日卖出）
        if self.stop_loss_pct is not None or self.take_profit_pct is not None:
            sl_price = entry_open * (1 - self.stop_loss_pct / 100) if self.stop_loss_pct is not None else None
            tp_price = entry_open * (1 + self.take_profit_pct / 100) if self.take_profit_pct is not None else None
            triggered = False
            for d in self._holding_dates(entry_date, exit_date):
                bar = rows.get(d)
                if not bar:
                    continue
                b_open = float(bar.get("open") or 0)
                b_low = float(bar.get("low") or b_open or 0)
                b_high = float(bar.get("high") or b_open or 0)
                if b_open <= 0:
                    continue
                # 1. 开盘直接跳空越过止损/止盈线，按开盘价成交
                if sl_price is not None and b_open <= sl_price:
                    actual_exit_date, actual_exit_price, exit_reason = d, b_open, "stop_loss"
                    triggered = True
                    break
                if tp_price is not None and b_open >= tp_price:
                    actual_exit_date, actual_exit_price, exit_reason = d, b_open, "take_profit"
                    triggered = True
                    break
                # 2. 日内触及止损（保守优先于止盈）
                if sl_price is not None and b_low > 0 and b_low <= sl_price:
                    actual_exit_date, actual_exit_price, exit_reason = d, sl_price, "stop_loss"
                    triggered = True
                    break
                if tp_price is not None and b_high > 0 and b_high >= tp_price:
                    actual_exit_date, actual_exit_price, exit_reason = d, tp_price, "take_profit"
                    triggered = True
                    break
            if not triggered:
                ext_close = float(ext.get("close") or 0)
                actual_exit_date = exit_date
                actual_exit_price = ext_close if ext_close > 0 else exit_open
                exit_reason = "time_exit"

        return {
            "signal_close": signal_close,
            "entry_open": entry_open,
            "exit_open": actual_exit_price,
            "actual_exit_date": actual_exit_date,
            "exit_reason": exit_reason,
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

    def _simulate_trades(
        self, picks: list[dict], cash: float, position_scale: float = 1.0
    ) -> tuple[list[dict], float, int]:
        """对同一天可交易的 picks 等权买入（T+1 开盘）并卖出"""
        if not picks or cash <= 0 or position_scale <= 0:
            return [], cash, 0
        deploy_cash = cash * min(1.0, max(0.0, position_scale))
        budget = deploy_cash / len(picks)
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
                "exit_date": p.get("actual_exit_date") or p["exit_date"],
                "scheduled_exit_date": p["exit_date"],
                "exit_reason": p.get("exit_reason") or "open_exit",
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
        skipped_market_total = 0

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

            scale, market_info = self._market_scale(record["pick_date"])
            if scale <= 0:
                skipped_market_total += len(picks)
                days.append({
                    "pick_date": record["pick_date"],
                    "entry_date": entry_date,
                    "exit_date": exit_date,
                    "signal_count": len(picks),
                    "traded_count": 0,
                    "skipped_gap": [],
                    "skipped_lot": 0,
                    "skipped_market": True,
                    "market_regime": (market_info or {}).get("regime", "bear"),
                    "pnl": 0.0,
                    "equity": round(cash, 2),
                    "daily_return_pct": 0.0,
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
            day_trades, cash, skipped_lot = self._simulate_trades(tradable, cash, position_scale=scale)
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
                "skipped_market": False,
                "market_regime": (market_info or {}).get("regime", "bull") if market_info else "none",
                "pnl": round(pnl, 2),
                "equity": round(cash, 2),
                "daily_return_pct": round(pnl / equity_before * 100, 2) if equity_before else 0.0,
            })

        exit_reasons = {}
        for t in trades:
            r = t.get("exit_reason") or "open_exit"
            exit_reasons[r] = exit_reasons.get(r, 0) + 1

        summary = self._metrics(
            self.initial_cash, cash, trades, [d["equity"] for d in days]
        )
        exit_label = f"T+{1 + self.hold_days} " + (
            "SL/TP/close" if (self.stop_loss_pct or self.take_profit_pct) else "open"
        )
        summary.update({
            "config": {
                "slot": self.slot,
                "require_full_match": self.require_full_match,
                "max_gap_pct": self.max_gap_pct,
                "initial_cash": self.initial_cash,
                "hold_days": self.hold_days,
                "stop_loss_pct": self.stop_loss_pct,
                "take_profit_pct": self.take_profit_pct,
                "market_filter_ma": self.market_filter_ma,
                "bear_position_scale": self.bear_position_scale,
                "benchmark_code": self.benchmark_code,
                "profile": self.profile,
                "entry": "T+1 open",
                "exit": exit_label,
            },
            "trades": trades,
            "days": days,
            "pending": pending,
            "skipped_gap": skipped_gap_total,
            "skipped_lot": skipped_lot_total,
            "skipped_market": skipped_market_total,
            "exit_reasons": exit_reasons,
        })
        return summary

    def compare_profiles(self, profiles: Optional[list[dict]] = None) -> dict:
        """一键对比多组策略参数，共用缓存行情输出指标表与叠加净值曲线"""
        specs = profiles if profiles else list(DEFAULT_COMPARE_PRESETS)
        shared_market = _CachedMarketProxy(self.market)
        results = []
        series = []

        for idx, spec in enumerate(specs, 1):
            label = str(spec.get("name") or f"方案 {idx}")
            cfg = dict(self.cfg)
            cfg.update({k: v for k, v in spec.items() if k != "name"})
            sub = PickStrategyService(
                config=cfg,
                scope=self.scope,
                market=shared_market,
                calendar=self.calendar,
                fees=self.fees,
            )
            bt = sub.backtest()
            results.append({
                "name": label,
                "config": bt["config"],
                "initial_cash": bt["initial_cash"],
                "final_equity": bt["final_equity"],
                "total_return_pct": bt["total_return_pct"],
                "max_drawdown_pct": bt["max_drawdown_pct"],
                "trade_count": bt["trade_count"],
                "win_rate": bt["win_rate"],
                "avg_trade_return_pct": bt["avg_trade_return_pct"],
                "profit_loss_ratio": bt["profit_loss_ratio"],
                "skipped_gap": bt["skipped_gap"],
                "skipped_market": bt["skipped_market"],
                "exit_reasons": bt["exit_reasons"],
            })
            base_cash = bt["initial_cash"] or 100000.0
            pts = [
                {
                    "date": d["exit_date"],
                    "equity": d["equity"],
                    "return_pct": round((d["equity"] / base_cash - 1) * 100, 2),
                }
                for d in bt.get("days") or []
            ]
            series.append({"name": label, "points": pts})

        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "profiles": results,
            "series": series,
        }

    # ==================== 实盘 vs 模拟盘执行偏差复盘 ====================

    def reconcile_real_trades(self, window_days: int = 1) -> dict:
        """对比策略模拟盘成交与数据库 trades 表真实记录，量化捕获率与滑点偏差"""
        state = self._load_state()
        sim_trades = list(state.get("trades") or [])

        with self.scope() as s:
            real_rows = s.execute(select(Trade).order_by(Trade.trade_time.asc())).scalars().all()
            real_trades = [
                {
                    "id": r.id,
                    "code": normalize_stock_code(r.stock_code),
                    "action": str(r.action or "").lower(),
                    "price": float(r.price or 0),
                    "quantity": int(r.quantity or 0),
                    "date": r.trade_time.date() if r.trade_time else None,
                    "date_str": r.trade_time.strftime("%Y-%m-%d") if r.trade_time else "",
                }
                for r in real_rows
            ]

        used_buy_ids: set[int] = set()
        used_sell_ids: set[int] = set()
        rows = []
        entry_slips: list[float] = []
        exit_slips: list[float] = []
        real_returns: list[float] = []
        sim_returns: list[float] = []
        matched_buy_cnt = 0
        matched_full_cnt = 0

        for st in sim_trades:
            code = normalize_stock_code(st.get("code") or "")
            ent_d = date.fromisoformat(st["entry_date"])
            ext_d = date.fromisoformat(st["exit_date"])
            sim_entry = float(st.get("entry_open") or 0)
            sim_exit = float(st.get("exit_open") or 0)
            sim_ret = float(st.get("return_pct") or 0)
            sim_returns.append(sim_ret)

            rb = next(
                (
                    rt for rt in real_trades
                    if rt["id"] not in used_buy_ids
                    and rt["action"] == "buy"
                    and rt["code"] == code
                    and rt["date"] is not None
                    and abs((rt["date"] - ent_d).days) <= window_days
                ),
                None,
            )
            if rb:
                used_buy_ids.add(rb["id"])
                matched_buy_cnt += 1

            rs = next(
                (
                    rt for rt in real_trades
                    if rt["id"] not in used_sell_ids
                    and rt["action"] == "sell"
                    and rt["code"] == code
                    and rt["date"] is not None
                    and abs((rt["date"] - ext_d).days) <= window_days
                ),
                None,
            )
            if rs:
                used_sell_ids.add(rs["id"])

            ent_slip = round((rb["price"] / sim_entry - 1) * 100, 2) if (rb and sim_entry > 0) else None
            ext_slip = round((rs["price"] / sim_exit - 1) * 100, 2) if (rs and sim_exit > 0) else None
            if ent_slip is not None:
                entry_slips.append(ent_slip)
            if ext_slip is not None:
                exit_slips.append(ext_slip)

            real_ret = None
            ret_delta = None
            if rb and rs and rb["price"] > 0:
                matched_full_cnt += 1
                real_ret = round((rs["price"] / rb["price"] - 1) * 100, 2)
                real_returns.append(real_ret)
                ret_delta = round(real_ret - sim_ret, 2)
                status = "matched"
            elif rb:
                status = "buy_only"
            else:
                status = "missed"

            rows.append({
                "pick_date": st.get("pick_date", ""),
                "entry_date": st.get("entry_date", ""),
                "exit_date": st.get("exit_date", ""),
                "code": code,
                "name": st.get("name", ""),
                "sim_entry": round(sim_entry, 2),
                "real_entry": round(rb["price"], 2) if rb else None,
                "entry_slippage_pct": ent_slip,
                "sim_exit": round(sim_exit, 2),
                "real_exit": round(rs["price"], 2) if rs else None,
                "exit_slippage_pct": ext_slip,
                "sim_return_pct": round(sim_ret, 2),
                "real_return_pct": real_ret,
                "return_delta_pct": ret_delta,
                "status": status,
            })

        total = len(sim_trades)
        return {
            "profile": self.profile,
            "window_days": window_days,
            "sim_count": total,
            "matched_buy_count": matched_buy_cnt,
            "matched_full_count": matched_full_cnt,
            "capture_rate_pct": round(matched_buy_cnt / total * 100, 1) if total else 0.0,
            "avg_entry_slippage_pct": round(sum(entry_slips) / len(entry_slips), 2) if entry_slips else None,
            "avg_exit_slippage_pct": round(sum(exit_slips) / len(exit_slips), 2) if exit_slips else None,
            "sim_avg_return_pct": round(sum(sim_returns) / len(sim_returns), 2) if sim_returns else 0.0,
            "real_avg_return_pct": round(sum(real_returns) / len(real_returns), 2) if real_returns else None,
            "rows": list(reversed(rows))[:100],
        }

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
            "profile": self.profile,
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
            scale, _ = self._market_scale(item["pick_date"])
            if scale <= 0:
                state["equity"].append({
                    "pick_date": item["pick_date"],
                    "entry_date": item.get("entry_date", ""),
                    "exit_date": exit_date,
                    "equity": round(float(state["cash"]), 2),
                    "pnl": 0.0,
                    "traded_count": 0,
                    "skipped_gap": [],
                    "skipped_lot": 0,
                    "skipped_market": True,
                    "daily_return_pct": 0.0,
                })
                settled_days.append(state["equity"][-1])
                changed = True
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
            day_trades, cash_after, skipped_lot = self._simulate_trades(
                tradable, equity_before, position_scale=scale
            )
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
                "skipped_market": False,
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
            "profile": self.profile,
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


def get_race_profiles(config: Optional[dict] = None) -> list[dict]:
    """返回参与每日 A/B 赛马的策略档位配置列表"""
    ps_cfg = config if config is not None else (get_config().get("pick_strategy") or {})
    custom = ps_cfg.get("race_profiles")
    if isinstance(custom, list) and custom:
        out = []
        for idx, item in enumerate(custom, 1):
            if not isinstance(item, dict):
                continue
            prof = _sanitize_profile(item.get("profile") or f"p{idx}")
            row = dict(item)
            row["profile"] = prof
            row["label"] = str(item.get("label") or prof)
            out.append(row)
        if out:
            return out
    return [dict(x) for x in DEFAULT_RACE_PROFILES]


def track_race_profiles(
    profiles: Optional[list[dict]] = None,
    *,
    scope=None,
    market=None,
    calendar=None,
    fees: Optional[FeeModel] = None,
    dry_run: bool = False,
    reset: bool = False,
    since: str = "",
) -> dict:
    """每日收盘后并行结算全部 A/B 赛马档位（共享 K 线缓存，幂等）"""
    specs = profiles if profiles else get_race_profiles()
    shared_market = _CachedMarketProxy(market or MarketService())
    items = []
    series = []
    total_new_trades = 0
    total_settled_days = 0

    for spec in specs:
        prof = _sanitize_profile(spec.get("profile"))
        label = str(spec.get("label") or prof)
        cfg = {k: v for k, v in spec.items() if k != "label"}
        cfg["profile"] = prof
        svc = PickStrategyService(
            config=cfg, scope=scope, market=shared_market, calendar=calendar, fees=fees
        )
        res = svc.track(reset=reset, dry_run=dry_run, since=since)
        state = svc._load_state()
        eq_rows = state.get("equity") or []
        base_cash = float(res.get("initial_cash") or svc.initial_cash or 100000.0)
        total_new_trades += len(res.get("new_trades") or [])
        total_settled_days += len(res.get("settled_days") or [])

        items.append({
            "profile": prof,
            "label": label,
            "state_exists": svc.state_path.exists(),
            "updated_at": state.get("updated_at") or "",
            "initial_cash": res["initial_cash"],
            "final_equity": res["final_equity"],
            "total_return_pct": res["total_return_pct"],
            "max_drawdown_pct": res["max_drawdown_pct"],
            "trade_count": res["trade_count"],
            "win_rate": res["win_rate"],
            "profit_loss_ratio": res["profit_loss_ratio"],
            "pending_count": res["pending_count"],
            "new_trades_count": len(res.get("new_trades") or []),
            "settled_days_count": len(res.get("settled_days") or []),
            "config": {
                "hold_days": svc.hold_days,
                "max_gap_pct": svc.max_gap_pct,
                "stop_loss_pct": svc.stop_loss_pct,
                "take_profit_pct": svc.take_profit_pct,
                "market_filter_ma": svc.market_filter_ma,
                "bear_position_scale": svc.bear_position_scale,
            },
        })
        pts = [
            {
                "date": e.get("exit_date") or e.get("pick_date") or "",
                "equity": e.get("equity"),
                "return_pct": round((float(e["equity"]) / base_cash - 1) * 100, 2)
                if e.get("equity") is not None and base_cash > 0 else 0.0,
            }
            for e in eq_rows
        ]
        series.append({"profile": prof, "name": label, "points": pts})

    items.sort(key=lambda x: (-x["total_return_pct"], -x["win_rate"]))
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "new_trades_total": total_new_trades,
        "settled_days_total": total_settled_days,
        "leaderboard": items,
        "series": series,
    }


def load_race_summary(profiles: Optional[list[dict]] = None) -> dict:
    """只读读取全部 A/B 赛马档位的状态文件与叠加曲线（零网络请求，页面秒开）"""
    specs = profiles if profiles else get_race_profiles()
    items = []
    series = []

    for spec in specs:
        prof = _sanitize_profile(spec.get("profile"))
        label = str(spec.get("label") or prof)
        cfg = {k: v for k, v in spec.items() if k != "label"}
        cfg["profile"] = prof
        svc = PickStrategyService(config=cfg)
        exists = svc.state_path.exists()
        state = svc._load_state()
        trades = state.get("trades") or []
        eq_rows = state.get("equity") or []
        init_cash = float(state.get("initial_cash", svc.initial_cash))
        metrics = svc._metrics(
            init_cash,
            float(state.get("cash", svc.initial_cash)),
            trades,
            [float(e.get("equity", init_cash)) for e in eq_rows],
        )
        items.append({
            "profile": prof,
            "label": label,
            "state_exists": exists,
            "updated_at": state.get("updated_at") or "",
            **metrics,
            "registered_count": len(state.get("registered") or []),
            "pending_count": len(state.get("pending") or []),
            "config": {
                "hold_days": svc.hold_days,
                "max_gap_pct": svc.max_gap_pct,
                "stop_loss_pct": svc.stop_loss_pct,
                "take_profit_pct": svc.take_profit_pct,
                "market_filter_ma": svc.market_filter_ma,
                "bear_position_scale": svc.bear_position_scale,
            },
        })
        pts = [
            {
                "date": e.get("exit_date") or e.get("pick_date") or "",
                "equity": e.get("equity"),
                "return_pct": round((float(e["equity"]) / init_cash - 1) * 100, 2)
                if e.get("equity") is not None and init_cash > 0 else 0.0,
            }
            for e in eq_rows
        ]
        series.append({"profile": prof, "name": label, "points": pts})

    items.sort(key=lambda x: (-x["total_return_pct"], -x["win_rate"]))
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "leaderboard": items,
        "series": series,
    }


def format_race_report(race: dict) -> str:
    """渲染多档策略 A/B 赛马排行 Markdown"""
    rows = race.get("leaderboard") or []
    lines = ["### 🏁 5/5 策略多档 A/B 赛马榜", ""]
    if not rows:
        lines.append("暂无赛马档位数据。")
        return "\n".join(lines)
    lines += [
        "| 排名 | 档位 | 策略口径 | 最新权益 | 累计收益 | 最大回撤 | 胜率 | 成交 | 待结算 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for rank, r in enumerate(rows, 1):
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, str(rank))
        lines.append(
            f"| {medal} | `{r['profile']}` | {r['label']} | "
            f"{r['final_equity']:,.2f} | **{r['total_return_pct']:+.2f}%** | "
            f"{r['max_drawdown_pct']:.2f}% | {r['win_rate']:.1f}% | "
            f"{r['trade_count']} | {r.get('pending_count', 0)} |"
        )
    return "\n".join(lines)


def list_profiles() -> list[dict]:
    """列出本地配置及已存在的策略模拟盘配置档"""
    root = get_data_dir()
    seen: set[str] = set()
    out: list[dict] = []
    for spec in get_race_profiles():
        prof = _sanitize_profile(spec.get("profile"))
        fname = (
            str(DEFAULT_PICK_STRATEGY["state_file"])
            if prof == "default"
            else f"pick_strategy_account_{prof}.json"
        )
        seen.add(prof)
        out.append({"profile": prof, "label": spec.get("label", prof), "file": fname})
    for p in sorted(root.glob("pick_strategy_account_*.json")):
        suffix = p.stem.replace("pick_strategy_account_", "", 1)
        if suffix and suffix not in seen:
            seen.add(suffix)
            out.append({"profile": suffix, "label": suffix, "file": p.name})
    return out


def format_backtest_report(result: dict) -> str:
    cfg = result.get("config") or {}
    extra = [f"持仓 {cfg.get('hold_days', 1)} 日"]
    if cfg.get("stop_loss_pct"):
        extra.append(f"止损 -{cfg['stop_loss_pct']:g}%")
    if cfg.get("take_profit_pct"):
        extra.append(f"止盈 +{cfg['take_profit_pct']:g}%")
    if cfg.get("market_filter_ma"):
        extra.append(f"大盘 MA{cfg['market_filter_ma']} 过滤")
    lines = [
        f"## 5/5 全命中策略回测（{cfg.get('entry', 'T+1 open')} / {cfg.get('exit', 'T+2 open')}）",
        "",
        f"- 口径：时段 `{cfg.get('slot')}` · 全命中={cfg.get('require_full_match')} · "
        f"高开阈值 {cfg.get('max_gap_pct')}% · {' · '.join(extra)} · 初始资金 {cfg.get('initial_cash'):,.0f} 元",
        f"- 权益：{result['initial_cash']:,.2f} → {result['final_equity']:,.2f} 元"
        f"（**{result['total_return_pct']:+.2f}%**），最大回撤 {result['max_drawdown_pct']:.2f}%",
        f"- 交易：{result['trade_count']} 笔，胜率 {result['win_rate']:.1f}%，"
        f"平均盈亏 {result['avg_trade_return_pct']:+.2f}%，盈亏比 {result['profit_loss_ratio']:.2f}",
        f"- 过滤：高开放弃 {result['skipped_gap']} 笔，大盘弱市跳过 {result.get('skipped_market', 0)} 笔，"
        f"资金不足 1 手 {result['skipped_lot']} 笔，"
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
            skipped = "弱市空仓" if d.get("skipped_market") else (",".join(d.get("skipped_gap") or []) or "-")
            lines.append(
                f"| {d['pick_date']} | {d['entry_date']} | {d['exit_date']} | "
                f"{d['signal_count']} | {d['traded_count']} | {skipped} | "
                f"{d['pnl']:+,.2f} | {d['equity']:,.2f} | {d['daily_return_pct']:+.2f}% |"
            )
    if result.get("trades"):
        lines += ["", "| 信号日 | 代码 | 名称 | 信号收盘 | 买入开盘 | 卖出价 | 退出 | 高开 | 股数 | 收益率 | 盈亏 |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for t in result["trades"]:
            lines.append(
                f"| {t['pick_date']} | `{t['code']}` | {t['name']} | {t['signal_close']:.2f} | "
                f"{t['entry_open']:.2f} | {t['exit_open']:.2f} | {t.get('exit_reason', 'open_exit')} | "
                f"{t['gap_pct']:+.2f}% | {t['shares']} | {t['return_pct']:+.2f}% | {t['pnl']:+,.2f} |"
            )
    lines += ["", "*技术面统计口径，不构成投资建议。*"]
    return "\n".join(lines)


def format_track_report(result: dict) -> str:
    lines = [
        f"## 5/5 全命中策略 · 模拟盘跟踪（档位: {result.get('profile', 'default')}）",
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
