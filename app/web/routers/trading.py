"""预警、模拟盘与受保护写操作（交易 / 预警 / 模拟盘 / 持仓校正 / 自选）路由"""

from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from app.web.common import WriteBase, ok, run_write

logger = logging.getLogger(__name__)
router = APIRouter(tags=["trading"])


def _alert_dto(a) -> dict:
    return {
        "id": a.id, "stock_code": a.stock_code, "stock_name": a.stock_name or "",
        "condition_type": a.condition_type, "condition_desc": a.condition_desc or "",
        "threshold": a.threshold, "is_active": bool(a.is_active),
        "is_triggered": bool(a.is_triggered), "repeat": bool(a.repeat),
        "note": a.note or "",
        "cooldown_minutes": a.cooldown_minutes,
        "last_triggered_at": a.last_triggered_at,
    }


@router.get("/api/alerts")
async def alerts() -> dict:
    from app.services.alert_service import AlertService

    def collect():
        return [_alert_dto(a) for a in AlertService().list_alerts()]

    return ok({"rows": await run_in_threadpool(collect)})


@router.get("/api/alert-types")
async def alert_types() -> dict:
    from app.services.alert_service import AlertService

    return ok({"items": await run_in_threadpool(AlertService.get_condition_types)})


@router.get("/api/paper")
async def paper() -> dict:
    from dataclasses import asdict

    from app.services.paper_broker import PaperBroker

    def collect():
        broker = PaperBroker()
        return {
            "summary": broker.summary(),
            "positions": [asdict(p) for p in broker.positions()],
            "orders": [asdict(o) for o in broker.orders(limit=20)],
        }

    return ok(await run_in_threadpool(collect))


class TradeWrite(WriteBase):
    action: str = Field("buy", pattern="^(buy|sell)$")
    code: str
    price: float = Field(..., gt=0)
    quantity: int = Field(..., gt=0)
    name: str = ""
    reason: str = ""
    strategy: str = ""


class AlertWrite(WriteBase):
    op: str = Field(..., pattern="^(add|toggle|delete|reset)$")
    alert_id: int = 0
    code: str = ""
    condition_type: str = ""
    threshold: float | None = None
    repeat: bool = False
    note: str = ""


class PaperWrite(WriteBase):
    op: str = Field(..., pattern="^(buy|sell|reset)$")
    code: str = ""
    price: float = 0.0
    quantity: int = 0
    initial_cash: float = 0.0


class PortfolioWrite(WriteBase):
    op: str = Field("edit", pattern="^(edit|clear|unlock|rebuild)$")
    code: str = ""
    quantity: int | None = Field(None, ge=0)
    avg_cost: float | None = Field(None, ge=0)
    name: str | None = None
    reason: str = ""


class WatchlistWrite(WriteBase):
    op: str = Field("add", pattern="^(add|remove|note)$")
    code: str = ""
    note: str = ""


@router.post("/api/write/trade")
async def write_trade(req: TradeWrite) -> dict:
    from app.services.portfolio_service import PortfolioService
    from app.services.trade_service import TradeService

    def execute():
        trade = TradeService().add_trade(
            stock_code=req.code, action=req.action, price=req.price,
            quantity=req.quantity, stock_name=req.name,
            reason=req.reason, strategy=req.strategy,
        )
        try:
            PortfolioService().rebuild_portfolio()
        except Exception as e:
            logger.warning(f"持仓重算失败（交易已记录）: {e}")
        return {
            "id": trade.id, "stock_code": trade.stock_code,
            "action": trade.action, "price": trade.price,
            "quantity": trade.quantity, "amount": trade.amount,
        }

    return await run_write(req, "trade", execute)


@router.post("/api/write/alert")
async def write_alert(req: AlertWrite) -> dict:
    from app.services.alert_service import AlertService

    def execute():
        service = AlertService()
        if req.op == "add":
            if not req.code or not req.condition_type:
                raise ValueError("新增预警需要 code 与 condition_type")
            alert = service.add_alert(
                stock_code=req.code, condition_type=req.condition_type,
                threshold=req.threshold, repeat=req.repeat, note=req.note,
            )
            return {"op": "add", "id": alert.id, "code": alert.stock_code}
        if not req.alert_id:
            raise ValueError("该操作需要 alert_id")

        if req.op == "toggle":
            result = service.toggle_alert(req.alert_id)
            return {"op": "toggle", "id": req.alert_id,
                    "is_active": bool(result.is_active) if result else None}
        if req.op == "delete":
            return {"op": "delete", "id": req.alert_id,
                    "deleted": service.delete_alert(req.alert_id)}
        result = service.reset_alert(req.alert_id)
        return {"op": "reset", "id": req.alert_id, "ok": result is not None}

    return await run_write(req, "alert", execute)


@router.post("/api/write/paper")
async def write_paper(req: PaperWrite) -> dict:
    from dataclasses import asdict

    from app.services.paper_broker import PaperBroker

    def execute():
        broker = PaperBroker()
        if req.op == "reset":
            broker.reset(initial_cash=req.initial_cash or None)
            return {"op": "reset", "initial_cash": broker.account.initial_cash}
        if not req.code or req.price <= 0:
            raise ValueError("下单需要 code 与有效的 price")

        if req.op == "buy":
            order = broker.buy(req.code, req.price, quantity=req.quantity)
        else:
            order = broker.sell(req.code, req.price, quantity=req.quantity)
        return {"op": req.op, "order": asdict(order)}

    return await run_write(req, "paper", execute)


@router.post("/api/write/portfolio")
async def write_portfolio(req: PortfolioWrite) -> dict:
    """手工校正持仓 / 解除锁定 / 从交易全量重建"""
    from app.services.portfolio_service import PortfolioService

    def execute():
        service = PortfolioService()
        if req.op == "rebuild":
            service.rebuild_portfolio(force=True)
            return {"op": "rebuild", "locked_cleared": True}

        if not req.code:
            raise ValueError("该操作需要股票代码 code")

        if req.op == "edit":
            if req.quantity is None and req.avg_cost is None and req.name is None:
                raise ValueError("校正至少需要 quantity / avg_cost / name 之一")
            return {"op": "edit", **service.update_holding(
                req.code, quantity=req.quantity, avg_cost=req.avg_cost,
                stock_name=req.name, reason=req.reason,
            )}

        if req.op == "clear":
            return {"op": "clear", **service.clear_holding(req.code, reason=req.reason)}

        return {"op": "unlock", **service.unlock_holding(req.code)}

    return await run_write(req, "portfolio", execute)


@router.post("/api/write/watchlist")
async def write_watchlist(req: WatchlistWrite) -> dict:
    """编辑我的自选：新增 / 移除 / 改备注"""
    from app.services.watchlist_service import WatchlistService

    def execute():
        if not req.code:
            raise ValueError("该操作需要股票代码 code")
        service = WatchlistService()

        if req.op == "add":
            stock = service.add_watch(req.code, note=req.note)
            return {"op": "add", "code": stock.code, "name": stock.name or ""}

        if req.op == "remove":
            return {"op": "remove", "code": req.code,
                    "removed": service.remove_watch(req.code)}

        return {"op": "note", "code": req.code,
                "updated": service.update_note(req.code, req.note)}

    return await run_write(req, "watchlist", execute)
