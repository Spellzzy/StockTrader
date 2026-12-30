"""每日 9:00 策略操作提醒：买卖清单与价格"""

import json
from contextlib import contextmanager
from datetime import datetime

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
import app.services.strategy_alert_service as alert_mod
from app.models.base import Base
from app.models.daily_pick import DailyPick

_engine = create_engine(
    "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
)
_Session = sessionmaker(bind=_engine)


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
    """固定在 2026-12-04（周五）09:00"""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 4, 9, 0)


class FakeMarket:
    """spec={code: {date: (open, close)}}"""

    def __init__(self, spec=None):
        self.spec = spec or {}

    def get_kline_df(self, code, period="day", count=30, adjust="qfq", min_date=None):
        rows = []
        for day in ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]:
            if day not in self.spec.get(code, {}):
                continue
            open_p, close_p = self.spec[code][day]
            rows.append({
                "date": pd.Timestamp(day), "open": open_p, "close": close_p,
                "high": max(open_p, close_p), "low": min(open_p, close_p), "volume": 1000,
            })
        return pd.DataFrame(rows)


def _pick(code, name, matched=5, total=5, price=10.0):
    return {
        "code": code, "name": name, "side": "buy", "price": price,
        "matched_count": matched, "total_rules": total, "matched": [],
    }


def _seed(pick_date, picks, slot="pm"):
    with _scope() as s:
        s.add(DailyPick(
            pick_date=pick_date, slot=slot, status="reviewed",
            picks_json=json.dumps(picks, ensure_ascii=False),
        ))


@pytest.fixture
def svc(monkeypatch):
    Base.metadata.drop_all(_engine)
    Base.metadata.create_all(_engine)
    monkeypatch.setattr(alert_mod, "datetime", FrozenDatetime)
    market = FakeMarket({
        "sh600001": {"2026-12-02": (10.0, 10.0), "2026-12-03": (10.1, 10.2)},
        "sh600002": {"2026-12-02": (10.0, 10.0), "2026-12-03": (10.5, 10.8)},
    })
    return alert_mod.StrategyAlertService(
        config={"slot": "pm", "max_gap_pct": 3.0, "initial_cash": 100000.0},
        scope=_scope, market=market,
    )


def test_build_buy_and_sell_lists_with_prices(svc):
    _seed("2026-12-02", [
        _pick("sh600001", "甲", 5, 5),
        _pick("sh600002", "乙", 5, 5),
        _pick("sh600003", "丙", 4, 5),
    ])
    _seed("2026-12-03", [
        _pick("sh600004", "丁", 5, 5, price=10.0),
        _pick("sh600005", "戊", 4, 5, price=12.0),
    ])
    alert = svc.build()
    assert alert["is_trading_day"] is True
    assert alert["buy_signal_date"] == "2026-12-03"
    assert [b["code"] for b in alert["buy"]] == ["sh600004"]
    buy = alert["buy"][0]
    assert buy["signal_close"] == 10.0 and buy["buy_limit"] == 10.3
    assert buy["ref_shares"] == 9700  # 100000 / 10.3 → 9700 股

    assert alert["sell_entry_date"] == "2026-12-03"
    assert [s["code"] for s in alert["sell"]] == ["sh600001"]  # 乙高开 5% 被过滤
    sell = alert["sell"][0]
    assert sell["entry_open"] == 10.1
    assert sell["prev_close"] == 10.2
    assert sell["sell_hint"] == pytest.approx(9.18, abs=0.01)

    msg = alert_mod.build_alert_message(alert)
    assert "`sh600004`" in msg and "10.30" in msg
    assert "`sh600001`" in msg and "9.18" in msg
    assert "今日买入" in msg and "今日卖出" in msg


def test_buy_equally_splits_capital(svc):
    _seed("2026-12-03", [
        _pick("sh600004", "丁", 5, 5, price=10.0),
        _pick("sh600006", "己", 5, 5, price=20.0),
    ])
    alert = svc.build()
    assert len(alert["buy"]) == 2
    # 各 50000；10.3 → 4800 股，20.6 → 2400 股
    assert alert["buy"][0]["ref_shares"] == 4800
    assert alert["buy"][1]["ref_shares"] == 2400


def test_missing_previous_record_gives_no_buy_note(svc):
    _seed("2026-12-02", [_pick("sh600001", "甲", 5, 5)])
    alert = svc.build()
    assert alert["buy"] == []
    assert any("未找到 2026-12-03" in n for n in alert["notes"])
    assert [s["code"] for s in alert["sell"]] == ["sh600001"]


def test_unverified_sell_when_entry_kline_missing(svc):
    _seed("2026-12-02", [_pick("sh600001", "甲", 5, 5)])
    svc._market = FakeMarket({"sh600001": {"2026-12-02": (10.0, 10.0)}})
    alert = svc.build()
    assert len(alert["sell"]) == 1
    assert alert["sell"][0]["unverified"] is True
    msg = alert_mod.build_alert_message(alert)
    assert "行情缺失" in msg


def test_non_trading_day_returns_empty(monkeypatch):
    Base.metadata.drop_all(_engine)
    Base.metadata.create_all(_engine)

    class Saturday(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 5, 9, 0)

    monkeypatch.setattr(alert_mod, "datetime", Saturday)
    svc = alert_mod.StrategyAlertService(
        config={"slot": "pm", "max_gap_pct": 3.0},
        scope=_scope, market=FakeMarket(),
    )
    alert = svc.build()
    assert alert["is_trading_day"] is False
    assert "不是交易日" in alert_mod.build_alert_message(alert)
