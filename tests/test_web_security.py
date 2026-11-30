"""Web 请求来源防护：Host 白名单（防 DNS rebinding）+ 写请求同源 / 会话令牌（防 CSRF）

这里刻意使用 starlette 原生 TestClient（不带 conftest 注入的令牌与本机 Host），
以便验证拦截行为。
"""

import pytest
from starlette.testclient import TestClient as RawTestClient

import app.web.api as api_mod
from app.web import security

LOCAL = "http://127.0.0.1:8765"
TOKEN = {security.TOKEN_HEADER: security.session_token()}


def raw_client(base_url: str = LOCAL) -> RawTestClient:
    return RawTestClient(api_mod.app, base_url=base_url, raise_server_exceptions=False)


# ==================== 纯函数 ====================

@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "LOCALHOST", "[::1]:8765", "127.0.0.1"])
def test_check_host_allows_loopback(host):
    assert security.check_host(host) is None


@pytest.mark.parametrize("host", ["evil.example.com", "evil.example.com:8765", "192.168.1.5:8765", "", None])
def test_check_host_rejects_others(host):
    assert "web.allowed_hosts" in security.check_host(host)


def test_allowed_hosts_from_config(isolate_config):
    isolate_config["web"]["allowed_hosts"] = ["192.168.1.5", "[fe80::1]"]
    assert security.check_host("192.168.1.5:8765") is None
    assert security.check_host("[fe80::1]:8765") is None
    assert security.check_host("192.168.1.6:8765") is not None


def test_explicit_bind_host_is_allowed_but_wildcard_is_not(isolate_config):
    isolate_config["web"]["host"] = "192.168.1.8"
    assert security.check_host("192.168.1.8:8765") is None
    isolate_config["web"]["host"] = "0.0.0.0"
    assert security.check_host("0.0.0.0:8765") is not None


def test_check_write_safe_methods_pass_without_token():
    for method in ("GET", "HEAD", "OPTIONS"):
        assert security.check_write(method, "127.0.0.1:8765", "https://evil.com", "cross-site", None) is None


@pytest.mark.parametrize("origin,site", [
    ("https://evil.com", None),
    ("null", None),
    ("http://127.0.0.1:9999", None),          # 同主机不同端口也不是同源
    ("http://localhost:8765", None),          # 与 Host 不一致
    (None, "cross-site"),
    (None, "same-site"),
])
def test_check_write_rejects_cross_origin_even_with_token(origin, site):
    reason = security.check_write("POST", "127.0.0.1:8765", origin, site, security.session_token())
    assert reason == "拒绝跨站写请求"


def test_check_write_requires_valid_token():
    assert "刷新页面" in security.check_write("POST", "127.0.0.1:8765", None, None, None)
    assert "刷新页面" in security.check_write("POST", "127.0.0.1:8765", None, None, "wrong")
    ok = security.check_write(
        "POST", "127.0.0.1:8765", "http://127.0.0.1:8765", "same-origin", security.session_token(),
    )
    assert ok is None


# ==================== 接入 FastAPI ====================

def test_dns_rebinding_host_is_blocked_for_reads():
    r = raw_client("http://evil.example.com:8765").get("/api/health")
    assert r.status_code == 403
    assert r.json()["ok"] is False


def test_local_host_reads_work_without_token():
    r = raw_client().get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_index_injects_session_token():
    r = raw_client().get("/")
    assert r.status_code == 200
    assert f'<meta name="{security.TOKEN_META_NAME}" content="{security.session_token()}">' in r.text


def test_write_without_token_is_rejected():
    r = raw_client().post("/api/cache/clear-quotes")
    assert r.status_code == 403
    assert "刷新页面" in r.json()["error"]


def test_write_with_token_and_same_origin_passes():
    r = raw_client().post("/api/cache/clear-quotes", headers={
        **TOKEN, "Origin": LOCAL, "Sec-Fetch-Site": "same-origin",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_cross_site_strategy_save_never_touches_disk(isolate_config, tmp_path):
    isolate_config["strategies"]["dir"] = str(tmp_path)
    body = {"filename": "pwn.py", "source": "import os\n", "confirm": True}

    r = raw_client().post("/api/strategies/save", json=body, headers={
        **TOKEN, "Origin": "https://evil.example.com", "Sec-Fetch-Site": "cross-site",
    })
    assert r.status_code == 403
    r = raw_client().post("/api/strategies/save", json=body)
    assert r.status_code == 403
    assert list(tmp_path.iterdir()) == []
