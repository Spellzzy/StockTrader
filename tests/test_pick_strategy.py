"""5/5 全命中策略：组合回测与模拟盘跟踪"""

import json
from contextlib import contextmanager
from datetime import datetime

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
import app.services.pick_strategy_service as strategy_mod
from app.domain.fees import FeeModel
from app.models.base import Base
from app.models.daily_pick import DailyPick

_engine = create_engine(
    "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
)
_Session = sessionmaker(bind=_engine)

DATES = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]


@contextmanager
def _scope():
    session = _Session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


class FrozenDatetime(datetime):
    """固定在 2026-12-04 15:30：12-01/12-02 信号到期，12-03 信号待结算"""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 4, 15, 30)


class FakeMarket:
    """按代码返回构造好的日 K；spec={code: {date: (open, close)}}，缺省 10/10"""

    def __init__(self, spec=None, missing_dates=None):
        self.spec = spec or {}
        self.missing_dates = missing_dates or {}
        self.min_dates = []
        self.counts = []

    def get_kline_df(self, code, period="day", count=30, adjust="qfq", min_date=None):
        self.min_dates.append(min_date)
        self.counts.append(count)
        rows = []
        for day in DATES:
            if day in self.missing_dates.get(code, ()):
                continue
            open_p, close_p = self.spec.get(code, {}).get(day, (10.0, 10.0))
            rows.append({
                "date": pd.Timestamp(day), "open": open_p, "close": close_p,
                "high": max(open_p, close_p), "low": min(open_p, close_p), "volume": 1000,
            })
        return pd.DataFrame(rows)


def _pick(code, name=None, matched=5, total=5):
    return {
        "code": code, "name": name or code, "side": "buy", "price": 10.0,
        "matched_count": matched, "total_rules": total, "matched": [],
    }


def _seed(pick_date, picks, slot="pm"):
    with _scope() as s:
        s.add(DailyPick(
            pick_date=pick_date, slot=slot, status="reviewed",
            picks_json=json.dumps(picks, ensure_ascii=False),
        ))


@pytest.fixture
def svc(monkeypatch, tmp_path):
    Base.metadata.drop_all(_engine)
    Base.metadata.create_all(_engine)
    monkeypatch.setattr(strategy_mod, "datetime", FrozenDatetime)
    market = FakeMarket()
    service = strategy_mod.PickStrategyService(
        config={"slot": "pm", "require_full_match": True, "max_gap_pct": 3.0,
                "initial_cash": 100000.0},
        scope=_scope, market=market, fees=FeeModel(),
        state_path=str(tmp_path / "strategy_account.json"),
    )
    service._test_market = market
    return service


def test_schedule_skips_weekend(svc):
    assert svc.schedule("2026-12-01") == ("2026-12-02", "2026-12-03")
    assert svc.schedule("2026-12-04") == ("2026-12-07", "2026-12-08")


def test_backtest_filters_full_match_and_executes_t1_to_t2(svc):
    svc._market = FakeMarket({
        "sh600001": {"2026-12-02": (10.2, 10.3), "2026-12-03": (10.6, 10.5)},
        "sh600002": {"2026-12-02": (10.0, 10.1), "2026-12-03": (11.0, 10.8)},
    })
    _seed("2026-12-01", [
        _pick("sh600001", "全命中甲", 5, 5),
        _pick("sh600002", "非全命中", 4, 5),
    ])
    result = svc.backtest()
    assert result["trade_count"] == 1
    t = result["trades"][0]
    assert t["code"] == "sh600001"
    assert t["entry_date"] == "2026-12-02" and t["exit_date"] == "2026-12-03"
    assert t["entry_open"] == 10.2 and t["exit_open"] == 10.6
    assert t["gap_pct"] == pytest.approx(2.0, abs=0.01)
    assert t["shares"] == 9800  # 100000 全部买 1 只，整手
    assert t["return_pct"] > 0 and result["total_return_pct"] > 0
    assert result["win_rate"] == 100.0


