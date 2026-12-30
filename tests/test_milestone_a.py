"""Milestone A (v0.3.x) 测试：模型周度补训、全A扫描重试、股票池加载、日志读取与运维后台任务"""

from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.portfolio import PortfolioRecord
from app.models.stock import Stock
from app.services import ops_service, pool_loader
from app.services.market_scan_service import MarketScanService
from app.services.model_sync_service import ModelSyncService
from app.web import api as api_mod
from app.web.ops_tasks import OpsTaskManager


def _make_scope(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'sync.db'}")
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


# ==================== ModelSyncService ====================


def test_model_sync_plan_and_apply(tmp_path):
    scope = _make_scope(tmp_path)
    with scope() as s:
        s.add(Stock(code="sh600519", name="贵州茅台", market="sh", is_watched=True))
        s.add(Stock(code="sz000001", name="平安银行", market="sz", is_watched=True))
        s.add(Stock(code="sh000001", name="上证指数", market="sh", is_watched=True))  # 指数应被跳过
        s.add(PortfolioRecord(stock_code="sz300750", stock_name="宁德时代", market="sz", quantity=100, avg_cost=200.0))

    ml_dir = tmp_path / "models" / "ml"
    ml_dir.mkdir(parents=True)
    now = datetime(2026, 12, 30, 10, 0, 0)

    # sh600519: 有效期内；sz000001: 超过 30 天；sz300750: 缺失
    fresh = ml_dir / "sh600519_rf_20261220.joblib"
    fresh.write_bytes(b"ok")
    os.utime(fresh, ((now - timedelta(days=5)).timestamp(),) * 2)

    stale = ml_dir / "sz000001_rf_20261101.joblib"
    stale.write_bytes(b"old")
    os.utime(stale, ((now - timedelta(days=45)).timestamp(),) * 2)

    cfg = {"ai": {"model": {"save_dir": str(tmp_path / "models"), "expire_days": 30}}}
    fake_predictor = MagicMock()

    def _train(code, use_dl=False):
        if code == "sz000001":
            raise RuntimeError("模拟训练失败")
        return {"ml": {"rf": {"accuracy": 0.62}, "xgb": {"accuracy": 0.65}}}

    fake_predictor.train.side_effect = _train
    fake_gc = MagicMock()
    fake_gc.run.return_value = {"deleted_files": 2, "deleted_bytes": 4096, "web_writes_rows": 0}

    svc = ModelSyncService(config=cfg, scope=scope, predictor=fake_predictor, maintenance=fake_gc)
    assert svc.active_targets() == ["sh600519", "sz000001", "sz300750"]

    dry = svc.sync(apply=False, now=now)
    assert dry["dry_run"] is True
    assert dry["missing"] == ["sz300750"]
    assert dry["expired"] == ["sz000001"]
    assert dry["up_to_date"] == ["sh600519"]
    assert dry["queue"] == ["sz300750", "sz000001"]
    fake_predictor.train.assert_not_called()

    progress_events = []
    res = svc.sync(
        apply=True,
        include_expired=True,
        run_gc=True,
        progress_cb=lambda d, t, m: progress_events.append((d, t, m)),
        now=now,
    )
    assert res["dry_run"] is False
    assert len(res["trained"]) == 1 and res["trained"][0]["code"] == "sz300750"
    assert len(res["failed"]) == 1 and res["failed"][0]["code"] == "sz000001"
    assert res["gc"]["deleted_files"] == 2
    assert len(progress_events) >= 2
    fake_gc.run.assert_called_once_with(apply=True)


# ==================== MarketScanService 批次重试 ====================


def test_market_scan_prefilter_retries_transient_error():
    svc = MarketScanService(config={"batch_size": 2, "batch_retries": 2, "retry_delay_seconds": 0.0})
    calls = {"n": 0}

    def flaky_quote(*codes):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient network glitch")
        return {
            c: {
                "name": "测试股",
                "price": 15.0,
                "amount": 5000.0,
                "volume": 100000,
                "change_percent": 1.2,
                "turnover": 2.5,
            }
            for c in codes
        }

    svc.client = MagicMock()
    svc.client.quote.side_effect = flaky_quote

    selected, stats = svc.prefilter(["sh600519", "sz000001"])
    assert set(selected) == {"sh600519", "sz000001"}
    assert stats["retried_batches"] == 1
    assert stats["failed_batches"] == 0


def test_market_scan_prefilter_records_failed_batch():
    svc = MarketScanService(config={"batch_size": 2, "batch_retries": 1, "retry_delay_seconds": 0.0})
    svc.client = MagicMock()
    svc.client.quote.side_effect = RuntimeError("always fails")

    selected, stats = svc.prefilter(["sh600519", "sz000001"])
    assert selected == []
    assert stats["failed_batches"] == 1


# ==================== pool_loader ====================


