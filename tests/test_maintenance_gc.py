"""存储巡检与垃圾清理服务（stock-ai gc）测试"""

import os
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.models.base import Base
from app.models.portfolio import PortfolioRecord
from app.models.stock import Stock
from app.models.web_write import WebWriteRecord
from app.services.maintenance_service import MaintenanceService


def _touch(path, mtime: datetime, size: int = 16):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    ts = mtime.timestamp()
    os.utime(path, (ts, ts))
    return path


def test_maintenance_gc_dry_run_and_apply(tmp_path):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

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

    now = datetime(2026, 12, 30, 18, 0)
    old_45d = now - timedelta(days=45)
    old_20d = now - timedelta(days=20)
    fresh_2d = now - timedelta(days=2)

    with scope() as s:
        s.add(Stock(code="sh600519", name="茅台", market="A", is_watched=True))
        s.add(Stock(code="sz000001", name="平安银行", market="A", is_watched=True))
        s.add(Stock(code="sh000001", name="上证指数", market="A", is_watched=True))
        s.add(PortfolioRecord(stock_code="sh601318", stock_name="中国平安", market="A", quantity=100))
        s.add(WebWriteRecord(
            client_id="old-done-1234", endpoint="trade", payload_hash="h1",
            status="done", updated_at=old_45d,
        ))
        s.add(WebWriteRecord(
            client_id="old-pending-1234", endpoint="trade", payload_hash="h2",
            status="pending", updated_at=old_45d,
        ))
        s.add(WebWriteRecord(
            client_id="fresh-done-1234", endpoint="trade", payload_hash="h3",
            status="done", updated_at=fresh_2d,
        ))

    model_dir = tmp_path / "models"
    cache_dir = tmp_path / "cache"
    log_dir = tmp_path / "logs"
    report_dir = tmp_path / "reports"

    # 活跃自选股：旧版会被清，新版保留；持仓股超期但保留并告警；孤儿和指数会被清
    old_ver = _touch(model_dir / "ml" / "sh600519_xgb_20261101_000000.joblib", old_45d, 100)
    new_ver = _touch(model_dir / "ml" / "sh600519_xgb_20261228_000000.joblib", fresh_2d, 120)
    expired_holding = _touch(model_dir / "ml" / "sh601318_rf_20261101_000000.joblib", old_45d, 100)
    orphan = _touch(model_dir / "ml" / "sz002555_xgb_20261220_000000.joblib", fresh_2d, 100)
    idx_model = _touch(model_dir / "ml" / "sh000001_rf_20261220_000000.joblib", fresh_2d, 100)

    old_cache = _touch(cache_dir / "kline" / "sh600519_day_qfq.joblib", old_20d, 50)
    fresh_cache = _touch(cache_dir / "kline" / "sz000001_day_qfq.joblib", fresh_2d, 50)

    old_log = _touch(log_dir / "digest_20261101.log", old_45d, 30)
    fresh_log = _touch(log_dir / "digest_20261229.log", fresh_2d, 30)
    main_log = _touch(log_dir / "stock-ai.log", old_45d, 30)

    old_report = _touch(report_dir / "digest_20261101.md", old_45d, 40)

    cfg = {
        "ai": {"model": {"save_dir": str(model_dir), "expire_days": 30}},
        "cache": {"dir": str(cache_dir)},
    }
    svc = MaintenanceService(config=cfg, scope=scope, log_dir=log_dir, report_dir=report_dir)

    # 1. 默认 dry-run：统计准确但不删任何文件或数据库记录
    preview = svc.run(apply=False, now=now)
    assert preview["dry_run"] is True
    assert preview["categories"]["models"]["count"] == 3  # old_ver + orphan + idx_model
    assert preview["categories"]["cache"]["count"] == 1
    assert preview["categories"]["logs"]["count"] == 1
    assert preview["categories"]["reports"]["count"] == 0
    assert preview["web_writes_rows"] == 1
    assert preview["expired_active_models"] == ["sh601318"]
    # sz000001 缺模型，sh000001 指数不应被算作缺模型
    assert preview["missing_watched_models"] == ["sz000001"]
    assert all(p.exists() for p in (old_ver, orphan, idx_model, old_cache, old_log, old_report))

    # 2. apply=True：只删目标，保留活跃新版、主日志、报告和未超期/pending 审计
    applied = svc.run(apply=True, now=now)
    assert applied["dry_run"] is False
    assert applied["deleted_files"] == 5
    assert not old_ver.exists()
    assert not orphan.exists()
    assert not idx_model.exists()
    assert not old_cache.exists()
    assert not old_log.exists()
    assert new_ver.exists()
    assert expired_holding.exists()
    assert fresh_cache.exists()
    assert fresh_log.exists()
    assert main_log.exists()
    assert old_report.exists()

    with scope() as s:
        remaining_ids = set(s.execute(select(WebWriteRecord.client_id)).scalars().all())
    assert remaining_ids == {"old-pending-1234", "fresh-done-1234"}


def test_gc_command_registered_and_indexed():
    import app.cli as cli
    from app.commands.index import CATEGORIES

    assert "gc" in {c.name for c in cli.app.registered_commands}
    assert any(name == "gc" for _, items in CATEGORIES for name, _ in items)
