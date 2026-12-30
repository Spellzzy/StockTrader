"""本地 Web UI — FastAPI 入口层

只负责装配应用、中间件、全局异常处理、静态资源与分域路由挂载；
各业务接口拆在 app/web/routers/ 下，公共工具在 app/web/common.py。
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.config import PROJECT_ROOT, get_config
from app.web import security
from app.web.common import (  # noqa: F401  # 保留历史导出供测试/外部复用
    WriteBase,
    _plain,
    _safe,
    _safe_error_detail,
    df_records,
    ok,
    run_write as _write,
)
from app.web.routers import ALL_ROUTERS
from app.web.routers.market import (  # noqa: F401  # 保留历史导出供单测直接复用
    _extract_fund_rows,
    _extract_news_rows,
    _kline_tech,
)

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
DEFAULT_REPORT_DIR = PROJECT_ROOT / "data" / "reports"
# 测试可注入自定义 session scope，避免写操作碰到用户真实数据库
WRITE_SCOPE = None

_REPORT_KINDS = {".html": "html", ".md": "markdown", ".json": "json"}

app = FastAPI(
    title="Stock Trader AI",
    description="本地 Web UI（只监听 127.0.0.1）",
    version=__version__,
    docs_url="/api/docs",
)


# ==================== 中间件 ====================

@app.middleware("http")
async def _no_cache_static(request: Request, call_next):
    """本地单机工具：静态资源一律不缓存

    预览 WebView / 浏览器会缓存 /static/*.js，导致改了代码但页面仍是旧版。
    同时去掉 etag/last-modified，避免 304 复用旧文件。
    """
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, must-revalidate"
        for header in ("etag", "last-modified"):
            if header in response.headers:
                del response.headers[header]
    return response


@app.middleware("http")
async def _request_guard(request: Request, call_next):
    """Host 白名单 + 写请求同源/令牌校验（详见 app/web/security.py）"""
    headers = request.headers
    reason = security.check_host(headers.get("host"))
    if reason is None:
        reason = security.check_write(
            request.method,
            headers.get("host"),
            headers.get("origin"),
            headers.get("sec-fetch-site"),
            headers.get(security.TOKEN_HEADER),
        )
    if reason is not None:
        logger.warning(f"已拦截请求 {request.method} {request.url.path}: {reason}")
        return JSONResponse(status_code=403, content={"ok": False, "error": reason})
    return await call_next(request)


# ==================== 全局异常处理 ====================

@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """覆盖 FastAPI 默认的 {"detail": ...}，让所有错误格式一致"""
    return JSONResponse(
        status_code=exc.status_code,
        content={"ok": False, "error": str(exc.detail)},
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """参数校验失败也用统一格式，且不回传原始请求体"""
    first = exc.errors()[0] if exc.errors() else {}
    location = ".".join(str(x) for x in first.get("loc", []))
    return JSONResponse(
        status_code=422,
        content={"ok": False, "error": f"参数不合法: {location} {first.get('msg', '')}".strip()},
    )


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    """统一错误格式，不把堆栈回传给前端"""
    logger.exception(f"API 异常 {request.method} {request.url.path}: {exc}")
    return JSONResponse(
        status_code=500,
        content={
            "ok": False,
            "error": "服务内部错误，详情见 logs/stock-ai.log",
            "detail": _safe_error_detail(exc),
        },
    )


# ==================== 数据块（独立函数，便于路由与测试打桩复用） ====================

def _alert_count() -> int:
    from sqlalchemy import func, select

    from app.db.database import session_scope
    from app.models.alert import Alert

    with session_scope() as session:
        return int(session.execute(
            select(func.count(Alert.id)).where(Alert.is_active.is_(True))
        ).scalar_one())


def _model_count() -> int:
    save_dir = Path(get_config().get("ai", {}).get("model", {}).get("save_dir", "./data/models"))
    return len(list((save_dir / "ml").glob("*.joblib")))


def _report_files() -> list[dict]:
    if not DEFAULT_REPORT_DIR.exists():
        return []
    files = []
    for path in sorted(DEFAULT_REPORT_DIR.iterdir(), key=lambda p: p.name, reverse=True):
        kind = _REPORT_KINDS.get(path.suffix)
        if path.is_file() and kind:
            files.append({
                "name": path.name,
                "size": path.stat().st_size,
                "updated_at": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
                "kind": kind,
            })
    return files


def _safe_report_path(name: str) -> Path:
    """防路径穿越：只接受纯文件名 + 白名单后缀"""
    if Path(name).name != name or name.startswith(".") or Path(name).suffix not in _REPORT_KINDS:
        raise HTTPException(status_code=400, detail="非法文件名")
    path = DEFAULT_REPORT_DIR / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="报告不存在")
    return path


# ==================== 挂载分域路由 ====================

for _router in ALL_ROUTERS:
    app.include_router(_router)


# ==================== 静态资源与首页 ====================

# 静态资源挂在最后，避免覆盖 API 路由
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _static_version() -> str:
    """静态文件内容版本号：任一文件变化都会让 URL 改变，绕过顽固缓存"""
    digest = hashlib.md5()
    for path in sorted(STATIC_DIR.glob("*")):
        if path.is_file():
            stat = path.stat()
            digest.update(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}".encode())
    return digest.hexdigest()[:12]


@app.get("/", response_class=HTMLResponse)
async def index():
    page = STATIC_DIR / "index.html"
    if not page.exists():
        return HTMLResponse("<h1>前端资源缺失，请检查 app/web/static/</h1>", status_code=500)

    version = _static_version()
    html = page.read_text(encoding="utf-8")
    # 给 <script src> / <link href> 的静态资源加 ?v=内容版本号
    html = re.sub(r'(?<=src="/static/)([\w.-]+)(?=")', rf'\g<1>?v={version}', html)
    html = re.sub(r'(?<=href="/static/)([\w.-]+)(?=")', rf'\g<1>?v={version}', html)
    return HTMLResponse(content=security.inject_token(html))
