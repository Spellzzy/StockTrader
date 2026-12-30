"""全市场摘选与每日 Top5 复盘路由"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from app.config import get_config
from app.web.common import WriteBase, ok, run_write

router = APIRouter(tags=["scan"])


class ScanStartWrite(WriteBase):
    pool: str = ""
    force: bool = False
    top: int = Field(0, ge=0, le=100)
    exclude_star: bool | None = None   # None = 沿用 config.yaml 的 market_scan.exclude_star


@router.post("/api/scan/start")
async def scan_start(req: ScanStartWrite) -> dict:
    """启动一次全市场摘选（confirm + 幂等），立即返回 task_id"""
    from app.web.scan_tasks import SCAN_TASKS

    def execute():
        return SCAN_TASKS.start(
            pool=req.pool, force=req.force, top=req.top,
            exclude_star=req.exclude_star,
        )

    return await run_write(req, "scan", execute)


@router.get("/api/scan/status")
async def scan_status(task_id: str = "") -> dict:
    from app.web.scan_tasks import SCAN_TASKS

    task = SCAN_TASKS.get(task_id) if task_id else SCAN_TASKS.current()
    return ok({"task": task})


@router.post("/api/scan/cancel")
async def scan_cancel(task_id: str = "") -> dict:
    """请求取消（无害操作，不需要 confirm）；最多等待当前评估批次结束"""
    from app.web.scan_tasks import SCAN_TASKS

    return ok(SCAN_TASKS.cancel(task_id))


@router.get("/api/scan/runs")
async def scan_runs(limit: int = 10) -> dict:
    from app.services.market_scan_service import MarketScanService

    return ok({"rows": await run_in_threadpool(
        lambda: MarketScanService().list_runs(limit)
    )})


@router.get("/api/scan/run/{run_id}")
async def scan_run(run_id: int) -> dict:
    from app.services.market_scan_service import MarketScanService

    run = await run_in_threadpool(lambda: MarketScanService().get_run(run_id))
    if run is None:
        raise HTTPException(status_code=404, detail="扫描记录不存在")
    return ok({"run": run})


@router.get("/api/scan/config")
async def scan_config() -> dict:
    """回显 market_scan 默认配置，供 Web 表单初始化"""
    cfg = get_config().get("market_scan", {}) or {}
    return ok({
        "exclude_star": bool(cfg.get("exclude_star", False)),
        "pool": cfg.get("pool", "all_a"),
        "top_n": int(cfg.get("top_n", 20) or 20),
        "candidate_limit": int(cfg.get("candidate_limit", 600) or 600),
    })


@router.get("/api/scan/latest")
async def scan_latest() -> dict:
    from app.services.market_scan_service import MarketScanService

    return ok({"run": await run_in_threadpool(
        lambda: MarketScanService().latest()
    )})


@router.get("/api/daily-picks")
async def daily_picks(
    limit: int = Query(20, ge=1, le=100),
    slot: str = Query("", description="am / pm，留空=全部时段"),
) -> dict:
    """每日 Top5 摘选与次日表现复盘历史（可按 am / pm 时段过滤）"""
    from app.services.daily_pick_service import DailyPickService

    if slot and slot not in ("am", "pm"):
        raise HTTPException(status_code=422, detail="slot 只能是 am 或 pm")
    rows = await run_in_threadpool(
        lambda: DailyPickService().list_records(limit, slot=slot or None)
    )
    return ok({"rows": rows})


@router.get("/api/daily-pick/{record_id}")
async def daily_pick_detail(record_id: int) -> dict:
    from app.services.daily_pick_service import DailyPickService

    row = await run_in_threadpool(lambda: DailyPickService().get_record(record_id))
    if row is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    return ok({"record": row})
