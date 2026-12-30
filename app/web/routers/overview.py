"""总览、健康检查、上手引导、报告与脱敏设置路由"""

from __future__ import annotations

import json
import os
from datetime import datetime

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse

from app import __version__
from app.config import get_config
from app.web.common import WriteBase, _safe, ok, run_write

router = APIRouter(tags=["overview"])

# 设置页只展示这些字段；含密钥的字段一律不回传明文
SETTING_FIELDS = [
    ("database.path", "数据库路径", False),
    ("stock_data.bin_path", "行情程序", False),
    ("web.host", "Web 监听地址", False),
    ("web.port", "Web 端口", False),
    ("features.order_enabled", "订单执行层（冻结）", False),
    ("broker.enabled", "券商通道 kill switch", False),
    ("ai.llm.provider", "LLM 厂商", False),
    ("ai.llm.api_key", "LLM API Key", True),
    ("ai.quality.random_baseline", "模型随机基线", False),
    ("risk.max_order_amount", "单笔风控上限", False),
    ("risk.max_daily_amount", "单日风控上限", False),
    ("notification.on_trade", "成交推送", False),
    ("notification.channels.pushplus.token", "PushPlus Token", True),
]


def _get_path(cfg: dict, path: str):
    node = cfg
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


@router.get("/api/health")
async def health() -> dict:
    return ok({
        "version": __version__,
        "time": datetime.now().isoformat(timespec="seconds"),
        "features": {"order_enabled": get_config().get("features", {}).get("order_enabled", False)},
    })


@router.get("/api/overview")
async def overview() -> dict:
    import app.web.api as api_mod
    from app.services.analysis_service import AnalysisService
    from app.services.portfolio_service import PortfolioService

    def collect() -> dict:
        portfolio = PortfolioService()
        analysis = AnalysisService()

        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "portfolio": _safe(portfolio.get_total_summary, {}),
            "analysis": _safe(analysis.summary, {}),
            "alerts_active": _safe(api_mod._alert_count, 0),
            "models": _safe(api_mod._model_count, 0),
            "reports": len(_safe(api_mod._report_files, [])),
            "warnings": [],
        }

    data = await run_in_threadpool(collect)
    if not data["portfolio"]:
        data["warnings"].append("持仓数据不可用")
    if not data["analysis"]:
        data["warnings"].append("统计摘要不可用")
    return ok(data)


@router.get("/api/onboarding")
async def onboarding() -> dict:
    """总览「下一步建议」：与 stock-ai doctor 共用同一套检查口径"""
    from app.services.doctor_service import get_onboarding

    return ok(await run_in_threadpool(get_onboarding))


@router.get("/api/reports")
async def reports() -> dict:
    import app.web.api as api_mod

    return ok({"files": await run_in_threadpool(api_mod._report_files)})


@router.get("/api/reports/{name}/content")
async def report_content(name: str) -> dict:
    """Markdown 返回正文字符串；JSON 返回解析后的对象。

    HTML 仍由 /reports/{name} 新标签打开，不从这里读。
    """
    import app.web.api as api_mod

    path = api_mod._safe_report_path(name)
    if path.suffix == ".json":
        def read_json():
            return json.loads(path.read_text(encoding="utf-8"))

        try:
            return ok(await run_in_threadpool(read_json))
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="JSON 无法解析")
    if path.suffix != ".md":
        raise HTTPException(status_code=400, detail="只支持读取 Markdown 报告")

    def read() -> str:
        return path.read_text(encoding="utf-8")

    return ok({"name": path.name, "content": await run_in_threadpool(read)})


@router.get("/reports/{name}", response_class=HTMLResponse)
async def open_report(name: str):
    """在浏览器里打开已生成的 HTML 报告"""
    import app.web.api as api_mod

    path = api_mod._safe_report_path(name)
    if path.suffix != ".html":
        raise HTTPException(status_code=400, detail="只支持打开 HTML 报告")
    return FileResponse(path, media_type="text/html")


@router.get("/api/settings")
async def settings() -> dict:
    cfg = get_config()
    rows = []
    for path, label, sensitive in SETTING_FIELDS:
        value = _get_path(cfg, path)
        if value is None and path == "notification.channels.pushplus.token":
            value = _get_path(cfg, "notification.pushplus.token")
        env_key = "STOCK_AI_" + "__".join(p.upper() for p in path.split("."))
        rows.append({
            "key": path,
            "label": label,
            "value": ("已配置" if value else "未配置") if sensitive else value,
            "sensitive": sensitive,
            "env_key": env_key,
            "env_set": env_key in os.environ,
        })
    return ok({
        "rows": rows,
        "note": "设置页只读。密钥请使用环境变量配置，页面不会显示明文。",
    })


@router.get("/api/ops/health")
async def ops_health() -> dict:
    """运维健康快照：Windows 计划任务状态 + 近期日志摘要 + 存储巡检 + 环境自检"""
    from app.services.ops_service import collect_ops_health

    return ok(await run_in_threadpool(collect_ops_health))


class GcWrite(WriteBase):
    include_expired_models: bool = False
    cache_days: int = 14
    log_days: int = 30
    web_writes_days: int = 30
    report_days: int = 0


@router.post("/api/write/gc")
async def write_gc(req: GcWrite) -> dict:
    """执行一次本地存储安全清理（与 stock-ai gc --apply 同源，confirm + 幂等）"""
    from app.services.maintenance_service import MaintenanceService

    def execute():
        return MaintenanceService().run(
            apply=True,
            include_expired_models=req.include_expired_models,
            cache_days=max(0, req.cache_days),
            log_days=max(0, req.log_days),
            web_writes_days=max(0, req.web_writes_days),
            report_days=max(0, req.report_days),
        )

    return await run_write(req, "gc", execute)
