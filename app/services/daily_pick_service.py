"""每日全 A 摘选 Top5 + 次日表现复盘（午盘 am / 收盘 pm 两个时段）

复用 MarketScanService 的预筛与条件评估，不重写因子逻辑：
    pick()           → 剔除科创板/创业板 → 条件命中排序 → 记录 Top5 快照
    review_pending() → 用交易日历找各自的下一个交易日 → 取当日/次日 K 线 → 回填表现

价格口径：
    am（11:30）基准锁定摘选时点的实时快照价，给「当日收盘 / 次日开盘 / 次日收盘」三段涨跌，
       绝不能用当日 K 线收盘覆盖半日快照价；
    pm（15:30）基准取摘选日收盘价（qfq K 线），给次日开盘 / 次日收盘涨跌。
「次日收盘」要等复盘日收盘后才能定稿，11:30 的运行不会把盘中价误当成收盘价。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
from sqlalchemy import select

from app.config import get_config
from app.db.database import session_scope
from app.domain.calendar import get_calendar
from app.models.daily_pick import DailyPick
from app.services.market_scan_service import MarketScanService
from app.services.market_service import MarketService

logger = logging.getLogger(__name__)

SLOTS = ("am", "pm")
SLOT_LABELS = {"am": "午盘 11:30", "pm": "收盘 15:30"}
SLOT_SHORT = {"am": "午盘", "pm": "收盘"}

DEFAULT_DAILY_PICK = {
    "top_n": 5,
    "exclude_star": True,
    "exclude_gem": True,
    "pool": "all_a",
    "candidate_limit": 600,
    "slot": "pm",
    "review_after": "15:00",
}


def normalize_slot(value) -> str:
    """时段统一为 am / pm"""
    slot = str(value or "pm").strip().lower()
    if slot not in SLOTS:
        raise ValueError(f"slot 只能是 am/pm，实际 {value!r}")
    return slot


def slot_label(value, short: bool = False) -> str:
    return (SLOT_SHORT if short else SLOT_LABELS)[normalize_slot(value)]


def _price_text(value) -> str:
    return f"{value:.2f}" if isinstance(value, (int, float)) else "—"


def _pct_text(value, missing: str = "—") -> str:
    return f"{value:+.2f}%" if isinstance(value, (int, float)) else missing


def build_pick_report(record: dict) -> str:
    """当次 Top5 摘选片段（标题带时段，am 展示快照价）"""
    picks = record.get("picks") or []
    slot = normalize_slot(record.get("slot"))
    is_am = slot == "am"
    lines = [
        f"## 🔎 今日全 A 摘选 Top {len(picks)} · "
        f"{record.get('pick_date', '')} {SLOT_LABELS[slot]}",
        "",
        f"股票池 {record.get('universe_count', 0)} 只 → 跳过科创 "
        f"{record.get('star_excluded', 0)} / 创业板 {record.get('gem_excluded', 0)}"
        f" → 预筛 {record.get('candidate_count', 0)} → 命中 {record.get('hit_count', 0)} 只",
        "",
    ]
    if not picks:
        lines.append("今日没有满足条件的股票。")
    else:
        for i, p in enumerate(picks, 1):
            reasons = "、".join(str(r[0]) for r in (p.get("matched") or [])[:3])
            price = p.get("snapshot_price") if is_am else None
            price = price or p.get("price") or "-"
            label = "快照" if is_am else "收盘"
            lines.append(
                f"{i}. {p.get('name', '')} (`{p.get('code', '')}`) "
                f"· {label} {price} · 命中 {p.get('matched_count', 0)}"
                f"/{p.get('total_rules', 0)}"
                + (f" · {reasons}" if reasons else "")
            )
    return "\n".join(lines)


def build_review_report(record: dict) -> str:
    """次日表现复盘片段；am 版比 pm 多「当日收盘」一段"""
    review = record.get("review") or {}
    items = review.get("items") or []
    slot = normalize_slot(record.get("slot"))
    is_am = slot == "am"
    lines = [
        f"## 📈 上一期表现复盘 · 摘选 {record.get('pick_date', '')} "
        f"{SLOT_LABELS[slot]} → {record.get('review_date', '') or '待复盘'}",
        "",
    ]
    if not items:
        lines.append("暂无可用行情，待下次运行重试。")
        return "\n".join(lines)

    summary = review.get("summary") or {}
    head = []
    if is_am:
        head.append(f"平均当日收盘 **{summary.get('avg_same_close_pct', 0):+.2f}%**")
    head += [
        f"平均开盘 **{summary.get('avg_open_pct', 0):+.2f}%**",
        f"平均收盘 **{summary.get('avg_close_pct', 0):+.2f}%**",
        f"上涨 **{summary.get('up_count', 0)}/{summary.get('valid_count', 0)}**"
        f"（胜率 {summary.get('win_rate', 0):.0f}%）",
    ]
    lines.append(" · ".join(head))

    cols = ["代码", "名称", "午盘快照价" if is_am else "摘选收盘"]
    if is_am:
        cols += ["当日收盘", "次日开盘", "次日收盘",
                 "当日收盘涨跌", "开盘涨跌", "收盘涨跌"]
    else:
        cols += ["次日开盘", "次日收盘", "开盘涨跌", "收盘涨跌"]
    lines += [
        "",
        "| " + " | ".join(cols) + " |",
        "|" + "|".join(["------"] * len(cols)) + "|",
    ]
    for it in items:
        cells = [
            f"`{it.get('code', '')}`", it.get("name", ""),
            _price_text(it.get("base_price")),
        ]
        if is_am:
            cells += [
                _price_text(it.get("same_close")),
                _price_text(it.get("next_open")),
                _price_text(it.get("next_close")),
                _pct_text(it.get("same_close_pct")),
                _pct_text(it.get("open_pct"), "行情缺失"),
                _pct_text(it.get("close_pct")),
            ]
        else:
            cells += [
                _price_text(it.get("next_open")),
                _price_text(it.get("next_close")),
                _pct_text(it.get("open_pct"), "行情缺失"),
                _pct_text(it.get("close_pct")),
            ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


class DailyPickService:
    """每日摘选记录与次日复盘"""

    def __init__(self, config: Optional[dict] = None, scope=None, market=None,
                 scan_service=None, slot: Optional[str] = None):
        cfg = dict(DEFAULT_DAILY_PICK)
        cfg.update(get_config().get("daily_pick", {}) or {})
        cfg.update(config or {})
        self.cfg = cfg
        self.slot = normalize_slot(slot or cfg.get("slot"))
        self._scope = scope
        self._market = market
        self._scan_service = scan_service

    @property
    def scope(self):
        return self._scope or session_scope

    @property
    def market(self):
        return self._market or MarketService()

    def _scan_config(self, slot: Optional[str] = None) -> dict:
        """在 market_scan 配置之上强制本功能的固定口径，并带上时段隔离缓存"""
        base = dict(get_config().get("market_scan", {}) or {})
        for key in ("pool", "top_n", "exclude_star", "exclude_gem", "candidate_limit"):
            if key in self.cfg:
                base[key] = self.cfg[key]
        base["slot"] = normalize_slot(slot or self.slot)
        return base

    def _today(self) -> str:
        return datetime.now().strftime("%Y-%m-%d")

    # ==================== 落库与读取 ====================

    @staticmethod
    def _to_dict(row: DailyPick) -> dict:
        return {
            "id": row.id,
            "pick_date": row.pick_date,
            "slot": row.slot or "pm",
            "review_date": row.review_date,
            "status": row.status,
            "run_id": row.run_id,
            "params_hash": row.params_hash,
            "pool": row.pool,
            "universe_count": row.universe_count,
            "star_excluded": row.star_excluded,
            "gem_excluded": row.gem_excluded,
            "candidate_count": row.candidate_count,
            "hit_count": row.hit_count,
            "top_n": row.top_n,
            "picks": json.loads(row.picks_json or "[]"),
            "review_json": row.review_json,
            "review": json.loads(row.review_json or "{}"),
            "avg_same_close_pct": row.avg_same_close_pct,
            "avg_open_pct": row.avg_open_pct,
            "avg_close_pct": row.avg_close_pct,
            "win_rate": row.win_rate,
            "up_count": row.up_count,
            "created_at": row.created_at,
            "reviewed_at": row.reviewed_at,
        }

    def _find_by_date(self, pick_date: str, slot: Optional[str] = None) -> Optional[dict]:
        slot = normalize_slot(slot or self.slot)
        with self.scope() as s:
            row = s.execute(
                select(DailyPick).where(
                    DailyPick.pick_date == pick_date,
                    DailyPick.slot == slot,
                )
            ).scalar_one_or_none()
            return self._to_dict(row) if row else None

    def list_records(self, limit: int = 20, slot: Optional[str] = None) -> list[dict]:
        query = select(DailyPick)
        if slot:
            query = query.where(DailyPick.slot == normalize_slot(slot))
        with self.scope() as s:
            rows = s.execute(
                query.order_by(DailyPick.pick_date.desc(), DailyPick.slot.asc()).limit(limit)
            ).scalars().all()
            return [self._to_dict(r) for r in rows]

    def get_record(self, record_id: int) -> Optional[dict]:
        with self.scope() as s:
            row = s.get(DailyPick, record_id)
            return self._to_dict(row) if row else None

    def latest(self, slot: Optional[str] = None) -> Optional[dict]:
        rows = self.list_records(1, slot=slot)
        return rows[0] if rows else None

    # ==================== 摘选 ====================

    def _lock_snapshot_prices(self, picks: list[dict]) -> None:
        """am 版用实时行情覆盖扫描时的 K 线价，把 11:30 快照价锁进快照记录"""
        codes = [str(p.get("code") or "") for p in picks if p.get("code")]
        if not codes:
            return
        try:
            quotes = self.market.get_quote(*codes) or {}
        except Exception as e:
            logger.warning(f"午盘快照价获取失败，改用扫描时价格: {e}")
            return
        if not isinstance(quotes, dict):
            return
        for p in picks:
            q = quotes.get(p.get("code"))
            if not isinstance(q, dict):
                continue
            try:
                price = float(q.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if price > 0:
                p["snapshot_price"] = round(price, 4)

    def pick(self, force: bool = False, save: bool = True,
             slot: Optional[str] = None) -> dict:
        """跑一次全 A 摘选并记录 Top N；同日同时段重复调用默认复用已有记录"""
        slot = normalize_slot(slot or self.slot)
        today = self._today()
        existing = self._find_by_date(today, slot)
        if existing is not None and not force:
            return {**existing, "cached": True}

        svc = self._scan_service or MarketScanService(config=self._scan_config(slot))
        result = svc.run(
            pool=str(self.cfg.get("pool") or "all_a"),
            force=force,
            save=save,
        )
        top_n = int(self.cfg.get("top_n", 5))
        picks = []
        for hit in (result.get("hits") or [])[:top_n]:
            p = dict(hit)
            # 扫描命中的 price 是 K 线最新收盘，先记下来作为兜底基准
            p["snapshot_price"] = float(p.get("price") or 0)
            picks.append(p)
        if slot == "am":
            self._lock_snapshot_prices(picks)

        payload = {
            "pick_date": today,
            "slot": slot,
            "review_date": None,
            "status": "pending",
            "run_id": result.get("id"),
            "params_hash": result.get("params_hash", ""),
            "pool": result.get("pool", "all_a"),
            "universe_count": result.get("universe_count", 0),
            "star_excluded": result.get("star_excluded", 0),
            "gem_excluded": result.get("gem_excluded", 0),
            "candidate_count": result.get("candidate_count", 0),
            "hit_count": result.get("hit_count", 0),
            "top_n": top_n,
            "picks": picks,
        }
        if save:
            with self.scope() as s:
                row = s.execute(
                    select(DailyPick).where(
                        DailyPick.pick_date == today,
                        DailyPick.slot == slot,
                    )
                ).scalar_one_or_none()
                if row is None:
                    row = DailyPick(pick_date=today, slot=slot)
                    s.add(row)
                row.slot = slot
                row.picks_json = json.dumps(picks, ensure_ascii=False, default=str)
                for key in ("run_id", "params_hash", "pool", "universe_count",
                            "star_excluded", "gem_excluded", "candidate_count",
                            "hit_count", "top_n"):
                    setattr(row, key, payload[key])
                row.status = "pending"
                row.review_date = None
                row.review_json = None
                row.reviewed_at = None
                row.avg_same_close_pct = None
                row.avg_open_pct = row.avg_close_pct = row.win_rate = row.up_count = None
                s.flush()
                payload["id"] = row.id
        return {
            **payload,
            "avg_same_close_pct": None,
            "avg_open_pct": None,
            "avg_close_pct": None,
            "win_rate": None,
            "up_count": None,
            "review": {},
            "cached": False,
        }

    # ==================== 次日复盘 ====================

    @staticmethod
    def _expected_review_date(pick_date: str) -> str:
        """摘选日的下一个交易日（严格大于摘选日）"""
        day = datetime.strptime(pick_date, "%Y-%m-%d").date() + timedelta(days=1)
        return get_calendar().next_trading_day(day).isoformat()

    @staticmethod
    def _row_for(df: Optional[pd.DataFrame], day: str) -> Optional[dict]:
        if df is None or df.empty or "date" not in df.columns:
            return None
        for _, row in df.iterrows():
            try:
                if pd.to_datetime(row["date"]).strftime("%Y-%m-%d") == day:
                    return row.to_dict()
            except (TypeError, ValueError):
                continue
        return None

    def _review_ready(self, review_date: str, force: bool = False) -> bool:
        """复盘日的收盘价是否已定稿：过了当天或已到 review_after（默认 15:00）"""
        today = self._today()
        if review_date > today:
            return False
        if force or review_date < today:
            return True
        cutoff = str(self.cfg.get("review_after") or "15:00")
        return datetime.now().strftime("%H:%M") >= cutoff

    def _review_one(self, record: dict, force: bool = False) -> dict:
        """对单条记录取当日/次日 K 线并计算表现；行情未就绪返回 pending"""
        pick_date = record["pick_date"]
        slot = normalize_slot(record.get("slot"))
        is_am = slot == "am"
        review_date = self._expected_review_date(pick_date)
        if not self._review_ready(review_date, force=force):
            return {"status": "pending", "review_date": None, "review": {}}

        picks = record.get("picks") or []
        if not picks:
            # 当日零命中也是有效结论，不必每天重试拉行情
            summary = {"valid_count": 0, "total_count": 0,
                       "up_count": 0, "avg_open_pct": 0.0,
                       "avg_close_pct": 0.0, "win_rate": 0.0}
            if is_am:
                summary["avg_same_close_pct"] = 0.0
            return {
                "status": "reviewed",
                "review_date": review_date,
                "review": {"review_date": review_date, "items": [], "summary": summary},
            }

        items = []
        for p in picks:
            code = p.get("code", "")
            item = {
                "code": code, "name": p.get("name", ""),
                # am 锁定摘选时的实时快照价；pm 先用快照价兜底，随后由当日 qfq 收盘覆盖
                "base_price": float(p.get("snapshot_price") or p.get("price") or 0),
                "same_close": None, "same_close_pct": None,
                "next_open": None, "next_close": None,
                "open_pct": None, "close_pct": None,
            }
            try:
                df = self.market.get_kline_df(
                    code, period="day", count=15, adjust="qfq", min_date=review_date
                )
            except Exception as e:
                logger.warning(f"复盘行情获取失败 {code}: {e}")
                df = None
            base_row = self._row_for(df, pick_date)
            next_row = self._row_for(df, review_date)
            same_close = float(base_row.get("close") or 0) if base_row else 0
            if is_am:
                # 午盘快照价是唯一基准，绝不能被后续 K 线收盘价覆盖
                if same_close > 0 and item["base_price"] > 0:
                    item["same_close"] = round(same_close, 4)
                    item["same_close_pct"] = round(
                        (same_close / item["base_price"] - 1) * 100, 2
                    )
            elif same_close > 0:
                # 收盘版：同一条 qfq 序列里取基准，避免复权基准漂移
                item["base_price"] = same_close
            if next_row and item["base_price"] > 0:
                open_price = float(next_row.get("open") or 0)
                close_price = float(next_row.get("close") or 0)
                if open_price > 0 and close_price > 0:
                    item.update({
                        "next_open": round(open_price, 4),
                        "next_close": round(close_price, 4),
                        "open_pct": round((open_price / item["base_price"] - 1) * 100, 2),
                        "close_pct": round((close_price / item["base_price"] - 1) * 100, 2),
                    })
            items.append(item)

        valid = [i for i in items if i["close_pct"] is not None]
        same_valid = [i for i in items if i["same_close_pct"] is not None]
        summary = {
            "valid_count": len(valid),
            "total_count": len(items),
            "up_count": sum(1 for i in valid if i["close_pct"] > 0),
            "avg_open_pct": round(sum(i["open_pct"] for i in valid) / len(valid), 2) if valid else 0.0,
            "avg_close_pct": round(sum(i["close_pct"] for i in valid) / len(valid), 2) if valid else 0.0,
            "win_rate": round(
                sum(1 for i in valid if i["close_pct"] > 0) / len(valid) * 100, 1
            ) if valid else 0.0,
        }
        if is_am:
            summary["avg_same_close_pct"] = round(
                sum(i["same_close_pct"] for i in same_valid) / len(same_valid), 2
            ) if same_valid else 0.0
        if valid:
            best = max(valid, key=lambda i: i["close_pct"])
            worst = min(valid, key=lambda i: i["close_pct"])
            summary["best"] = {"code": best["code"], "close_pct": best["close_pct"]}
            summary["worst"] = {"code": worst["code"], "close_pct": worst["close_pct"]}

        review = {"review_date": review_date, "items": items, "summary": summary}
        # 部分缺失不能定稿：只统计 2/5 会把残缺汇总永久写死，缓存刷新后也不再重试
        complete = len(valid) == len(items)
        return {
            "status": "reviewed" if complete else "pending",
            "review_date": review_date if complete else None,
            "review": review,
            "reason": "" if complete else ("partial" if valid else "missing"),
        }

    def review_pending(
        self, limit: int = 10, force: bool = False, dry_run: bool = False,
        slot: Optional[str] = None,
    ) -> list[dict]:
        """复盘所有已到次日但仍未完成的记录（默认不按时段过滤，两个时段一起补）

        dry_run=True 时只计算、不回填，供定时脚本 --dry-run 预览使用。
        """
        query = select(DailyPick)
        if slot:
            query = query.where(DailyPick.slot == normalize_slot(slot))
        if not force:
            query = query.where(DailyPick.status != "reviewed")
        with self.scope() as s:
            rows = s.execute(
                query.order_by(DailyPick.pick_date.desc(), DailyPick.slot.asc()).limit(limit)
            ).scalars().all()
            pending = [self._to_dict(r) for r in rows]

        done = []
        for record in pending:
            outcome = self._review_one(record, force=force)
            if outcome["status"] != "reviewed":
                if outcome.get("reason") == "partial":
                    summary = outcome["review"]["summary"]
                    logger.info(
                        f"{record['pick_date']} {record['slot']} 仅 "
                        f"{summary['valid_count']}/{summary['total_count']} 只取到次日行情，"
                        "保持待复盘待补齐"
                    )
                else:
                    logger.info(
                        f"{record['pick_date']} {record['slot']} 次日行情未就绪，保持待复盘"
                    )
                continue
            review = outcome["review"]
            summary = review["summary"]
            if not dry_run:
                with self.scope() as s:
                    row = s.get(DailyPick, record["id"])
                    if row is None:
                        continue
                    row.review_json = json.dumps(review, ensure_ascii=False, default=str)
                    row.review_date = outcome["review_date"]
                    row.status = "reviewed"
                    row.reviewed_at = datetime.now()
                    row.avg_same_close_pct = summary.get("avg_same_close_pct")
                    row.avg_open_pct = summary["avg_open_pct"]
                    row.avg_close_pct = summary["avg_close_pct"]
                    row.win_rate = summary["win_rate"]
                    row.up_count = summary["up_count"]
            done.append({**record, **outcome})
        return done
