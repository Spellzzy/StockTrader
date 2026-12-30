"""Stage 3 核心闭环产品化测试：5/5 策略 API/CLI + 运维健康快照 + Web 页面骨架"""

import json
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
import app.web.api as api_mod
from app.models.base import Base
from app.services.ops_service import classify_task_result, collect_recent_logs


@pytest.fixture
def isolated_writes(monkeypatch):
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

    monkeypatch.setattr(api_mod, "WRITE_SCOPE", scope)
    return scope


def test_classify_task_result_mappings():
    assert classify_task_result(0)[0] == "ok"
    assert classify_task_result(267009)[0] == "running"
    assert classify_task_result(267011)[0] == "pending"
    status, text = classify_task_result(3221225786)
    assert status == "error" and "0xC000013A" in text
    assert classify_task_result(1)[0] == "error"


def test_collect_recent_logs_counts_errors_and_warnings(tmp_path):
    (tmp_path / "digest_20261229.log").write_text("2026-12-29 INFO ok\n", encoding="utf-8")
    (tmp_path / "digest_20261230.log").write_text(
        "2026-12-30 INFO start\n2026-12-30 WARNING warn1\n2026-12-30 ERROR ❌ push failed\n",
        encoding="utf-8",
    )
    (tmp_path / "stock-ai.log").write_text("main ok\n", encoding="utf-8")

    items = {x["key"]: x for x in collect_recent_logs(log_dir=tmp_path)}
    assert items["digest"]["file"] == "digest_20261230.log"
    assert items["digest"]["errors"] == 1
    assert items["digest"]["warnings"] == 1
    assert "push failed" in items["digest"]["last_error"]
    assert items["main"]["file"] == "stock-ai.log"
    assert items["strategy_alert"]["file"] == ""


