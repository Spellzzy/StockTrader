"""Stage 2 地基重构回归测试：SQLite WAL/Session、Transformer 预测融合、指数跳过与路由拆分"""

import pytest
from sqlalchemy import create_engine, text

from app.ai.predictor_service import PredictorService
from app.db.database import SQLITE_BUSY_TIMEOUT_MS, configure_sqlite_engine, managed_session


def test_sqlite_engine_enables_wal_and_busy_timeout(tmp_path):
    db_file = tmp_path / "wal_check.db"
    engine = create_engine(f"sqlite:///{db_file}")
    configure_sqlite_engine(engine)
    try:
        with engine.connect() as conn:
            journal = conn.execute(text("PRAGMA journal_mode")).scalar()
            timeout = conn.execute(text("PRAGMA busy_timeout")).scalar()
            fk = conn.execute(text("PRAGMA foreign_keys")).scalar()
        assert str(journal).lower() == "wal"
        assert int(timeout) == SQLITE_BUSY_TIMEOUT_MS
        assert int(fk) == 1
    finally:
        engine.dispose()


def test_managed_session_closes_owned_and_keeps_external(monkeypatch):
    events = []

    class _FakeSession:
        def __init__(self, tag):
            self.tag = tag

        def rollback(self):
            events.append((self.tag, "rollback"))

        def close(self):
            events.append((self.tag, "close"))

    monkeypatch.setattr("app.db.database.get_session", lambda: _FakeSession("owned"))

    # 未注入：正常退出时自动关闭
    with managed_session(None) as s:
        assert s.tag == "owned"
    assert events == [("owned", "close")]

    # 未注入：异常时自动回滚并关闭
    events.clear()
    with pytest.raises(RuntimeError):
        with managed_session(None):
            raise RuntimeError("boom")
    assert events == [("owned", "rollback"), ("owned", "close")]

    # 外部注入：不关闭也不干预外层生命周期
    events.clear()
    ext = _FakeSession("external")
    with managed_session(ext) as s:
        assert s is ext
    assert events == []


def test_predictor_fuses_transformer_and_both_dl_architectures(monkeypatch):
    svc = PredictorService()
    monkeypatch.setattr(svc.ml, "predict", lambda code, model_type="xgb", auto_train=False: None)
    monkeypatch.setattr(PredictorService, "has_dl", property(lambda self: True))

    calls = []

    class _FakeDL:
        def __init__(self, available):
            self.available = available

        def predict(self, code, model_type="lstm", auto_train=False):
            calls.append((code, model_type, auto_train))
            return self.available.get(model_type)

    # 仅存在 transformer 时必须真正被加载并产出综合信号
    tf_pred = {"signal_value": 1, "confidence": 80.0, "model_accuracy": 0.55, "signal": "看涨"}
    svc._dl = _FakeDL({"transformer": tf_pred})
    res = svc.predict("sh600519", use_dl=True)
    assert res["dl_transformer"] == tf_pred
    assert res["dl"] == tf_pred
    assert res["combined"]["signal"] == "看涨"
    assert res["combined"]["models_used"] == 1
    assert ("sh600519", "transformer", False) in calls

    # lstm 与 transformer 同时存在时，两者都参与融合
    lstm_pred = {"signal_value": 1, "confidence": 70.0, "model_accuracy": 0.50, "signal": "看涨"}
    svc._dl = _FakeDL({"lstm": lstm_pred, "transformer": tf_pred})
    res_both = svc.predict("sh600519", use_dl=True, dl_arch="both")
    assert res_both["dl_lstm"] == lstm_pred
    assert res_both["dl_transformer"] == tf_pred
    assert res_both["combined"]["models_used"] == 2


def test_predictor_skips_index_codes_without_calling_ml(monkeypatch):
    svc = PredictorService()
    called = []
    monkeypatch.setattr(
        svc.ml,
        "predict",
        lambda code, model_type="xgb", auto_train=False: called.append(code),
    )

    res = svc.predict("sh000001")
    assert res["skipped"] is True
    assert "combined" not in res
    assert called == []

    # 批量扫描同样静默跳过指数
    scan_out = svc.scan(["sh000001", "sz399001"])
    assert scan_out == []
    assert called == []


def test_web_api_mounts_modular_routers():
    from app.web.api import app
    from app.web.routers import ALL_ROUTERS

    assert len(ALL_ROUTERS) >= 8
    paths = {getattr(r, "path", "") for r in app.routes}
    for expected in (
        "/api/health",
        "/api/overview",
        "/api/quote",
        "/api/stock/detail",
        "/api/analysis/summary",
        "/api/backtest/run",
        "/api/lab/signals",
        "/api/write/trade",
        "/api/scan/start",
        "/api/daily-picks",
        "/api/predict",
        "/api/forecast/high",
    ):
        assert expected in paths, f"缺少路由: {expected}"
