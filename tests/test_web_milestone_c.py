"""Milestone C (v0.5.0) 静态资源与版本契约测试"""

from __future__ import annotations

from fastapi.testclient import TestClient

import app as pkg_app
from app.web import api as api_mod


def test_v050_version_and_charts_asset():
    assert pkg_app.__version__ == "0.6.1"

    client = TestClient(api_mod.app)
    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "/static/charts.js" in r_idx.text
    assert "ps-risk-btn" in r_idx.text
    assert "ps-bt-compare" in r_idx.text
    assert "ps-reconcile-table" in r_idx.text
    assert "ps-draft-btn" in r_idx.text
    assert "ops-log-viewer" in r_idx.text
    assert "ops-sync-models-btn" in r_idx.text
    assert "ps-regime-banner" in r_idx.text
    assert "ps-race-table" in r_idx.text
    assert "ps-race-settle-btn" in r_idx.text
    assert 'id="topbar-prefs"' in r_idx.text
    assert 'id="overview-strategy-strip"' in r_idx.text
    for grp in ("market", "strategy", "scan", "settings", "trades", "paper"):
        assert f'data-subtabs="{grp}"' in r_idx.text

    r_js = client.get("/static/charts.js")
    assert r_js.status_code == 200
    assert "renderCandlestick" in r_js.text
    assert "renderMultiLine" in r_js.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["data"]["version"] == "0.6.1"
