"""策略管理与策略实验室路由"""

from __future__ import annotations

import base64
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.web.common import ok

logger = logging.getLogger(__name__)
router = APIRouter(tags=["lab"])


class StrategyFileRequest(BaseModel):
    filename: str
    source: str = ""
    confirm: bool = False


class OptimizeRequest(BaseModel):
    code: str
    strategy: str = "ma_cross"
    days: int = Field(180, ge=60, le=1000)
    max_combos: int = Field(8, ge=1, le=20)
    folds: int = Field(3, ge=1, le=6)


class StrategyChartRequest(BaseModel):
    code: str
    strategy: str = "macd_cross"
    days: int = Field(180, ge=30, le=1000)
    params: dict[str, Any] = Field(default_factory=dict)


def _require_strategy_confirm(req: StrategyFileRequest, action: str) -> None:
    """策略文件会被本进程直接 import 执行，保存 / 删除都必须显式确认"""
    if not req.confirm:
        raise HTTPException(
            status_code=400,
            detail=f"{action}策略需要显式确认：策略文件是会在本机执行的 Python 代码",
        )


@router.get("/api/strategies")
async def strategies() -> dict:
    from app.services.strategy import list_strategies

    return ok({"items": await run_in_threadpool(list_strategies)})


@router.get("/api/strategies/files")
async def strategy_files() -> dict:
    """列出可在线编辑的自定义策略文件"""
    from app.services.strategy import list_custom_strategy_files

    return ok({"items": await run_in_threadpool(list_custom_strategy_files)})


@router.post("/api/strategies/save")
async def strategy_save(req: StrategyFileRequest) -> dict:
    """保存策略源码并立即热重载注册表"""
    from app.services.strategy import save_custom_strategy

    _require_strategy_confirm(req, "保存")
    try:
        return ok(await run_in_threadpool(save_custom_strategy, req.filename, req.source))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/strategies/delete")
async def strategy_delete(req: StrategyFileRequest) -> dict:
    """删除自定义策略文件并热重载注册表"""
    from app.services.strategy import delete_custom_strategy

    _require_strategy_confirm(req, "删除")
    try:
        return ok(await run_in_threadpool(delete_custom_strategy, req.filename))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/lab/signals")
async def lab_signals(
    code: str = Query(...),
    days: int = Query(250, ge=60, le=1000),
) -> dict:
    from app.services.strategy_lab import StrategyLab

    return ok({"rows": await run_in_threadpool(StrategyLab().analyze_all, code, days)})


@router.post("/api/lab/optimize")
async def lab_optimize(req: OptimizeRequest) -> dict:
    from app.services.strategy_lab import StrategyLab

    def collect():
        lab = StrategyLab()
        return {
            "grid": lab.grid_search(req.code, req.strategy, days=req.days, max_combos=req.max_combos),
            "walk_forward": lab.walk_forward(
                req.code, req.strategy, days=req.days,
                n_splits=req.folds, max_combos=req.max_combos,
            ),
        }

    return ok(await run_in_threadpool(collect))


@router.post("/api/lab/chart")
async def lab_chart(req: StrategyChartRequest) -> dict:
    """生成策略买卖信号图，返回可直嵌 <img> 的 data URL。"""
    from app.ai.feature_engine import FeatureEngine
    from app.services.market_service import MarketService
    from app.services.strategy import get_strategy
    from app.visualization.charts import ChartService

    try:
        from app.services.strategy import coerce_strategy_params
    except ImportError:
        def coerce_strategy_params(params: dict) -> dict:
            return {str(k): v for k, v in (params or {}).items()}

    def collect() -> dict:
        df = MarketService().get_kline_df(req.code, "day", req.days)
        if df is None or df.empty:
            raise ValueError("未获取到 K 线数据")
        signaled = get_strategy(
            req.strategy, **coerce_strategy_params(req.params)
        ).generate_signals(FeatureEngine().build_features(df))
        png = ChartService().plot_strategy_signals(
            signaled,
            strategy=req.strategy,
            title=f"{req.code} {req.strategy} 信号图",
            save=False,
            show=False,
            return_bytes=True,
        )
        return {
            "image": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
            "strategy": req.strategy,
            "code": req.code,
            "days": req.days,
            "buys": int((signaled["signal"] == 1).sum()),
            "sells": int((signaled["signal"] == -1).sum()),
        }

    try:
        return ok(await run_in_threadpool(collect))
    except Exception as e:
        logger.warning(f"策略信号图生成失败 {req.code}/{req.strategy}: {e}")
        raise HTTPException(status_code=400, detail=str(e))
