"""交易统计与持仓查询路由"""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.concurrency import run_in_threadpool

from app.web.common import df_records, ok

router = APIRouter(tags=["analysis"])


def _analysis():
    from app.services.analysis_service import AnalysisService

    return AnalysisService()


@router.get("/api/analysis/summary")
async def analysis_summary() -> dict:
    return ok(await run_in_threadpool(_analysis().summary))


@router.get("/api/analysis/monthly")
async def analysis_monthly() -> dict:
    return ok({"rows": df_records(await run_in_threadpool(_analysis().monthly_summary))})


@router.get("/api/analysis/ranking")
async def analysis_ranking() -> dict:
    return ok({"rows": df_records(await run_in_threadpool(_analysis().stock_pnl_ranking))})


@router.get("/api/analysis/drawdown")
async def analysis_drawdown() -> dict:
    return ok(await run_in_threadpool(_analysis().max_drawdown))


@router.get("/api/trades")
async def trades(limit: int = Query(50, ge=1, le=500)) -> dict:
    def collect():
        df = _analysis().get_trades_df()
        return df_records(df.tail(limit).iloc[::-1])

    return ok({"rows": await run_in_threadpool(collect)})


@router.get("/api/portfolio")
async def portfolio(include_cleared: bool = False) -> dict:
    from app.services.portfolio_service import PortfolioService

    def collect():
        service = PortfolioService()
        return {
            "holdings": service.get_portfolio_with_market_data(
                include_cleared=include_cleared
            ),
            "summary": service.get_total_summary(),
            "include_cleared": include_cleared,
        }

    return ok(await run_in_threadpool(collect))
