"""Server酱 (ServerChan) 推送渠道

官网: https://sct.ftqq.com
免费额度: 5条/天
"""

import httpx

from app.services.notification.base import NotificationChannel, NotificationMessage


class ServerChanChannel(NotificationChannel):
    """Server酱微信推送"""

    def __init__(self, config: dict):
        self._send_key = config.get("send_key", "")
        if not self._send_key:
            raise ValueError("Server酱 send_key 未配置")

    @property
    def name(self) -> str:
        return "Server酱"

    async def send(self, message: NotificationMessage) -> bool:
        """通过 Server酱 API 发送消息"""
        self._clear_error()
        url = f"https://sctapi.ftqq.com/{self._send_key}.send"
        data = {
            "title": message.title[:32],  # Server酱标题限32字
            "desp": message.markdown,
        }

        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(url, data=data)
            try:
                result = resp.json()
            except ValueError:
                return self._fail(f"HTTP {resp.status_code} 非 JSON 响应: {resp.text[:160]}")
            # Server酱返回 {"code": 0, "message": "success", ...}
            if result.get("code") == 0:
                return True
            msg = result.get("message") or result.get("info") or resp.text[:160]
            return self._fail(f"Server酱返回失败 (code={result.get('code')}): {msg}")
