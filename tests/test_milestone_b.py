"""Milestone B (v0.4.0) 测试：多日持仓、T+1 止损止盈、大盘 MA 过滤、多方案对比、实盘复盘、排雷、人工草稿桥接"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.domain.calendar import TradingCalendar
from app.domain.fees import FeeModel
from app.models.base import Base
from app.models.daily_pick import DailyPick
from app.models.trade import Trade
from app.services.broker.manual import ManualBroker
from app.services.order_service import OrderService
from app.services.pick_strategy_service import PickStrategyService
from app.services.risk_screen_service import RiskScreenService
from app.services.strategy_alert_service import StrategyAlertService
from app.web import api as api_mod


def _make_scope(tmp_path: Path, name: str = "m_b.db"):
    engine = create_engine(f"sqlite:///{tmp_path / name}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def scope():
        s = Session()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    return scope, Session


def _seed_pick(scope, pick_date: str, codes: list[tuple[str, str, float]]):
    picks = [
        {"code": c, "name": n, "price": p, "matched_count": 5, "total_rules": 5}
        for c, n, p in codes
    ]
    with scope() as s:
        s.add(
            DailyPick(
                pick_date=pick_date,
                slot="pm",
                status="done",
                picks_json=json.dumps(picks, ensure_ascii=False),
            )
        )


class _StubMarket:
    def __init__(self, klines: dict[str, pd.DataFrame], quotes: dict = None, news: dict = None):
        self.klines = klines
        self.quotes = quotes or {}
        self.news = news or {}

    def get_kline_df(self, code: str, period: str = "day", count: int = 120,
                     adjust: str = "qfq", min_date=None):
        return self.klines.get(code)

    def get_quote(self, *codes):
        return {c: self.quotes[c] for c in codes if c in self.quotes}

    def get_news(self, code: str, count: int = 12):
        return self.news.get(code, [])


# ==================== 1. 持仓天数 + T+1 止损止盈 ====================


def test_pick_strategy_hold_days_and_t1_stop_loss(tmp_path):
    scope, _ = _make_scope(tmp_path)
    cal = TradingCalendar()
    # 2026-11-02 (周一) 信号 -> T+1 = 11-03 买入 -> T+2 = 11-04 -> T+3 = 11-05
    _seed_pick(scope, "2026-11-02", [("sh600519", "测试A", 10.0)])

    # T+1 (11-03) 盘中最低 8.0（跌 -20%），但 A 股 T+1 当日不可卖出，绝不能触发止损！
    # T+2 (11-04) 盘中最低 9.40（相对 10.0 跌 -6%），触发 5% 止损线 9.50！
    df = pd.DataFrame([
        {"date": "2026-11-02", "open": 9.9, "high": 10.1, "low": 9.8, "close": 10.0},
        {"date": "2026-11-03", "open": 10.0, "high": 10.2, "low": 8.0, "close": 10.1},
        {"date": "2026-11-04", "open": 9.9, "high": 10.0, "low": 9.4, "close": 9.6},
        {"date": "2026-11-05", "open": 11.0, "high": 11.2, "low": 10.9, "close": 11.1},
    ])
    market = _StubMarket({"sh600519": df})

    # 场景 A: hold_days=2 且无止损 -> T+3 (11-05) 开盘 11.0 卖出，获利
    svc_hold = PickStrategyService(
        config={"hold_days": 2, "max_gap_pct": 3.0},
        scope=scope, market=market, calendar=cal, fees=FeeModel(commission_rate=0, min_commission=0, stamp_tax_rate=0),
    )
    res_hold = svc_hold.backtest()
    assert res_hold["trade_count"] == 1
    assert res_hold["trades"][0]["exit_date"] == "2026-11-05"
    assert res_hold["trades"][0]["exit_open"] == 11.0
    assert res_hold["trades"][0]["exit_reason"] == "open_exit"

    # 场景 B: hold_days=2 + stop_loss_pct=5.0 -> T+1 暴跌不卖，T+2 (11-04) 触发止损 9.50 卖出
    svc_sl = PickStrategyService(
        config={"hold_days": 2, "stop_loss_pct": 5.0, "max_gap_pct": 3.0},
        scope=scope, market=market, calendar=cal, fees=FeeModel(commission_rate=0, min_commission=0, stamp_tax_rate=0),
    )
    res_sl = svc_sl.backtest()
    assert res_sl["trade_count"] == 1
    assert res_sl["trades"][0]["exit_date"] == "2026-11-04"
    assert res_sl["trades"][0]["exit_open"] == 9.5
    assert res_sl["trades"][0]["exit_reason"] == "stop_loss"


def test_pick_strategy_take_profit_and_market_ma_filter(tmp_path):
    scope, _ = _make_scope(tmp_path)
    cal = TradingCalendar()
    _seed_pick(scope, "2026-11-02", [("sh600519", "强势股", 10.0)])

    stock_df = pd.DataFrame([
        {"date": "2026-11-02", "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0},
        {"date": "2026-11-03", "open": 10.0, "high": 10.5, "low": 9.9, "close": 10.3},
        {"date": "2026-11-04", "open": 10.2, "high": 11.0, "low": 10.1, "close": 10.4},
    ])
    # 构造 5 根大盘 K 线，11-02 收盘 2900 低于 MA5=3080（弱市）
    bench_df = pd.DataFrame([
        {"date": "2026-10-27", "close": 3150.0},
        {"date": "2026-10-28", "close": 3140.0},
        {"date": "2026-10-29", "close": 3110.0},
        {"date": "2026-10-30", "close": 3100.0},
        {"date": "2026-11-02", "close": 2900.0},
    ])
    market = _StubMarket({"sh600519": stock_df, "sh000001": bench_df})

    # 1. 止盈 +8% -> T+2 (11-04) 盘中最高 11.0 触发 10.8 止盈
    svc_tp = PickStrategyService(
        config={"hold_days": 1, "take_profit_pct": 8.0},
        scope=scope, market=market, calendar=cal, fees=FeeModel(commission_rate=0, min_commission=0, stamp_tax_rate=0),
    )
    res_tp = svc_tp.backtest()
    assert res_tp["trades"][0]["exit_reason"] == "take_profit"
    assert res_tp["trades"][0]["exit_open"] == 10.8

    # 2. 大盘 MA5 过滤 + 弱市空仓 -> 跳过交易，skipped_market = 1
    svc_ma = PickStrategyService(
        config={"hold_days": 1, "market_filter_ma": 5, "bear_position_scale": 0.0},
        scope=scope, market=market, calendar=cal,
    )
    res_ma = svc_ma.backtest()
    assert res_ma["trade_count"] == 0
    assert res_ma["skipped_market"] == 1
    assert res_ma["days"][0]["skipped_market"] is True

    # 3. 多方案对比
    comp = svc_tp.compare_profiles(profiles=[
        {"name": "基准", "hold_days": 1},
        {"name": "止盈8%", "hold_days": 1, "take_profit_pct": 8.0},
        {"name": "MA5空仓", "hold_days": 1, "market_filter_ma": 5, "bear_position_scale": 0.0},
    ])
    assert len(comp["profiles"]) == 3
    assert len(comp["series"]) == 3
    assert comp["profiles"][2]["skipped_market"] == 1


# ==================== 2. 实盘 vs 模拟盘执行偏差复盘 ====================


def test_reconcile_real_trades_slippage_and_capture(tmp_path):
    scope, _ = _make_scope(tmp_path)
    state_file = tmp_path / "pick_state.json"
    state_file.write_text(json.dumps({
        "initial_cash": 100000.0,
        "cash": 102000.0,
        "registered": ["2026-11-02:pm"],
        "pending": [],
        "equity": [],
        "trades": [
            {
                "pick_date": "2026-11-02",
                "entry_date": "2026-11-03",
                "exit_date": "2026-11-04",
                "code": "sh600519",
                "name": "贵州茅台",
                "entry_open": 100.0,
                "exit_open": 105.0,
                "return_pct": 5.0,
                "pnl": 500.0,
            },
            {
                "pick_date": "2026-11-02",
                "entry_date": "2026-11-03",
                "exit_date": "2026-11-04",
                "code": "sz000001",
                "name": "平安银行",
                "entry_open": 10.0,
                "exit_open": 10.2,
                "return_pct": 2.0,
                "pnl": 200.0,
            },
        ],
    }), encoding="utf-8")

    # 实盘只做了第一只，且买贵了 1% (101.0)，卖便宜了 ~1% (104.0)
    with scope() as s:
        s.add(Trade(
            stock_code="sh600519", stock_name="贵州茅台", market="A",
            action="buy", price=101.0, quantity=100, amount=10100.0,
            trade_time=datetime(2026, 11, 3, 9, 30),
        ))
        s.add(Trade(
            stock_code="sh600519", stock_name="贵州茅台", market="A",
            action="sell", price=104.0, quantity=100, amount=10400.0,
            trade_time=datetime(2026, 11, 4, 9, 31),
        ))

    svc = PickStrategyService(scope=scope, state_path=str(state_file))
    rec = svc.reconcile_real_trades(window_days=1)
    assert rec["sim_count"] == 2
    assert rec["matched_buy_count"] == 1
    assert rec["matched_full_count"] == 1
    assert rec["capture_rate_pct"] == 50.0
    assert rec["avg_entry_slippage_pct"] == 1.0
    assert rec["avg_exit_slippage_pct"] == -0.95


# ==================== 3. 候选股排雷引擎（零 LLM + 可选 LLM） ====================


def test_risk_screen_rules_and_optional_llm():
    # 25 根 K 线，近 20 日大涨 50%
    closes = [10.0] * 5 + [10.0 + i * 0.25 for i in range(20)]
    surge_df = pd.DataFrame([{"date": f"2026-10-{i+1:02d}", "close": c} for i, c in enumerate(closes)])

    market = _StubMarket(
        klines={"sh600001": surge_df},
        quotes={
            "sh600001": {"name": "*ST暴雷", "price": 15.0, "change_percent": 9.9, "turnover": 25.0, "pe": -12.0},
            "sh600519": {"name": "贵州茅台", "price": 1500.0, "change_percent": 1.2, "turnover": 0.4, "pe": 22.0},
        },
        news={
            "sh600001": [
                {"title": "公司收到证监会立案调查通知书", "time": "2026-11-01"},
                {"title": "大股东计划减持不超过3%股份", "time": "2026-11-02"},
            ],
            "sh600519": [{"title": "公司发布季度经营平稳公告", "time": "2026-11-02"}],
        },
    )
    fake_llm = MagicMock()
    fake_llm.is_configured = False

    svc = RiskScreenService(market=market, llm=fake_llm)
    res = svc.screen_many(["600001", "600519"], use_llm=True)
    assert res["total"] == 2
    assert res["high_count"] == 1
    assert res["low_count"] == 1

    bad = res["items"][0]
    assert bad["code"] == "sh600001"
    assert bad["risk_level"] == "high"
    assert bad["risk_score"] >= 80
    assert bad["llm_used"] is False
    assert "未配置" in bad["llm_note"]

    good = res["items"][1]
    assert good["code"] == "sh600519"
    assert good["risk_level"] == "low"
    assert good["risk_score"] == 0


# ==================== 4. 9:00 清单半自动挂单草稿桥接（强制 dry_run=True） ====================


def test_create_drafts_from_alert_forces_dry_run_and_idempotent(tmp_path):
    scope, Session = _make_scope(tmp_path, "drafts.db")
    broker = ManualBroker(draft_dir=str(tmp_path / "orders"))
    sess = Session()
    try:
        order_svc = OrderService(session=sess, broker=broker, cfg={"broker": {"enabled": False}})
        alert = {
            "date": "2026-11-04",
            "buy": [
                {
                    "code": "sh600519",
                    "name": "贵州茅台",
                    "signal_date": "2026-11-03",
                    "signal_close": 100.0,
                    "buy_limit": 103.0,
                    "ref_shares": 500,
                }
            ],
            "sell": [
                {
                    "code": "sz000001",
                    "name": "平安银行",
                    "signal_date": "2026-11-02",
                    "sell_hint": 9.0,
                }
            ],
        }
        svc = StrategyAlertService(scope=scope)
        first = svc.create_drafts_from_alert(alert, order_service=order_svc)
        assert first["dry_run"] is True
        assert first["created"] == 2
        assert first["duplicated"] == 0
        assert all(o["dry_run"] is True for o in first["orders"])

        # 第二次重复调用完全幂等，不重复建单
        second = svc.create_drafts_from_alert(alert, order_service=order_svc)
        assert second["created"] == 0
        assert second["duplicated"] == 2
    finally:
        sess.close()


# ==================== 5. Web API 路由验收 ====================


def test_web_milestone_b_endpoints(tmp_path, monkeypatch):
    scope, _ = _make_scope(tmp_path, "web_b.db")
    monkeypatch.setattr(api_mod, "WRITE_SCOPE", scope)

    import app.services.pick_strategy_service as ps_mod
    import app.services.risk_screen_service as rs_mod

    monkeypatch.setattr(ps_mod, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ps_mod, "session_scope", scope)
    monkeypatch.setattr(
        rs_mod.RiskScreenService,
        "screen_many",
        lambda self, codes, names=None, use_llm=False: {
            "checked_at": "2026-12-30T10:00:00",
            "total": len(codes),
            "high_count": 0,
            "medium_count": 0,
            "low_count": len(codes),
            "use_llm": use_llm,
            "items": [{"code": c, "risk_level": "low", "risk_score": 0, "verdict": "低风险", "flags": []} for c in codes],
        },
    )

    client = TestClient(api_mod.app)

    r_cmp = client.post("/api/pick-strategy/compare", json={"slot": "pm", "initial_cash": 100000})
    assert r_cmp.status_code == 200
    assert len(r_cmp.json()["data"]["profiles"]) == 4

    r_rec = client.get("/api/pick-strategy/reconcile")
    assert r_rec.status_code == 200
    assert r_rec.json()["data"]["sim_count"] == 0

    r_rk = client.get("/api/pick-strategy/risk-check?codes=600519,000001")
    assert r_rk.status_code == 200
    assert r_rk.json()["data"]["total"] == 2

    # 草稿写接口必须强制 confirm
    r_bad = client.post("/api/write/pick-strategy/drafts", json={"confirm": False, "client_id": "client-draft-001"})
    assert r_bad.status_code in (400, 422)
