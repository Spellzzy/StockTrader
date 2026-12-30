"""回测路由（单股 / 策略对比 / 组合回测）"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.web.common import df_records, ok

logger = logging.getLogger(__name__)
router = APIRouter(tags=["backtest"])


class BacktestRequest(BaseModel):
    code: str
    strategy: str = "macd_cross"
    days: int = Field(180, ge=30, le=1000)
    initial_capital: float = 100000.0
    stop_loss: float = 0.0
    take_profit: float = 0.0
    fill_mode: str = "next_open"
    slippage: float = 0.0


class CompareRequest(BaseModel):
    code: str
    days: int = Field(180, ge=30, le=1000)
    initial_capital: float = 100000.0
    strategies: list[str] = []


class PortfolioBacktestRequest(BaseModel):
    # 兼容命令行习惯：既接受 ["a","b"] 也接受 "a,b"
    codes: str | list[str]
    strategy: str = "macd_cross"
    days: int = Field(180, ge=30, le=1000)
    initial_capital: float = 100000.0


def _run_backtest(req: BacktestRequest) -> dict:
    from app.services.backtest_service import BacktestService

    result = BacktestService().run(
        code=req.code, strategy=req.strategy, days=req.days,
        initial_capital=req.initial_capital, stop_loss=req.stop_loss,
        take_profit=req.take_profit, fill_mode=req.fill_mode,
        slippage=req.slippage,
    )
    data = result.to_dict()
    data["equity_curve"] = df_records(result.equity_curve)
    return data


@router.post("/api/backtest/run")
async def backtest_run(req: BacktestRequest) -> dict:
    return ok(await run_in_threadpool(_run_backtest, req))


@router.post("/api/backtest/compare")
async def backtest_compare(req: CompareRequest) -> dict:
    from app.services.backtest_service import BacktestService
    from app.services.strategy import list_strategy_names

    def collect():
        names = req.strategies or list_strategy_names()
        service = BacktestService()
        results = []
        for name in names:
            try:
                results.append(service.run(
                    code=req.code, strategy=name, days=req.days,
                    initial_capital=req.initial_capital,
                ))
            except Exception as e:
                logger.warning(f"回测 {name} 失败: {e}")
        return [r.to_dict() for r in BacktestService.rank_results(results)]

    return ok({"rows": await run_in_threadpool(collect), "code": req.code})


@router.post("/api/backtest/portfolio")
async def backtest_portfolio(req: PortfolioBacktestRequest) -> dict:
    from app.models.stock import parse_stock_codes
    from app.services.backtest_service import BacktestService

    codes = parse_stock_codes(req.codes)
    if not codes:
        raise HTTPException(status_code=400, detail="未提供有效的股票代码")

    def collect():
        result = BacktestService().run_portfolio(
            codes, strategy=req.strategy, days=req.days,
            initial_capital=req.initial_capital,
        )
        if not result:
            return {}
        return {
            **{k: v for k, v in result.items() if k not in ("equity_curve", "details")},
            "equity_curve": df_records(result.get("equity_curve")),
            "details": [r.to_dict() for r in result.get("details", [])],
        }

    return ok(await run_in_threadpool(collect))