def test_pool_loader_candidates_cache_and_build(tmp_path, monkeypatch):
    candidates = pool_loader._generate_candidates()
    assert "sh600000" in candidates
    assert "sh688000" in candidates
    assert "sz000001" in candidates
    assert "sz300001" in candidates

    monkeypatch.setattr(pool_loader, "get_config", lambda: {"cache": {"dir": str(tmp_path)}})
    assert pool_loader.load_cache() is None

    pool_loader.save_cache([{"code": "sh600519", "name": "贵州茅台"}])
    cached = pool_loader.load_cache(max_age_days=7)
    assert cached == [{"code": "sh600519", "name": "贵州茅台"}]
    assert pool_loader.get_all_a_name_map() == {"sh600519": "贵州茅台"}
    assert pool_loader.get_cache_info()["count"] == 1

    # 过期缓存返回 None
    p = tmp_path / "all_a_codes.json"
    old_payload = json.loads(p.read_text(encoding="utf-8"))
    old_payload["updated_at"] = int((datetime.now() - timedelta(days=30)).timestamp())
    p.write_text(json.dumps(old_payload), encoding="utf-8")
    assert pool_loader.load_cache(max_age_days=7) is None

    # 探活过滤退市、0 成交停牌和 ST
    monkeypatch.setattr(
        pool_loader,
        "_generate_candidates",
        lambda: ["sh600519", "sh600001", "sz000002", "sz000003"],
    )
    fake_client = MagicMock()
    fake_client.quote.return_value = {
        "sh600519": {"name": "贵州茅台", "prev_close": 1500.0, "open": 1501.0, "price": 1510.0, "volume": 1000},
        "sh600001": {"name": "某某退市", "prev_close": 1.0, "open": 1.0, "price": 1.0, "volume": 10},
        "sz000002": {"name": "停牌股", "prev_close": 10.0, "open": 0, "price": 10.0, "volume": 0},
        "sz000003": {"name": "*ST测试", "prev_close": 3.0, "open": 3.0, "price": 3.05, "volume": 500},
    }
    monkeypatch.setattr(pool_loader, "StockDataClient", lambda: fake_client)

    built = pool_loader.build_all_a_codes(batch_size=10, exclude_delisted=True, exclude_st=True)
    assert built == [{"code": "sh600519", "name": "贵州茅台"}]


# ==================== ops_service.read_log_tail & OpsTaskManager ====================


def test_read_log_tail_and_traversal_guard(tmp_path):
    log = tmp_path / "daily_pick_20261230.log"
    log.write_text("\n".join(f"line-{i}" for i in range(1, 51)), encoding="utf-8")

    res = ops_service.read_log_tail("daily_pick_20261230.log", lines=15, log_dir=tmp_path)
    assert res["total_lines"] == 50
    assert res["shown_lines"] == 15
    assert res["content"].startswith("line-36")
    assert res["content"].endswith("line-50")

    for bad in ("../config.yaml", "sub/a.log", ".hidden.log", "notes.txt", ""):
        with pytest.raises(ValueError):
            ops_service.read_log_tail(bad, log_dir=tmp_path)

    with pytest.raises(FileNotFoundError):
        ops_service.read_log_tail("missing.log", log_dir=tmp_path)


def test_ops_task_manager_single_flight():
    mgr = OpsTaskManager()
    gate = threading.Event()

    def slow_job(task):
        task.progress = 50
        gate.wait(timeout=3)
        return {"ok": True}

    first = mgr.start("daily_pick", "测试补跑", slow_job)
    assert first["already_running"] is False

    second = mgr.start("model_sync", "并发任务", lambda t: {})
    assert second["already_running"] is True
    assert second["task_id"] == first["task_id"]

    gate.set()
    for _ in range(50):
        st = mgr.get(first["task_id"])
        if st and st["status"] == "done":
            break
        time.sleep(0.02)
    assert mgr.get(first["task_id"])["status"] == "done"
    assert mgr.get(first["task_id"])["result"] == {"ok": True}


# ==================== Web Ops 路由 ====================


def test_web_ops_logs_and_task_routes(tmp_path, monkeypatch):
    from app.db.database import init_db

    db_path = tmp_path / "web_ops.db"
    engine = create_engine(f"sqlite:///{db_path}")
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

    init_db()
    monkeypatch.setattr(api_mod, "WRITE_SCOPE", scope)

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "stock-ai.log").write_text("hello\nworld\n", encoding="utf-8")
    orig_read_tail = ops_service.read_log_tail
    monkeypatch.setattr(
        ops_service,
        "read_log_tail",
        lambda name, lines=120: orig_read_tail(name, lines=lines, log_dir=log_dir),
    )

    client = TestClient(api_mod.app)
    r = client.get("/api/ops/logs/stock-ai.log")
    assert r.status_code == 200
    assert "world" in r.json()["data"]["content"]

    r_bad = client.get("/api/ops/logs/secret.txt")
    assert r_bad.status_code == 400

    r_st = client.get("/api/ops/task/status")
    assert r_st.status_code == 200
    assert "task" in r_st.json()["data"]

    # 未带 confirm 必须被拦
    r_no_confirm = client.post(
        "/api/write/ops/test-notify",
        json={"confirm": False, "client_id": "client-ops-0001"},
    )
    assert r_no_confirm.status_code in (400, 422)

    # 正常启动后台模型补训任务（mock ModelSyncService）
    import app.services.model_sync_service as ms_mod

    fake_sync = MagicMock()
    fake_sync.sync.return_value = {"trained": [{"code": "sh600519"}], "failed": [], "gc": None}
    monkeypatch.setattr(ms_mod, "ModelSyncService", lambda: fake_sync)

    r_sync = client.post(
        "/api/write/ops/sync-models",
        json={"confirm": True, "client_id": "client-ops-sync-0001", "max_count": 3},
    )
    assert r_sync.status_code == 200
    assert r_sync.json()["data"]["result"]["task_id"]
