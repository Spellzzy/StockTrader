"""每日 Top5 摘选 + 次日表现复盘：服务、报告、API、落盘"""

import json
from contextlib import contextmanager
from datetime import datetime

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
import app.services.daily_pick_service as pick_mod
import app.web.api as api_mod
from app.models.base import Base
from fastapi.testclient import TestClient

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
    """固定「今天」为 2026-12-02（周三），保留 strptime 等类方法"""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 2, 15, 30)


def _hits(n=5):
    return [{
        "code": f"sh60000{i}", "name": f"测试{i}", "side": "buy",
        "price": 10.0 + i, "matched_count": 4 - (i % 3), "total_rules": 5,
        "matched": [["ma_uptrend", "MA20向上"], ["volume_expand", "放量"]],
    } for i in range(1, n + 1)]


class FakeScanService:
    received = []

    def __init__(self, config=None):
        FakeScanService.received.append(config or {})

    def run(self, pool=None, force=False, save=True):
        return {
            "id": 42, "run_date": "2026-12-02", "pool": pool or "all_a",
            "params_hash": "abc123", "universe_count": 5000,
            "star_excluded": 616, "gem_excluded": 1410,
            "candidate_count": 600, "hit_count": 12, "top_n": 5,
            "hits": _hits(8), "duration_seconds": 12.3,
        }


class FakeMarket:
    """按日期给出次日 K 线；missing 里的代码返回不含次日的数据"""

    def __init__(self, missing=()):
        self.missing = set(missing)

    def get_kline_df(self, code, period="day", count=15, adjust="qfq"):
        dates = ["2026-11-27", "2026-11-30", "2026-12-01"]
        rows = []
        for i, d in enumerate(dates):
            base = 10.0 + int(code[-1])
            rows.append({
                "date": pd.Timestamp(d), "open": base + i + 0.2,
                "close": base + i, "high": base + i + 0.5,
                "low": base + i - 0.5, "volume": 1000,
            })
        if code not in self.missing:
            base = 10.0 + int(code[-1])
            rows.append({
                "date": pd.Timestamp("2026-12-02"), "open": base + 3.5,
                "close": base + 3.0, "high": base + 4.0,
                "low": base + 2.5, "volume": 1200,
            })
        return pd.DataFrame(rows)


@pytest.fixture
def svc(monkeypatch):
    Base.metadata.drop_all(_engine)
    Base.metadata.create_all(_engine)
    FakeScanService.received = []
    monkeypatch.setattr(pick_mod, "datetime", FrozenDatetime)
    monkeypatch.setattr(pick_mod.MarketScanService, "__init__", FakeScanService.__init__)
    monkeypatch.setattr(pick_mod.MarketScanService, "run", FakeScanService.run)
    return pick_mod.DailyPickService(
        config={"top_n": 5, "exclude_star": True, "exclude_gem": True},
        scope=_scope, market=FakeMarket(),
    )


def _seed(svc, pick_date="2026-12-01", picks=None):
    """直接写一条待复盘记录，绕过全市场扫描"""
    from app.models.daily_pick import DailyPick

    with _scope() as s:
        s.add(DailyPick(
            pick_date=pick_date,
            status="pending",
            run_id=1, params_hash="abc123", pool="all_a",
            universe_count=5000, star_excluded=616, gem_excluded=1410,
            candidate_count=600, hit_count=5, top_n=5,
            picks_json=json.dumps(picks if picks is not None else _hits(), ensure_ascii=False),
        ))


def test_pick_records_top5_with_both_boards_excluded(svc):
    result = svc.pick()
    assert len(result["picks"]) == 5
    assert result["star_excluded"] == 616 and result["gem_excluded"] == 1410
    cfg = FakeScanService.received[-1]
    assert cfg["exclude_star"] is True and cfg["exclude_gem"] is True
    assert cfg["top_n"] == 5 and cfg["pool"] == "all_a"
    assert svc.latest()["pick_date"] == "2026-12-02"


def test_pick_is_idempotent_within_same_day(svc):
    svc.pick()
    assert len(FakeScanService.received) == 1
    again = svc.pick()
    assert again["cached"] is True
    assert len(FakeScanService.received) == 1
    assert len(svc.list_records()) == 1


def test_review_computes_open_close_and_win_rate(svc):
    _seed(svc)
    done = svc.review_pending()
    assert len(done) == 1
    row = svc.list_records()[0]
    assert row["status"] == "reviewed"
    assert row["review_date"] == "2026-12-02"
    items = row["review"]["items"]
    assert len(items) == 5
    assert all(i["close_pct"] > 0 for i in items)     # 次日收盘均高于基准
    assert row["up_count"] == 5 and row["win_rate"] == 100.0
    assert row["avg_close_pct"] == pytest.approx(
        sum(i["close_pct"] for i in items) / 5, abs=0.01
    )
    assert svc.review_pending() == []                 # 幂等，不重复复盘


def test_review_uses_pick_day_close_from_same_qfq_series(svc):
    _seed(svc, picks=[_hits(1)[0]])
    svc.review_pending()
    item = svc.list_records()[0]["review"]["items"][0]
    # 基准取 2026-12-01 那根 close = 13.0（而不是快照 price=11.0）
    assert item["base_price"] == 13.0
    assert item["next_close"] == 14.0                # 2026-12-02 那根 close
    assert item["open_pct"] == pytest.approx((14.5 / 13.0 - 1) * 100, abs=0.01)


