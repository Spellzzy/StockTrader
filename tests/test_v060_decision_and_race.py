"""v0.6.0 测试：9:00 决策完全体提醒（大盘MA20灯 + 排雷 + 目标高点/止损）与多档 A/B 赛马"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.domain.calendar import TradingCalendar
from app.domain.fees import FeeModel
from app.models.base import Base
from app.models.daily_pick import DailyPick
from app.services import pick_strategy_service as ps_mod
from app.services import strategy_alert_service as alert_mod
from app.web import api as api_mod


def _make_scope(tmp_path: Path, name: str = "v060.db"):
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

    return scope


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


# ==================== 1. 9:00 决策完全体（大盘风控灯 + 排雷 + 目标高点/止损） ====================


def test_enriched_strategy_alert_renders_regime_risk_and_high_forecast(tmp_path):
    scope = _make_scope(tmp_path, "alert_v060.db")
    _seed_pick(scope, "2026-12-03", [("sh600001", "*ST风险", 10.0), ("sh600519", "贵州茅台", 100.0)])

    # 构造 5 根大盘 K 线：2026-12-03 收盘 2900 < MA5=3080（触发弱市红灯）
    bench_df = pd.DataFrame([
        {"date": "2026-11-27", "close": 3150.0},
        {"date": "2026-11-30", "close": 3140.0},
        {"date": "2026-12-01", "close": 3110.0},
        {"date": "2026-12-02", "close": 3100.0},
        {"date": "2026-12-03", "close": 2900.0},
    ])
    # 构造足够长度的个股 K 线，让 HighForecastService 能算出 P75 / 止损参考
    dates = pd.bdate_range("2026-06-01", periods=100)
    stock_df = pd.DataFrame([
        {
            "date": d.strftime("%Y-%m-%d"),
            "open": 99.0,
            "high": 103.0,
            "low": 97.0,
            "close": 100.0,
            "volume": 50000,
        }
        for d in dates
    ])

    market = _StubMarket(
        klines={"sh000001": bench_df, "sh600519": stock_df},
        quotes={
            "sh600001": {"name": "*ST风险", "price": 10.0, "change_percent": 1.0, "turnover": 3.0, "pe": -5.0},
            "sh600519": {"name": "贵州茅台", "price": 100.0, "change_percent": 0.5, "turnover": 0.5, "pe": 22.0},
        },
        news={
            "sh600001": [{"title": "公司收到证监会立案调查通知", "time": "2026-12-03"}],
            "sh600519": [{"title": "公司日常经营平稳", "time": "2026-12-03"}],
        },
    )

    svc = alert_mod.StrategyAlertService(
        config={"slot": "pm", "max_gap_pct": 3.0, "market_filter_ma": 5, "bear_position_scale": 0.0},
        scope=scope,
        market=market,
        calendar=TradingCalendar(),
    )
    alert = svc.build(now=datetime(2026, 12, 4, 9, 0), enrich=True)

    # 1. 大盘风控灯
    mr = alert["market_regime"]
    assert mr is not None
    assert mr["regime"] == "bear"
    assert mr["bench_close"] == 2900.0
    assert mr["position_scale"] == 0.0
    assert "弱市" in mr["advice"]

    # 2. 候选排雷 + 目标高点/止损参考
    by_code = {b["code"]: b for b in alert["buy"]}
    assert by_code["sh600001"]["risk_level"] == "high"
    assert by_code["sh600001"]["risk_badge"] == "🔴高危"
    assert by_code["sh600519"]["risk_level"] == "low"
    assert by_code["sh600519"]["target_p75"] is not None
    assert by_code["sh600519"]["stop_loss_ref"] is not None

    # 3. 标题与 Markdown 正文均完整带出风控标签
    title = alert_mod.build_alert_title(alert)
    assert "弱市观望" in title
    assert "高危1" in title

    md = alert_mod.build_alert_message(alert)
    assert "大盘风控灯" in md
    assert "🔴高危" in md
    assert "目标高点(P75)/止损参考" in md
    assert "候选排雷提示" in md


# ==================== 2. 多档策略 A/B 赛马并行结算与只读汇总 ====================


def test_race_profiles_track_and_load_summary(tmp_path, monkeypatch):
    scope = _make_scope(tmp_path, "race_v060.db")
    monkeypatch.setattr(ps_mod, "get_data_dir", lambda: tmp_path)
    _seed_pick(scope, "2026-11-02", [("sh600519", "赛马股", 10.0)])

    # 11-03 买入开盘 10.0，11-04 低点 9.4 (触发5%止损 9.50) / 开盘 10.2，11-05 开盘 11.0
    stock_df = pd.DataFrame([
        {"date": "2026-11-02", "open": 9.9, "high": 10.1, "low": 9.8, "close": 10.0},
        {"date": "2026-11-03", "open": 10.0, "high": 10.3, "low": 9.9, "close": 10.1},
        {"date": "2026-11-04", "open": 10.2, "high": 10.3, "low": 9.4, "close": 9.6},
        {"date": "2026-11-05", "open": 11.0, "high": 11.2, "low": 10.9, "close": 11.1},
    ])
    # 基准指数 11-02 低于 MA5 -> ma20(改为MA5)档位空仓观望(0%)
    bench_df = pd.DataFrame([
        {"date": "2026-10-27", "close": 3150.0},
        {"date": "2026-10-28", "close": 3140.0},
        {"date": "2026-10-29", "close": 3110.0},
        {"date": "2026-10-30", "close": 3100.0},
        {"date": "2026-11-02", "close": 2900.0},
    ])
    market = _StubMarket({"sh600519": stock_df, "sh000001": bench_df})
    profiles = [
        {"profile": "default", "label": "基准 T+2", "hold_days": 1, "max_gap_pct": 3.0},
        {"profile": "ma20", "label": "大盘过滤", "hold_days": 1, "market_filter_ma": 5, "bear_position_scale": 0.0},
        {"profile": "t3_sl5", "label": "T+3止损5%", "hold_days": 2, "stop_loss_pct": 5.0},
    ]

    race = ps_mod.track_race_profiles(
        profiles=profiles,
        scope=scope,
        market=market,
        calendar=TradingCalendar(),
        fees=FeeModel(commission_rate=0, min_commission=0, stamp_tax_rate=0),
    )
    by_prof = {r["profile"]: r for r in race["leaderboard"]}
    # default 10.0 -> 10.2 (+2%); ma20 弱市跳过 (0%); t3_sl5 触发5%止损 10.0 -> 9.5 (-5%)
    assert by_prof["default"]["total_return_pct"] > 0
    assert by_prof["ma20"]["trade_count"] == 0
    assert by_prof["t3_sl5"]["total_return_pct"] < 0
    assert race["leaderboard"][0]["profile"] == "default"

    # 各自状态文件已独立落盘
    assert (tmp_path / "pick_strategy_account.json").exists()
    assert (tmp_path / "pick_strategy_account_ma20.json").exists()
    assert (tmp_path / "pick_strategy_account_t3_sl5.json").exists()

    # 只读汇总无需网络即可还原排行榜与曲线
    summary = ps_mod.load_race_summary(profiles=profiles)
    assert len(summary["leaderboard"]) == 3
    assert len(summary["series"]) == 3
    md = ps_mod.format_race_report(summary)
    assert "🥇" in md and "default" in md and "ma20" in md


# ==================== 3. Web API 路由验收 ====================


def test_web_v060_race_and_enriched_alert_routes(tmp_path, monkeypatch):
    scope = _make_scope(tmp_path, "web_v060.db")
    monkeypatch.setattr(api_mod, "WRITE_SCOPE", scope)
    monkeypatch.setattr(ps_mod, "get_data_dir", lambda: tmp_path)

    client = TestClient(api_mod.app)

    r_race = client.get("/api/pick-strategy/race")
    assert r_race.status_code == 200
    data = r_race.json()["data"]
    assert len(data["leaderboard"]) == 3
    assert {x["profile"] for x in data["leaderboard"]} == {"default", "ma20", "t3_sl5"}

    # 未勾选 confirm 必须拒绝一键赛马结算
    r_reject = client.post(
        "/api/write/pick-strategy/race-settle",
        json={"confirm": False, "client_id": "race-settle-0001"},
    )
    assert r_reject.status_code in (400, 422)

    # 总览轻快览接口
    monkeypatch.setattr(alert_mod.StrategyAlertService, "_attach_market_regime", lambda self, day, res: res.update({
        "market_regime": {"regime": "bull", "bench_close": 3650.0, "bench_ma": 3600.0, "ma_period": 20, "advice": "🟢 大盘强市"}
    }))
    r_pulse = client.get("/api/pick-strategy/pulse")
    assert r_pulse.status_code == 200
    pd_data = r_pulse.json()["data"]
    assert pd_data["race_count"] == 3
    assert pd_data["market_regime"]["regime"] == "bull"
