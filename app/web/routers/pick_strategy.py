"""5/5 全命中 T+1/T+2 策略跟踪、历史回测对照与 9:00 操作清单路由"""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.web.common import WriteBase, ok, run_write

router = APIRouter(tags=["pick-strategy"])


class PickStrategyBacktestRequest(BaseModel):
    slot: str = Field("pm", pattern="^(am|pm)$")
    require_full_match: bool = True
    max_gap_pct: float | None = Field(3.0, ge=0.0, le=20.0)
    initial_cash: float = Field(100000.0, ge=1000.0, le=100_000_000.0)


class PickStrategyTrackWrite(WriteBase):
    slot: str = Field("pm", pattern="^(am|pm)$")
    require_full_match: bool = True
    max_gap_pct: float | None = Field(3.0, ge=0.0, le=20.0)
    initial_cash: float = Field(100000.0, ge=1000.0, le=100_000_000.0)
    reset: bool = False
    since: str = ""


@router.get("/api/pick-strategy/summary")
async def pick_strategy_summary() -> dict:
    """只读返回当前策略模拟盘状态（不触发网络请求，页面切换秒开）"""
    from app.services.pick_strategy_service import PickStrategyService

    def collect() -> dict:
        svc = PickStrategyService()
        exists = svc.state_path.exists()
        state = svc._load_state()
        trades = state.get("trades") or []
        equity = state.get("equity") or []
        metrics = svc._metrics(
            float(state.get("initial_cash", svc.initial_cash)),
            float(state.get("cash", svc.initial_cash)),
            trades,
            [float(e.get("equity", svc.initial_cash)) for e in equity],
        )
        return {
            "state_exists": exists,
            "state_path": str(svc.state_path),
            "updated_at": state.get("updated_at") or "",
            "config": {
                "slot": svc.slot,
                "require_full_match": svc.require_full_match,
                "max_gap_pct": svc.max_gap_pct,
                "initial_cash": svc.initial_cash,
                "lot_size": svc.lot_size,
            },
            "metrics": metrics,
            "registered_count": len(state.get("registered") or []),
            "pending": state.get("pending") or [],
            "equity": equity,
            "trades": list(reversed(trades))[:100],
        }

    return ok(await run_in_threadpool(collect))


@router.get("/api/pick-strategy/alert")
async def pick_strategy_alert(
    capital: float | None = Query(None, ge=1000.0, le=100_000_000.0),
    max_gap: float | None = Query(None, ge=0.0, le=20.0),
) -> dict:
    """生成今日 9:00 策略买卖操作清单"""
    from app.services.strategy_alert_service import StrategyAlertService, build_alert_message

    def collect() -> dict:
        cfg = {}
        if capital is not None:
            cfg["initial_cash"] = capital
        if max_gap is not None:
            cfg["max_gap_pct"] = max_gap
        svc = StrategyAlertService(config=cfg)
        alert = svc.build()
        return {
            **alert,
            "markdown": build_alert_message(alert),
        }

    return ok(await run_in_threadpool(collect))


@router.post("/api/pick-strategy/backtest")
async def pick_strategy_backtest(req: PickStrategyBacktestRequest) -> dict:
    """基于 daily_picks 历史数据重放组合回测（支持参数对比）"""
    from app.services.pick_strategy_service import PickStrategyService

    def collect() -> dict:
        svc = PickStrategyService(config={
            "slot": req.slot,
            "require_full_match": req.require_full_match,
            "max_gap_pct": req.max_gap_pct,
            "initial_cash": req.initial_cash,
        })
        return svc.backtest()

    return ok(await run_in_threadpool(collect))


@router.post("/api/write/pick-strategy/track")
async def pick_strategy_track(req: PickStrategyTrackWrite) -> dict:
    """执行一次策略模拟盘登记与到期结算（confirm + 幂等）"""
    from app.services.pick_strategy_service import PickStrategyService

    def execute() -> dict:
        svc = PickStrategyService(config={
            "slot": req.slot,
            "require_full_match": req.require_full_match,
            "max_gap_pct": req.max_gap_pct,
            "initial_cash": req.initial_cash,
        })
        return svc.track(reset=req.reset, dry_run=False, since=req.since)

    return await run_write(req, "pick-strategy-track", execute)