def test_missing_next_day_data_keeps_pending(svc):
    _seed(svc, picks=[{"code": c, "name": n, "price": 10.0}
                      for c, n in [("sh600001", "甲"), ("sh600002", "乙")]])
    svc._market = FakeMarket(missing={"sh600001", "sh600002"})
    assert svc.review_pending() == []
    row = svc.list_records()[0]
    assert row["status"] == "pending" and row["review_json"] is None
    svc._market = FakeMarket()
    assert len(svc.review_pending()) == 1


def test_partial_missing_data_only_counts_valid(svc):
    picks = [{"code": "sh600001", "name": "甲", "price": 11.0},
             {"code": "sh600002", "name": "乙", "price": 12.0}]
    _seed(svc, picks=picks)
    svc._market = FakeMarket(missing={"sh600001"})
    done = svc.review_pending()
    summary = done[0]["review"]["summary"]
    assert summary["valid_count"] == 1 and summary["total_count"] == 2
    assert done[0]["review"]["items"][0]["close_pct"] is None


def test_next_trading_day_skips_weekend():
    # 2026-11-27 是周五，下一交易日应为 11-30 周一
    assert pick_mod.DailyPickService._expected_review_date("2026-11-27") == "2026-11-30"
    assert pick_mod.DailyPickService._expected_review_date("2026-12-01") == "2026-12-02"


def test_review_not_due_yet_keeps_pending(svc):
    # 摘选日就是今天，次日尚未到来
    _seed(svc, pick_date="2026-12-02")
    assert svc.review_pending() == []
    assert svc.list_records()[0]["status"] == "pending"


def test_empty_picks_are_reviewed_without_retry(svc):
    _seed(svc, picks=[])
    done = svc.review_pending()
    assert len(done) == 1
    assert done[0]["review"]["summary"]["total_count"] == 0
    assert svc.review_pending() == []


def test_review_dry_run_does_not_write(svc):
    _seed(svc)
    done = svc.review_pending(dry_run=True)
    assert len(done) == 1 and done[0]["status"] == "reviewed"
    assert svc.list_records()[0]["status"] == "pending"   # 未回填
    assert len(svc.review_pending()) == 1                  # 正式跑仍会复盘


def test_reports_render_both_sections(svc):
    from app.services.daily_pick_service import build_pick_report, build_review_report

    pick = svc.pick()
    assert "今日全 A 摘选" in build_pick_report(pick) and "sh600001" in build_pick_report(pick)
    _seed(svc)
    done = svc.review_pending()[0]
    text = build_review_report(done)
    assert "上一期表现复盘" in text and "平均收盘" in text and "sh600001" in text


def test_script_persists_utf8_reports(svc, tmp_path):
    from scripts.scheduled_daily_pick import build_message, persist

    pick = svc.pick()
    _seed(svc)
    reviews = svc.review_pending()
    paths = persist(reviews, pick, build_message(reviews, pick), str(tmp_path))
    md = open(paths["markdown"], "rb").read()
    assert not md.startswith(b"\xef\xbb\xbf")
    assert "复盘".encode("utf-8") in md
    snapshot = json.loads(open(paths["json"], encoding="utf-8").read())
    assert len(snapshot["reviews"]) == 1 and snapshot["pick"]["pick_date"] == "2026-12-02"


@pytest.fixture
def web_client():
    return TestClient(api_mod.app, raise_server_exceptions=False)


def test_review_only_report_does_not_overwrite_pick_report(svc, tmp_path):
    from scripts.scheduled_daily_pick import build_message, persist

    pick = svc.pick()
    _seed(svc)
    reviews = svc.review_pending()
    full = persist(reviews, pick, build_message(reviews, pick), str(tmp_path))
    review_only = persist(reviews, {}, build_message(reviews, {}), str(tmp_path))
    assert full["markdown"] != review_only["markdown"]
    assert "_review.md" in review_only["markdown"]
    assert "复盘".encode("utf-8") in open(full["markdown"], "rb").read()


def test_persist_skips_when_nothing_to_report(tmp_path):
    from scripts.scheduled_daily_pick import persist

    assert persist([], {}, "", str(tmp_path)) == {}
    assert list(tmp_path.iterdir()) == []


def test_web_api_lists_and_details(web_client, monkeypatch, svc):
    _seed(svc)
    svc.review_pending()
    rows = svc.list_records()

    monkeypatch.setattr("app.services.daily_pick_service.DailyPickService.list_records",
                        lambda self, limit=20: rows)
    monkeypatch.setattr("app.services.daily_pick_service.DailyPickService.get_record",
                        lambda self, rid: rows[0] if rid == rows[0]["id"] else None)

    r = web_client.get("/api/daily-picks")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["rows"][0]["review_date"] == "2026-12-02"
    assert data["rows"][0]["win_rate"] == 100.0

    r = web_client.get(f"/api/daily-pick/{rows[0]['id']}")
    assert r.status_code == 200
    assert len(r.json()["data"]["record"]["review"]["items"]) == 5
    assert web_client.get("/api/daily-pick/999999").status_code == 404