def test_ops_health_and_gc_write_endpoints(monkeypatch, isolated_writes):
    monkeypatch.setattr(
        "app.services.ops_service.collect_ops_health",
        lambda: {
            "generated_at": "2026-12-30T19:00:00",
            "tasks": {"supported": True, "tasks": []},
            "logs": [],
            "storage": {
                "total_files": 2, "total_bytes": 1024, "web_writes_rows": 1,
                "categories": {}, "expired_active_models": [], "missing_watched_models": [],
            },
            "doctor": {"ready": True, "checks": []},
        },
    )
    monkeypatch.setattr(
        "app.services.maintenance_service.MaintenanceService.run",
        lambda self, **kw: {
            "dry_run": not kw.get("apply", False),
            "deleted_files": 2, "deleted_bytes": 1024, "web_writes_rows": 1,
        },
    )

    client = TestClient(api_mod.app)
    r = client.get("/api/ops/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["data"]["storage"]["total_files"] == 2

    # 未勾选 confirm 必须被拒绝
    r_reject = client.post("/api/write/gc", json={"confirm": False, "client_id": "gc-test-0001"})
    assert r_reject.status_code == 400

    # 确认后成功执行，重复 client_id 幂等返回缓存结果
    r_ok = client.post("/api/write/gc", json={"confirm": True, "client_id": "gc-test-0002"})
    assert r_ok.status_code == 200
    assert r_ok.json()["data"]["cached"] is False
    assert r_ok.json()["data"]["result"]["deleted_files"] == 2

    r_dup = client.post("/api/write/gc", json={"confirm": True, "client_id": "gc-test-0002"})
    assert r_dup.status_code == 200
    assert r_dup.json()["data"]["cached"] is True


def test_pick_strategy_endpoints(monkeypatch, tmp_path, isolated_writes):
    state_file = tmp_path / "pick_strategy_account.json"
    state_file.write_text(json.dumps({
        "initial_cash": 100000.0,
        "cash": 105000.0,
        "registered": ["2026-12-20:pm"],
        "pending": [],
        "trades": [{
            "pick_date": "2026-12-20", "entry_date": "2026-12-21", "exit_date": "2026-12-22",
            "code": "sh600519", "name": "茅台", "signal_close": 10.0,
            "entry_open": 10.1, "exit_open": 10.6, "gap_pct": 1.0,
            "shares": 1000, "cost": 10105.0, "proceeds": 10584.4,
            "pnl": 479.4, "return_pct": 4.74, "buy_commission": 5.0,
            "sell_commission": 5.0, "tax": 10.6,
        }],
        "equity": [{"pick_date": "2026-12-20", "equity": 105000.0, "pnl": 5000.0}],
        "updated_at": "2026-12-22T15:40:00",
    }, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr("app.services.pick_strategy_service.get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "app.services.strategy_alert_service.StrategyAlertService.build",
        lambda self, now=None: {
            "date": "2026-12-30", "is_trading_day": True, "capital": 100000.0,
            "max_gap_pct": 3.0, "buy_signal_date": "2026-12-29",
            "sell_signal_date": "2026-12-28", "sell_entry_date": "2026-12-29",
            "buy": [{"code": "sh600519", "name": "茅台", "signal_close": 10.0,
                     "buy_limit": 10.3, "ref_budget": 100000.0, "ref_shares": 9700}],
            "sell": [], "notes": [],
        },
    )
    monkeypatch.setattr(
        "app.services.pick_strategy_service.PickStrategyService.backtest",
        lambda self: {
            "initial_cash": 100000.0, "final_equity": 106000.0, "total_return_pct": 6.0,
            "max_drawdown_pct": -1.5, "trade_count": 2, "win_count": 2, "win_rate": 100.0,
            "profit_loss_ratio": 0.0, "total_commission": 20.0, "total_tax": 20.0,
            "skipped_gap": 0, "skipped_lot": 0, "days": [], "trades": [], "pending": [],
        },
    )
    monkeypatch.setattr(
        "app.services.pick_strategy_service.PickStrategyService.track",
        lambda self, **kw: {"new_registered": 1, "new_trades": [], "trade_count": 1},
    )

    client = TestClient(api_mod.app)

    r_sum = client.get("/api/pick-strategy/summary")
    assert r_sum.status_code == 200
    d_sum = r_sum.json()["data"]
    assert d_sum["state_exists"] is True
    assert d_sum["metrics"]["final_equity"] == 105000.0
    assert len(d_sum["trades"]) == 1

    r_alert = client.get("/api/pick-strategy/alert")
    assert r_alert.status_code == 200
    d_alert = r_alert.json()["data"]
    assert d_alert["buy"][0]["code"] == "sh600519"
    assert "策略操作提醒" in d_alert["markdown"]

    r_bt = client.post("/api/pick-strategy/backtest", json={"slot": "pm", "max_gap_pct": 3.0})
    assert r_bt.status_code == 200
    assert r_bt.json()["data"]["total_return_pct"] == 6.0

    r_tr_no = client.post("/api/write/pick-strategy/track", json={"confirm": False, "client_id": "ps-tr-0001"})
    assert r_tr_no.status_code == 400

    r_tr_ok = client.post("/api/write/pick-strategy/track", json={"confirm": True, "client_id": "ps-tr-0002"})
    assert r_tr_ok.status_code == 200
    assert r_tr_ok.json()["data"]["result"]["new_registered"] == 1


def test_stage3_cli_commands_and_html_markers():
    import app.cli as cli
    from app.commands.index import CATEGORIES

    registered = {c.name for c in cli.app.registered_commands}
    for cmd in ("pick-bt", "pick-track", "pick-alert", "gc"):
        assert cmd in registered
    assert any("pick-bt" in name for _, items in CATEGORIES for name, _ in items)

    html = TestClient(api_mod.app).get("/").text
    for marker in (
        'data-tab="strategy"',
        'id="panel-strategy"',
        '/static/pick_strategy.js',
        'id="ops-tasks"',
        'id="ops-gc-btn"',
    ):
        assert marker in html, f"首页缺少 {marker}"


def test_settings_detects_nested_pushplus_token_and_masks_it():
    import app.config as config_mod

    config_mod._config["notification"] = {
        "channels": {"pushplus": {"enabled": True, "token": "SECRET_PP_NESTED"}}
    }
    r = TestClient(api_mod.app).get("/api/settings")
    assert r.status_code == 200
    assert "SECRET_PP_NESTED" not in r.text
    rows = r.json()["data"]["rows"]
    pp = next(x for x in rows if x["key"] == "notification.channels.pushplus.token")
    assert pp["value"] == "已配置"
    assert pp["env_key"] == "STOCK_AI_NOTIFICATION__CHANNELS__PUSHPLUS__TOKEN"
