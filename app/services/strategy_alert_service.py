"""每日 9:00 策略操作提醒

根据「5/5 全命中 + T+1 开盘买 / T+2 开盘卖」策略生成当天操作清单：
    - 买入：上一交易日收盘版（pm）摘选中 5/5 全命中的股票，给出昨收与买入限价（昨收 ×1.03）
    - 卖出：再前一交易日信号、昨日开盘已买入（未触发高开过滤）的持仓，提示今日开盘卖出
             9:00 时今日开盘价尚未产生，给出昨收与集合竞价保成交挂单参考（跌停价）
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd
from sqlalchemy import select

from app.config import get_config
from app.db.database import session_scope
from app.domain.calendar import get_calendar
from app.models.daily_pick import DailyPick
from app.services.daily_pick_service import normalize_slot
from app.services.market_service import MarketService
from app.services.pick_strategy_service import PickStrategyService

logger = logging.getLogger(__name__)

DEFAULT_ALERT_CONFIG = {
    "slot": "pm",
    "max_gap_pct": 3.0,
    "initial_cash": 100000.0,
    "lot_size": 100,
    "sell_limit_pct": 10.0,
}

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class StrategyAlertService:
    """生成当日买卖操作清单"""

    def __init__(self, config: Optional[dict] = None, scope=None, market=None, calendar=None):
        cfg = dict(DEFAULT_ALERT_CONFIG)
        cfg.update(get_config().get("pick_strategy", {}) or {})
        cfg.update(config or {})
        self.cfg = cfg
        self.slot = normalize_slot(cfg.get("slot") or "pm")
        gap = cfg.get("max_gap_pct")
        self.max_gap_pct = float(gap) if gap is not None else None
        self.capital = float(cfg.get("initial_cash", 100000.0))
        self.lot_size = int(cfg.get("lot_size", 100))
        self.sell_limit_pct = float(cfg.get("sell_limit_pct", 10.0))
        self._scope = scope
        self._market = market
        self._calendar = calendar
        self.strategy = PickStrategyService(
            config=cfg, scope=scope, market=market, calendar=calendar
        )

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

    def _prev_trading_day(self, day: date) -> date:
        return self.calendar.previous_trading_day(day - timedelta(days=1))

    def _get_record(self, pick_date: str) -> Optional[dict]:
        with self.scope() as s:
            row = s.execute(
                select(DailyPick).where(
                    DailyPick.pick_date == pick_date,
                    DailyPick.slot == self.slot,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            return {
                "pick_date": row.pick_date,
                "slot": row.slot or self.slot,
                "picks": json.loads(row.picks_json or "[]"),
            }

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

    def _build_buy(self, prev_day: str, result: dict) -> None:
        record = self._get_record(prev_day)
        result["buy_signal_date"] = prev_day
        if record is None:
            result["notes"].append(
                f"未找到 {prev_day} 收盘摘选记录，今日无买入信号（请确认 15:30 摘选任务是否运行）"
            )
            return
        picks = self.strategy.eligible_picks(record["picks"])
        if not picks:
            result["notes"].append(f"{prev_day} 收盘摘选无 5/5 全命中，今日无买入信号")
            return
        for p in picks:
            try:
                close = float(p.get("price") or p.get("snapshot_price") or 0)
            except (TypeError, ValueError):
                close = 0.0
            if close <= 0:
                continue
            limit = round(close * (1 + self.max_gap_pct / 100), 2) if self.max_gap_pct is not None else None
            result["buy"].append({
                "code": p.get("code", ""),
                "name": p.get("name", ""),
                "signal_date": prev_day,
                "signal_close": round(close, 2),
                "buy_limit": limit,
                "matched_count": p.get("matched_count"),
                "total_rules": p.get("total_rules"),
            })
        n = len(result["buy"])
        if not n:
            return
        budget = self.capital / n
        for item in result["buy"]:
            price = item["buy_limit"] or item["signal_close"]
            item["ref_budget"] = round(budget, 2)
            item["ref_shares"] = int(budget / price / self.lot_size) * self.lot_size if price > 0 else 0

    def _build_sell(self, signal_day: str, entry_day: str, result: dict) -> None:
        result["sell_entry_date"] = entry_day
        result["sell_signal_date"] = signal_day
        record = self._get_record(signal_day)
        if record is None:
            result["notes"].append(f"未找到 {signal_day} 收盘摘选记录，今日无卖出持仓")
            return
        picks = self.strategy.eligible_picks(record["picks"])
        if not picks:
            return
        for p in picks:
            code = p.get("code", "")
            item = {
                "code": code,
                "name": p.get("name", ""),
                "signal_date": signal_day,
                "entry_date": entry_day,
                "unverified": False,
            }
            try:
                df = self.market.get_kline_df(
                    code, period="day", count=30, adjust="qfq", min_date=entry_day
                )
            except Exception as e:
                logger.warning(f"提醒行情获取失败 {code}: {e}")
                df = None
            rows = self._rows_by_date(df)
            sig, ent = rows.get(signal_day), rows.get(entry_day)
            if not sig or not ent:
                item["unverified"] = True
                result["sell"].append(item)
                continue
            try:
                sig_close = float(sig.get("close") or 0)
                entry_open = float(ent.get("open") or 0)
                prev_close = float(ent.get("close") or 0)
            except (TypeError, ValueError):
                item["unverified"] = True
                result["sell"].append(item)
                continue
            if sig_close <= 0 or entry_open <= 0:
                item["unverified"] = True
                result["sell"].append(item)
                continue
            gap = (entry_open / sig_close - 1) * 100
            if self.max_gap_pct is not None and gap > self.max_gap_pct:
                # 昨日开盘高开超限，按策略没有买入，不需要卖出
                continue
            item.update({
                "entry_open": round(entry_open, 2),
                "gap_pct": round(gap, 2),
                "prev_close": round(prev_close, 2) if prev_close > 0 else None,
                "sell_hint": round(prev_close * (1 - self.sell_limit_pct / 100), 2)
                if prev_close > 0 else None,
            })
            result["sell"].append(item)

    def build(self, now: Optional[datetime] = None, attach_high_forecast: bool = False) -> dict:
        """生成当日操作清单（默认取当前时间）

        Args:
            attach_high_forecast: 是否为今日买入候选附带 HighForecastService 目标高点/止损参考
        """
        now = now or datetime.now()
        today = now.date()
        result = {
            "date": today.isoformat(),
            "is_trading_day": self.calendar.is_trading_day(today),
            "capital": self.capital,
            "max_gap_pct": self.max_gap_pct,
            "buy_signal_date": "",
            "sell_signal_date": "",
            "sell_entry_date": "",
            "buy": [],
            "sell": [],
            "notes": [],
        }
        if not result["is_trading_day"]:
            return result
        prev_day = self._prev_trading_day(today)
        prev2_day = self._prev_trading_day(prev_day)
        self._build_buy(prev_day.isoformat(), result)
        self._build_sell(prev2_day.isoformat(), prev_day.isoformat(), result)
        if attach_high_forecast and result["buy"]:
            self._attach_high_forecast(result["buy"], now=now)
        return result

    def _attach_high_forecast(self, buy_items: list[dict], now: Optional[datetime] = None) -> None:
        """为买入候选附带统计目标高点与止损参考（纯辅助，失败不阻断清单）"""
        from app.services.high_forecast_service import HighForecastService

        hf = HighForecastService(market=self.market)
        for item in buy_items:
            try:
                fc = hf.forecast(item["code"], now=now)
                targets = fc.get("targets") or []
                t_map = {int(t.get("level") or 0): t.get("price") for t in targets}
                item["target_p50"] = t_map.get(50)
                item["target_p75"] = t_map.get(75)
                item["stop_loss_ref"] = (fc.get("reference") or {}).get("stop_loss")
            except Exception as e:
                logger.debug(f"附带目标高点参考失败 {item.get('code')}: {e}")

    def create_drafts_from_alert(
        self,
        alert: dict,
        *,
        order_service=None,
        include_sell: bool = True,
    ) -> dict:
        """把 9:00 操作清单桥接为 ManualBroker 人工挂单草稿（强制 dry_run=True，严禁自动实盘下单）"""
        from app.services.broker.manual import ManualBroker
        from app.services.order_service import OrderService

        if order_service is None:
            order_service = OrderService(broker=ManualBroker())

        bar_date = str(alert.get("date") or datetime.now().strftime("%Y-%m-%d")).replace("-", "")
        created = 0
        duplicated = 0
        orders_out: list[dict] = []
        domain_orders = []
        draft_files: list[str] = []

        for b in alert.get("buy") or []:
            qty = int(b.get("ref_shares") or 0)
            price = float(b.get("buy_limit") or b.get("signal_close") or 0)
            if qty < self.lot_size or price <= 0:
                continue
            order, is_new = order_service.create_order(
                code=b["code"],
                side="buy",
                price=round(price, 2),
                quantity=qty,
                strategy="pick_5of5",
                bar_date=bar_date,
                name=b.get("name", ""),
                note=f"5/5策略9:00买入草稿 信号日{b.get('signal_date', '')} 限价{price:.2f}",
            )
            created += int(is_new)
            duplicated += int(not is_new)
            sub_res = None
            if is_new or order.status.value == "created":
                # 强制 dry_run=True，只生成人工挂单草稿，绝不触碰真实券商
                sub_res = order_service.submit(order.client_order_id, confirmed=False, dry_run=True)
                raw = (sub_res or {}).get("raw") or {}
                for k in ("csv", "md", "file", "path"):
                    if raw.get(k) and str(raw[k]) not in draft_files:
                        draft_files.append(str(raw[k]))
            domain_orders.append(order)
            orders_out.append({
                "client_order_id": order.client_order_id,
                "side": "buy",
                "code": order.code,
                "name": order.name,
                "price": order.price,
                "quantity": order.quantity,
                "is_new": is_new,
                "status": (sub_res or {}).get("status", order.status.value),
                "dry_run": True,
            })

        if include_sell:
            for s in alert.get("sell") or []:
                price = float(s.get("sell_hint") or s.get("prev_close") or s.get("entry_open") or 0)
                if price <= 0:
                    continue
                qty = self.lot_size
                order, is_new = order_service.create_order(
                    code=s["code"],
                    side="sell",
                    price=round(price, 2),
                    quantity=qty,
                    strategy="pick_5of5",
                    bar_date=bar_date,
                    name=s.get("name", ""),
                    note=(
                        f"5/5策略T+2卖出草稿 信号日{s.get('signal_date', '')} "
                        "股数为参考1手，请按实际持仓调整后人工下单"
                    ),
                )
                created += int(is_new)
                duplicated += int(not is_new)
                sub_res = None
                if is_new or order.status.value == "created":
                    sub_res = order_service.submit(order.client_order_id, confirmed=False, dry_run=True)
                    raw = (sub_res or {}).get("raw") or {}
                    for k in ("csv", "md", "file", "path"):
                        if raw.get(k) and str(raw[k]) not in draft_files:
                            draft_files.append(str(raw[k]))
                domain_orders.append(order)
                orders_out.append({
                    "client_order_id": order.client_order_id,
                    "side": "sell",
                    "code": order.code,
                    "name": order.name,
                    "price": order.price,
                    "quantity": order.quantity,
                    "is_new": is_new,
                    "status": (sub_res or {}).get("status", order.status.value),
                    "dry_run": True,
                })

        if domain_orders and hasattr(order_service.broker, "render_draft"):
            try:
                rendered = order_service.broker.render_draft(domain_orders, stamp=bar_date) or {}
                for p in rendered.values():
                    if p and str(p) not in draft_files:
                        draft_files.append(str(p))
            except Exception as e:
                logger.warning(f"生成人工挂单草稿文件失败: {e}")

        return {
            "date": alert.get("date", ""),
            "dry_run": True,
            "broker": getattr(order_service.broker, "name", "manual"),
            "created": created,
            "duplicated": duplicated,
            "orders": orders_out,
            "draft_files": draft_files,
            "note": "仅生成人工核对挂单草稿（dry_run=True），不会自动向券商发单。",
        }


def build_alert_message(alert: dict) -> str:
    """渲染 Markdown 推送正文"""
    day = date.fromisoformat(alert["date"])
    weekday = WEEKDAYS[day.weekday()]
    lines = [f"## 📈 策略操作提醒 · {alert['date']}（{weekday}）", ""]
    if not alert.get("is_trading_day"):
        lines.append("今天不是交易日，无操作。")
        return "\n".join(lines)

    gap = alert.get("max_gap_pct")
    buy = alert.get("buy") or []
    lines += [f"### 🟢 今日买入（{alert.get('buy_signal_date')} 收盘 5/5 全命中）", ""]
    if buy:
        gap_text = f"+{gap:g}%" if gap is not None else "不限"
        lines += [
            f"共 {len(buy)} 只，按参考资金 {alert['capital']:,.0f} 元等分；"
            f"开盘价高于买入限价则放弃。",
            "",
            "| 代码 | 名称 | 昨收 | 买入限价(" + gap_text + ") | 参考股数 |",
            "|---|---|---|---|---|",
        ]
        for b in buy:
            limit = f"{b['buy_limit']:.2f}" if b.get("buy_limit") else "—"
            lines.append(
                f"| `{b['code']}` | {b['name']} | {b['signal_close']:.2f} | "
                f"**{limit}** | {b.get('ref_shares', 0)} |"
            )
        lines += [
            "",
            "买入方式：9:15-9:25 集合竞价挂限价买单（价格不超过买入限价），"
            "开盘价 ≤ 限价会成交，开盘价 > 限价自动放弃，不追高。",
        ]
    else:
        lines.append("今日无买入信号。")

    lines += ["", "### 🔴 今日卖出（T+2 开盘卖出）", ""]
    sell = alert.get("sell") or []
    if sell:
        lines += [
            f"以下按策略信号推导（{alert.get('sell_entry_date') or '昨日'} 开盘满足买入条件），"
            "不读取软件内持仓；若你昨日未买入或已卖出，请忽略对应股票。",
            "",
            "| 代码 | 名称 | 昨日买入价 | 昨收 | 今日卖出价 |",
            "|---|---|---|---|---|",
        ]
        for s in sell:
            if s.get("unverified"):
                cell = "行情缺失，核对持仓后开盘卖出"
                entry_text, close_text = "—", "—"
            else:
                cell = f"开盘价卖出（挂单参考 {s['sell_hint']:.2f}）" if s.get("sell_hint") else "开盘价卖出"
                entry_text = f"{s['entry_open']:.2f}" if s.get("entry_open") else "—"
                close_text = f"{s['prev_close']:.2f}" if s.get("prev_close") else "—"
            lines.append(
                f"| `{s['code']}` | {s['name']} | {entry_text} | {close_text} | **{cell}** |"
            )
        lines += [
            "",
            "卖出方式：卖出价即今日 9:25 集合竞价开盘价（9:00 时尚未产生）；"
            "9:15-9:25 以跌停价挂卖单可按开盘价成交，或 9:25 开盘后立即按开盘价卖出。",
        ]
    else:
        lines.append("今日无卖出操作。")

    notes = alert.get("notes") or []
    if notes:
        lines += [""] + [f"> 提示：{n}" for n in notes]
    lines += ["", "*技术面统计口径，不构成投资建议。*"]
    return "\n".join(lines)
