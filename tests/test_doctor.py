"""环境自检（stock-ai doctor / Web 总览引导）回归测试

不读写用户真实数据库：把 PROJECT_ROOT、数据库路径与配置都隔离到 tmp_path。
"""

import copy

import pytest

import app.config as config_mod


@pytest.fixture
def doctor_env(tmp_path, monkeypatch):
    import app.services.doctor_service as doctor

    cfg = copy.deepcopy(config_mod.get_config())
    cfg["ai"]["model"]["save_dir"] = str(tmp_path / "models")
    monkeypatch.setattr(doctor, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(doctor, "get_db_path", lambda: str(tmp_path / "missing.db"))
    monkeypatch.setattr(doctor, "get_config", lambda: cfg)
    return doctor


def test_run_checks_returns_stable_structure(doctor_env):
    result = doctor_env.run_checks()

    assert set(result) == {"ready", "checks", "data", "steps"}
    ids = {c["id"] for c in result["checks"]}
    assert {"config_file", "stock_data", "database", "migration", "llm_key", "push"} <= ids
    assert all(c["status"] in {"ok", "warn", "fail", "info"} for c in result["checks"])
    assert set(result["data"]) == {"watchlist", "trades", "alerts", "reports", "models"}
    assert all(value == 0 for value in result["data"].values())


def test_build_steps_orders_by_user_journey(doctor_env):
    checks_warn = [
        {"id": "config_file", "status": "warn"},
        {"id": "stock_data", "status": "ok"},
        {"id": "migration", "status": "ok"},
    ]
    empty = {"watchlist": 0, "trades": 0, "reports": 0, "models": 0}
    steps = doctor_env.build_steps(checks_warn, empty)

    assert [s["id"] for s in steps] == ["config", "watchlist", "trades", "reports", "models"]
    assert steps[-1]["optional"] is True
    assert all(s["cmd"] and s["tab"] for s in steps)

    checks_ok = [dict(c, status="ok") for c in checks_warn]
    filled = {"watchlist": 1, "trades": 1, "reports": 1, "models": 1}
    assert doctor_env.build_steps(checks_ok, filled) == []


def test_onboarding_api_returns_only_required_steps(doctor_env):
    from fastapi.testclient import TestClient

    from app.web.api import app

    resp = TestClient(app).get("/api/onboarding")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ok"] is True

    data = payload["data"]
    assert data["pending"] == len(data["steps"])
    assert all(not step["optional"] for step in data["steps"])
    assert all(step["cmd"] and step["tab"] for step in data["steps"])


def test_doctor_is_registered_and_indexed():
    import app.cli as cli
    from app.commands.index import CATEGORIES

    assert "doctor" in {c.name for c in cli.app.registered_commands}
    assert any(name == "doctor" for _, items in CATEGORIES for name, _ in items)


def test_holiday_check_warns_when_year_or_next_year_missing():
    from datetime import date

    from app.services.doctor_service import OK, WARN, _check_holidays

    cfg_2026_only = {"market": {"holidays": ["2026-01-01", "2026-10-07"]}}
    # 12 月时必须同时覆盖次年
    res_dec = _check_holidays(cfg_2026_only, today=date(2026, 12, 30))
    assert res_dec["status"] == WARN
    assert "2027 年" in res_dec["message"]

    # 非 12 月只校验当年
    res_jun = _check_holidays(cfg_2026_only, today=date(2026, 6, 15))
    assert res_jun["status"] == OK

    # 补齐次年后 12 月也通过
    cfg_both = {"market": {"holidays": ["2026-01-01", "2027-01-01"]}}
    res_ok = _check_holidays(cfg_both, today=date(2026, 12, 30))
    assert res_ok["status"] == OK
