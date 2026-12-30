"""通知渠道错误透传与网络超时重试测试"""

import asyncio

import httpx

from app.services.notification.base import NotificationChannel, NotificationMessage
from app.services.notification.manager import NotificationManager, _format_exception
from app.services.notification.pushplus import PushPlusChannel


class _FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FlakyChannel(NotificationChannel):
    """前 N 次抛空消息 ReadTimeout，随后成功或返回业务失败"""

    def __init__(self, fail_times: int = 1, final_ok: bool = True, business_err: str = ""):
        self._fail_times = fail_times
        self._final_ok = final_ok
        self._business_err = business_err
        self.calls = 0

    @property
    def name(self) -> str:
        return "Flaky"

    async def send(self, message: NotificationMessage) -> bool:
        self._clear_error()
        self.calls += 1
        if self.calls <= self._fail_times:
            raise httpx.ReadTimeout("")
        if not self._final_ok:
            return self._fail(self._business_err or "code=900 重复推送")
        return True


def test_format_exception_never_returns_empty_for_empty_timeout():
    assert _format_exception(httpx.ReadTimeout("")) == "ReadTimeout"
    assert _format_exception(ValueError("bad token")) == "ValueError: bad token"


def test_pushplus_captures_api_error_detail(monkeypatch):
    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            return _FakeResponse(200, {"code": 900, "msg": "发送内容重复，请稍后再试"})

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    ch = PushPlusChannel({"token": "tok"})
    ok = asyncio.run(ch.send(NotificationMessage(title="t", content="c")))

    assert ok is False
    assert "code=900" in ch.last_error
    assert "重复" in ch.last_error


def test_manager_retries_timeout_and_succeeds():
    mgr = NotificationManager(config={"enabled": True, "max_retries": 2, "retry_delay_seconds": 0.0})
    ch = _FlakyChannel(fail_times=2, final_ok=True)
    mgr._channels["flaky"] = ch

    results = mgr.notify(title="提醒", content="正文")
    assert results == [("flaky", True, "")]
    assert ch.calls == 3


def test_manager_reports_exception_type_when_retries_exhausted():
    mgr = NotificationManager(config={"enabled": True, "max_retries": 1, "retry_delay_seconds": 0.0})
    ch = _FlakyChannel(fail_times=5, final_ok=True)
    mgr._channels["flaky"] = ch

    results = mgr.notify(title="提醒", content="正文")
    assert len(results) == 1
    name, ok, err = results[0]
    assert name == "flaky" and ok is False
    assert err == "ReadTimeout"
    assert ch.calls == 2


def test_manager_does_not_retry_business_failure_and_forwards_reason():
    mgr = NotificationManager(config={"enabled": True, "max_retries": 2, "retry_delay_seconds": 0.0})
    ch = _FlakyChannel(fail_times=0, final_ok=False, business_err="PushPlus 返回失败 (code=999): token无效")
    mgr._channels["flaky"] = ch

    results = mgr.notify(title="提醒", content="正文")
    assert results == [("flaky", False, "PushPlus 返回失败 (code=999): token无效")]
    assert ch.calls == 1
