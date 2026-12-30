"""PushPlus 推送渠道

官网: https://www.pushplus.plus
免费额度: 200条/天
"""

import httpx

from app.services.notification.base import NotificationChannel, NotificationMessage


class PushPlusChannel(NotificationChannel):
    """PushPlus 微信推送"""

    def __init__(self, config: dict):
        self._token = config.get("token", "")
        if not self._token:
            raise ValueError("PushPlus token 未配置")

    @property
    def name(self) -> str:
        return "PushPlus"

    async def send(self, message: NotificationMessage) -> bool:
        """通过 PushPlus API 发送消息"""
        self._clear_error()
        url = "https://www.pushplus.plus/send"
        payload = {
            "token": self._token,
            "title": message.title,
            "content": message.markdown,
            "template": "markdown",
        }

        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(url, json=payload)
            try:
                result = resp.json()
            except ValueError:
                return self._fail(f"HTTP {resp.status_code} 非 JSON 响应: {resp.text[:160]}")
            # PushPlus 返回 {"code": 200, "msg": "请求成功", ...}
            if result.get("code") == 200:
                return True
            msg = result.get("msg") or result.get("data") or resp.text[:160]
            return self._fail(f"PushPlus 返回失败 (HTTP {resp.status_code}, code={result.get('code')}): {msg}")