def test_backtest_gap_filter_skips_high_open(svc):
    svc._market = FakeMarket({
        "sh600001": {"2026-12-02": (10.5, 10.4), "2026-12-03": (10.8, 10.6)},  # gap +5%
        "sh600002": {"2026-12-02": (10.1, 10.2), "2026-12-03": (10.3, 10.2)},  # gap +1%
    })
    _seed("2026-12-01", [_pick("sh600001"), _pick("sh600002")])
    result = svc.backtest()
    codes = [t["code"] for t in result["trades"]]
    assert codes == ["sh600002"]
    assert result["skipped_gap"] == 1
    assert result["days"][0]["skipped_gap"] == ["sh600001"]


def test_backtest_marks_pending_when_exit_not_ready_or_kline_missing(svc):
    svc._market = FakeMarket(
        {"sh600001": {"2026-12-02": (10.1, 10.2), "2026-12-03": (10.3, 10.2)}},
        missing_dates={"sh600001": {"2026-12-03"}},
    )
    _seed("2026-12-01", [_pick("sh600001")])   # 卖出日 12-03 < 今天，但缺 K 线
    _seed("2026-12-03", [_pick("sh600001")])   # 卖出日 12-07 > 今天，未到期
    result = svc.backtest()
    assert result["trade_count"] == 0
    reasons = {p["pick_date"]: p["reason"] for p in result["pending"]}
    assert reasons == {"2026-12-01": "kline_missing", "2026-12-03": "exit_not_ready"}


def test_track_is_idempotent_and_persists(svc, tmp_path):
    svc._market = FakeMarket({
        "sh600001": {"2026-12-02": (10.1, 10.2), "2026-12-03": (10.5, 10.4)},
    })
    _seed("2026-12-01", [_pick("sh600001")])
    _seed("2026-12-03", [_pick("sh600001")])  # 12-07 才到期，应保持 pending
    first = svc.track()
    assert first["new_registered"] == 2
    assert first["trade_count"] == 1
    assert first["pending_count"] == 1
    assert first["pending"][0]["pick_date"] == "2026-12-03"
    state_file = tmp_path / "strategy_account.json"
    assert state_file.exists()
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert len(saved["trades"]) == 1 and len(saved["registered"]) == 2

    second = svc.track()
    assert second["new_registered"] == 0
    assert second["new_trades"] == []
    assert second["trade_count"] == 1
    assert second["pending_count"] == 1


def test_track_reset_and_since(svc):
    svc._market = FakeMarket({
        "sh600001": {"2026-12-02": (10.1, 10.2), "2026-12-03": (10.5, 10.4)},
        "sh600002": {"2026-12-03": (10.1, 10.2), "2026-12-04": (10.4, 10.3)},
    })
    _seed("2026-12-01", [_pick("sh600001")])
    _seed("2026-12-02", [_pick("sh600002")])
    result = svc.track(reset=True, since="2026-12-02")
    assert [t["code"] for t in result["new_trades"]] == ["sh600002"]
    assert result["registered"] == 2 and result["new_registered"] == 1

    reset = svc.track(reset=True)
    codes = [t["code"] for t in reset["new_trades"]]
    assert codes == ["sh600001", "sh600002"]


def test_gap_filter_disabled_trades_all_full_match(svc):
    svc._market = FakeMarket({
        "sh600001": {"2026-12-02": (11.0, 10.9), "2026-12-03": (11.2, 11.0)},  # gap +10%
    })
    _seed("2026-12-01", [_pick("sh600001")])
    service = strategy_mod.PickStrategyService(
        config={"slot": "pm", "max_gap_pct": None, "initial_cash": 100000.0},
        scope=_scope, market=svc._market, fees=FeeModel(),
        state_path=str(svc.state_path),
    )
    result = service.backtest()
    assert result["trade_count"] == 1 and result["skipped_gap"] == 0


def test_load_prices_scales_kline_count_for_older_signals(svc, monkeypatch):
    """历史回测跨度超过 30 天时，K 线拉取数量应自动放大，防止早期记录丢失"""
    class LaterDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 2, 15, 15, 30)

    monkeypatch.setattr(strategy_mod, "datetime", LaterDatetime)
    market = FakeMarket({
        "sh600001": {"2026-12-02": (10.1, 10.2), "2026-12-03": (10.4, 10.3)},
    })
    svc._market = market
    _seed("2026-12-01", [_pick("sh600001")])

    result = svc.backtest()
    assert result["trade_count"] == 1
    assert market.counts and market.counts[0] >= 90
