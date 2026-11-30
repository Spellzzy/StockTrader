"""本地 Web UI 的请求来源防护

只监听 127.0.0.1 挡不住两类浏览器侧攻击：
    1. DNS rebinding：恶意域名解析到 127.0.0.1 后，页面就成了"同源"，可读写本地 API
    2. CSRF：任意网页向 http://127.0.0.1:8765 发 POST（例如保存一段策略代码 → 本机执行）

三道闸（纯函数，便于单测）：
    1. Host 白名单：所有请求的 Host 头必须是本机地址或 web.allowed_hosts 里显式加入的地址
    2. 跨站拦截：写请求带了 Origin / Sec-Fetch-Site 时必须是同源
    3. 会话令牌：写请求必须带 X-StockAI-Token，令牌在进程启动时随机生成，
       只通过首页 <meta> 下发；跨站页面既读不到首页（同源策略），也发不了自定义头
"""

from __future__ import annotations

import secrets
from urllib.parse import urlsplit

from app.config import get_config

TOKEN_HEADER = "X-StockAI-Token"
TOKEN_META_NAME = "stock-ai-token"

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WILDCARD_BIND = frozenset({"", "0.0.0.0", "::"})

_SESSION_TOKEN = secrets.token_urlsafe(32)


def session_token() -> str:
    """当前进程的会话令牌（服务重启后变化，旧页面需刷新）"""
    return _SESSION_TOKEN


def _hostname(netloc: str) -> str:
    """'127.0.0.1:8765' / '[::1]:8765' / 'LocalHost' → 小写主机名（不含端口与方括号）"""
    try:
        return (urlsplit(f"//{netloc.strip()}").hostname or "").lower()
    except ValueError:
        return ""


def allowed_hosts() -> set[str]:
    """本机地址 + web.allowed_hosts + 非通配的 web.host"""
    cfg = get_config().get("web", {}) or {}
    hosts = set(LOOPBACK_HOSTS)
    extra = cfg.get("allowed_hosts") or []
    if isinstance(extra, str):
        extra = [extra]
    hosts.update(str(h).strip().lower().strip("[]") for h in extra if str(h).strip())
    bind = str(cfg.get("host") or "").strip().lower().strip("[]")
    if bind not in _WILDCARD_BIND:
        hosts.add(bind)
    return hosts


def check_host(host_header: str | None) -> str | None:
    """Host 白名单；通过返回 None，否则返回拒绝原因"""
    name = _hostname(host_header or "")
    if name and name in allowed_hosts():
        return None
    shown = (host_header or "").strip() or "空"
    return (
        f"拒绝访问：Host「{shown}」不是本机地址。"
        "如确需局域网访问，请在 config.yaml 的 web.allowed_hosts 中加入该地址"
    )


def check_write(
    method: str,
    host_header: str | None,
    origin: str | None,
    fetch_site: str | None,
    token: str | None,
) -> str | None:
    """写请求的跨站 + 令牌校验；通过（或安全方法）返回 None，否则返回拒绝原因"""
    if method.upper() in SAFE_METHODS:
        return None

    site = (fetch_site or "").strip().lower()
    if site and site not in ("same-origin", "none"):
        return "拒绝跨站写请求"

    if origin is not None:
        parsed = urlsplit(origin.strip())
        same_origin = (
            parsed.scheme in ("http", "https")
            and parsed.netloc.lower() == (host_header or "").strip().lower()
        )
        if not same_origin:
            return "拒绝跨站写请求"

    if not token or not secrets.compare_digest(token, _SESSION_TOKEN):
        return "会话令牌无效：Web 服务可能已重启，请刷新页面后重试"
    return None


def inject_token(html: str) -> str:
    """把会话令牌写进首页 <head>，供前端写请求携带"""
    meta = f'<meta name="{TOKEN_META_NAME}" content="{_SESSION_TOKEN}">'
    if "</head>" in html:
        return html.replace("</head>", f"  {meta}\n</head>", 1)
    return meta + html
