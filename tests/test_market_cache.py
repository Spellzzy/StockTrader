"""K 线缓存"""

import os
import time
from datetime import date, datetime

import pandas as pd

from app.data.market_cache import KlineCache


def _df(start="2024-01-01", n=5) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.bdate_range(start=start, periods=n),
            "close": [10.0 + i for i in range(n)],
        }
    )


def test_put_then_get_returns_same_data(tmp_path):
    cache = KlineCache(enabled=True, cache_dir=str(tmp_path), expire_minutes=30)
    df = _df()

    cache.put(df, "sh600519")
    loaded = cache.get("sh600519")

    assert loaded is not None
    pd.testing.assert_frame_equal(loaded, df)


def test_cache_is_disabled_by_config(tmp_path):
    cache = KlineCache(enabled=False, cache_dir=str(tmp_path))
    cache.put(_df(), "sh600519")

    assert cache.get("sh600519") is None


def test_expired_cache_misses(tmp_path):
    """当日数据在盘中会变化，超过 expire_minutes 即失效"""
    cache = KlineCache(enabled=True, cache_dir=str(tmp_path), expire_minutes=30)
    today = pd.bdate_range(end=date.today(), periods=5)
    cache.put(pd.DataFrame({"date": today, "close": [10.0] * 5}), "sh600519")

    # 把文件 mtime 推到 2 小时前
    path = cache._path("sh600519", "day", "qfq")
    old = time.time() - 7200
    os.utime(path, (old, old))

    assert cache.get("sh600519") is None


def test_historical_data_uses_longer_ttl(tmp_path):
    """最后一根 K 线是历史日期时，缓存有效期放宽到 24 小时"""
    cache = KlineCache(enabled=True, cache_dir=str(tmp_path), expire_minutes=30)
    cache.put(_df(start="2024-01-01"), "sh600519")

    path = cache._path("sh600519", "day", "qfq")
    old = time.time() - 3600  # 1 小时前
    os.utime(path, (old, old))

    assert cache.get("sh600519") is not None


def test_current_data_expires_even_on_weekend(tmp_path, monkeypatch):
    """周末运行时，上一交易日的 K 线仍应按盘中 TTL 过期"""
    from app.domain import calendar as calendar_module

    # 固定"今天"为周六，上一交易日是周五
    saturday = datetime(2026, 10, 31, 10, 0, 0)
    monkeypatch.setattr(
        calendar_module.TradingCalendar, "previous_trading_day",
        lambda self, day=None: date(2026, 10, 30),
    )

    cache = KlineCache(enabled=True, cache_dir=str(tmp_path), expire_minutes=30)
    cache.put(pd.DataFrame({"date": [date(2026, 10, 30)], "close": [10.0]}), "sh600519")

    path = cache._path("sh600519", "day", "qfq")
    # mtime 要相对"模拟的今天"来设，否则跟 now 不在同一时间基准上
    old = saturday.timestamp() - 7200
    os.utime(path, (old, old))

    assert cache.get("sh600519", now=saturday) is None


def test_cache_key_includes_period_and_adjust(tmp_path):
    cache = KlineCache(enabled=True, cache_dir=str(tmp_path))
    cache.put(_df(), "sh600519", period="day", adjust="qfq")

    assert cache.get("sh600519", period="day", adjust="qfq") is not None
    assert cache.get("sh600519", period="week", adjust="qfq") is None
    assert cache.get("sh600519", period="day", adjust="") is None


def test_clear_removes_files(tmp_path):
    cache = KlineCache(enabled=True, cache_dir=str(tmp_path))
    cache.put(_df(), "sh600519")
    cache.put(_df(), "sz000001")

    assert cache.clear("sh600519") == 1
    assert cache.clear() == 1
    assert cache.clear() == 0


def test_invalidate(tmp_path):
    cache = KlineCache(enabled=True, cache_dir=str(tmp_path))
    cache.put(_df(), "sh600519")

    assert cache.invalidate("sh600519") is True
    assert cache.invalidate("sh600519") is False


def test_from_config_reads_cache_section():
    cache = KlineCache.from_config(
        {"cache": {"enabled": False, "dir": "/tmp/x", "expire_minutes": 5}}
    )
    assert cache.enabled is False
    assert cache.expire_minutes == 5


def test_trading_day_cache_without_today_bar_uses_short_ttl(tmp_path, monkeypatch):
    """交易日 15:30，缓存只到上一交易日：缺当日 K 线，不能按 24h 放行"""
    from app.domain import calendar as calendar_module

    friday = datetime(2026, 12, 4, 15, 30)
    monkeypatch.setattr(
        calendar_module.TradingCalendar, "is_trading_day",
        lambda self, day=None: True,
    )
    monkeypatch.setattr(
        calendar_module.TradingCalendar, "previous_trading_day",
        lambda self, day=None: date(2026, 12, 4)
        if day is None or calendar_module._to_date(day) >= date(2026, 12, 4)
        else date(2026, 12, 3),
    )
    cache = KlineCache(enabled=True, cache_dir=str(tmp_path), expire_minutes=30)
    df = pd.DataFrame({"date": [date(2026, 12, 3)], "close": [10.0]})
    assert cache._expire_limit(df, friday) == 30.0


def test_min_date_forces_kline_refresh(tmp_path):
    """复盘指定 min_date 时，缓存未覆盖该日必须重新拉取"""
    from app.services.market_service import MarketService

    class FakeClient:
        def __init__(self):
            self.calls = 0

        def kline(self, code, period, count, adjust):
            self.calls += 1
            nodes = [{
                "date": d.strftime("%Y-%m-%d"), "open": 10 + i * 0.1,
                "last": 10.5 + i * 0.1, "high": 11 + i * 0.1,
                "low": 9 + i * 0.1, "volume": 1000,
            } for i, d in enumerate(pd.bdate_range(end="2026-12-04", periods=15))]
            return {"data": {"nodes": nodes}}

    cache = KlineCache(enabled=True, cache_dir=str(tmp_path), expire_minutes=30)
    old = pd.DataFrame({
        "date": pd.bdate_range(end="2026-12-03", periods=15),
        "close": range(15),
    })
    cache.put(old, "sh600410")
    svc = MarketService(cache=cache)
    client = FakeClient()
    svc.client = client

    cached = svc.get_kline_df("sh600410", count=15)
    assert client.calls == 0 and str(cached["date"].max())[:10] == "2026-12-03"

    fresh = svc.get_kline_df("sh600410", count=15, min_date="2026-12-04")
    assert client.calls == 1 and str(fresh["date"].max())[:10] == "2026-12-04"

    again = svc.get_kline_df("sh600410", count=15, min_date="2026-12-04")
    assert client.calls == 1 and len(again) == 15
