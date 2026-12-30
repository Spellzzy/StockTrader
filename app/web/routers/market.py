"""行情、自选实时报价与个股详情路由"""

from __future__ import annotations

import logging
from datetime import datetime as _dt

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool

from app.web.common import df_records, ok

logger = logging.getLogger(__name__)
router = APIRouter(tags=["market"])


@router.get("/api/quote")
async def quote(codes: str = Query(..., description="股票代码，逗号或空格分隔")) -> dict:
    from app.models.stock import parse_stock_codes
    from app.services.market_service import MarketService

    code_list = parse_stock_codes(codes)
    if not code_list:
        raise HTTPException(status_code=400, detail="未提供有效的股票代码")

    def collect() -> list[dict]:
        data = MarketService().get_quote(*code_list)
        rows = []
        for code in code_list:
            item = (data or {}).get(code)
            if item:
                rows.append({"code": code, **item})
        return rows

    return ok({"codes": code_list, "rows": await run_in_threadpool(collect)})


@router.get("/api/stock/name")
async def stock_name(code: str = Query(..., min_length=4)) -> dict:
    """代码 → 股票名称（表单自动填充用）

    优先查本地 Stock 表（不触网、毫秒级）；本地没有才请求行情快照
    （StockDataClient.quote 自带短 TTL 缓存）。查不到返回空名称，
    不抛错，用户仍可手填。
    """
    from sqlalchemy import select

    from app.data.stock_data_client import StockDataClient
    from app.db.database import session_scope
    from app.models.stock import Stock, normalize_stock_code

    try:
        norm_code = normalize_stock_code(code.strip())
    except Exception:
        raise HTTPException(status_code=400, detail="无效的股票代码")

    def collect():
        try:
            with session_scope() as s:
                stock = s.execute(
                    select(Stock).where(Stock.code == norm_code)
                ).scalar_one_or_none()
                name = (stock.name or "").strip() if stock else ""
                if name:
                    return {"code": norm_code, "name": name, "source": "local"}
        except Exception as e:
            logger.warning(f"本地股票名称查询失败 {norm_code}: {e}")

        try:
            q = (StockDataClient().quote(norm_code) or {}).get(norm_code) or {}
            name = str(q.get("name") or "").strip()
            if name:
                return {"code": norm_code, "name": name, "source": "quote"}
        except Exception as e:
            logger.warning(f"行情名称查询失败 {norm_code}: {e}")

        return {"code": norm_code, "name": "", "source": "none"}

    return ok(await run_in_threadpool(collect))


@router.get("/api/kline")
async def kline(
    code: str = Query(..., description="股票代码"),
    count: int = Query(120, ge=10, le=1000),
    period: str = Query("day"),
    adjust: str = Query("qfq", pattern="^(qfq|hfq|)$"),
) -> dict:
    from app.services.market_service import MarketService

    def collect():
        df = MarketService().get_kline_df(
            code, period=period, count=count, adjust=adjust
        )
        return df_records(df.tail(count))

    return ok({
        "code": code, "period": period, "adjust": adjust,
        "rows": await run_in_threadpool(collect),
    })


@router.get("/api/search")
async def search(keyword: str = Query(..., min_length=1)) -> dict:
    from app.services.market_service import MarketService

    result = await run_in_threadpool(MarketService().search, keyword)
    return ok({"keyword": keyword, "result": result})


@router.get("/api/code-picker")
async def code_picker() -> dict:
    """代码快捷选择数据源：已收藏（自选股）+ 当前持仓

    只查本地库，不请求行情，保证下拉秒开。
    """
    from app.services.portfolio_service import PortfolioService
    from app.services.watchlist_service import WatchlistService

    def collect():
        watched = [
            {"code": s.code, "name": s.name or ""}
            for s in WatchlistService().list_watched()
        ]
        holdings = [
            {"code": h.stock_code, "name": h.stock_name or ""}
            for h in PortfolioService().get_portfolio()
        ]
        return {"watchlist": watched, "holdings": holdings}

    return ok(await run_in_threadpool(collect))


@router.get("/api/watchlist/quotes")
async def watchlist_quotes() -> dict:
    """我的自选 · 实时行情（含自选备注）

    复用 WatchlistService.list_watched_with_quote()，拉不到行情时保留
    股票记录、价格字段为 0，不抛错。
    """
    from app.services.watchlist_service import WatchlistService

    def collect():
        return {
            "rows": WatchlistService().list_watched_with_quote(),
            "generated_at": _dt.now().isoformat(timespec="seconds"),
        }

    return ok(await run_in_threadpool(collect))


def _kline_tech(rows: list[dict]) -> dict:
    """从 K 线记录算轻量技术指标（纯 Python，不跑模型、不触网）"""
    closes = []
    for r in rows:
        try:
            if r.get("close") is not None:
                closes.append(float(r["close"]))
        except (TypeError, ValueError):
            continue
    if not closes:
        return {}

    last = closes[-1]
    ma5 = sum(closes[-5:]) / len(closes[-5:])
    ma20 = sum(closes[-20:]) / len(closes[-20:])
    chg20 = None
    if len(closes) > 20 and closes[-21]:
        chg20 = (last / closes[-21] - 1) * 100
    rets = [closes[i] / closes[i - 1] - 1
            for i in range(1, len(closes)) if closes[i - 1]]
    volatility = None
    if len(rets) >= 2:
        from statistics import pstdev
        volatility = pstdev(rets[-20:]) * 100
    high, low = max(closes), min(closes)
    return {
        "ma5": round(ma5, 3),
        "ma20": round(ma20, 3),
        "change_20d": round(chg20, 2) if chg20 is not None else None,
        "volatility_20d": round(volatility, 2) if volatility is not None else None,
        "high_60d": round(high, 3),
        "low_60d": round(low, 3),
        "range_position": round((last - low) / (high - low) * 100, 1)
        if high > low else None,
    }


@router.get("/api/stock/detail")
async def stock_detail(code: str = Query(..., min_length=4)) -> dict:
    """个股详情子页面数据：一次聚合报价 / 走势 / 指标 / 本股状态

    只读接口。行情与 K 线各自单独容错，任一拉不到也返回其余信息。
    """
    from sqlalchemy import func, select

    import app.web.api as api_mod
    from app.db.database import session_scope
    from app.domain.volume_ratio import resolve_volume_ratio
    from app.models.alert import Alert
    from app.models.portfolio import PortfolioRecord
    from app.models.stock import Stock, normalize_stock_code
    from app.models.trade import Trade
    from app.services.market_service import MarketService

    try:
        norm_code = normalize_stock_code(code)
    except Exception:
        raise HTTPException(status_code=400, detail="无效的股票代码")

    def collect():
        market = MarketService()
        try:
            q_data = (market.get_quote(norm_code) or {}).get(norm_code, {}) or {}
        except Exception as e:
            logger.warning(f"详情行情获取失败 {norm_code}: {e}")
            q_data = {}
        try:
            df = market.get_kline_df(norm_code, count=60)
            rows = df_records(df.tail(60))
        except Exception as e:
            logger.warning(f"详情K线获取失败 {norm_code}: {e}")
            rows = []

        stock_info, holding, alert_count, recent = {}, None, 0, []
        try:
            with session_scope() as s:
                stock = s.execute(
                    select(Stock).where(Stock.code == norm_code)
                ).scalar_one_or_none()
                if stock:
                    stock_info = {
                        "name": stock.name or "",
                        "market": stock.market or "",
                        "industry": stock.industry or "",
                        "sector": stock.sector or "",
                        "is_watched": bool(stock.is_watched),
                        "watch_note": stock.watch_note or "",
                    }
                h = s.execute(
                    select(PortfolioRecord).where(
                        PortfolioRecord.stock_code == norm_code
                    )
                ).scalar_one_or_none()
                if h:
                    holding = {
                        "quantity": h.quantity, "avg_cost": h.avg_cost,
                        "total_cost": h.total_cost,
                        "realized_profit": h.realized_profit,
                        "manual_override": bool(h.manual_override),
                        "is_cleared": h.quantity <= 0,
                    }
                alert_count = s.scalar(
                    select(func.count()).select_from(Alert)
                    .where(Alert.stock_code == norm_code)
                ) or 0
                trades = s.execute(
                    select(Trade).where(Trade.stock_code == norm_code)
                    .order_by(Trade.trade_time.desc()).limit(5)
                ).scalars().all()
                recent = [{
                    "trade_time": t.trade_time, "action": t.action,
                    "price": t.price, "quantity": t.quantity, "profit": t.profit,
                } for t in trades]
        except Exception as e:
            logger.warning(f"详情本地数据读取失败 {norm_code}: {e}")

        # 量比与 watch 同源：源字段优先，没有则用日 K 回退。算不出保持 None，
        # 前端显示「—」，不用 60 日「最新量/均量」顶替。
        volume_ratio = resolve_volume_ratio(q_data)
        if volume_ratio is None and q_data:
            try:
                k6 = market.get_kline_df(norm_code, "day", 6)
            except Exception as e:
                logger.warning(f"详情量比回退K线失败 {norm_code}: {e}")
                k6 = None
            volume_ratio = resolve_volume_ratio(q_data, kline_df=k6, now=api_mod.datetime.now())

        return {
            "code": norm_code,
            "name": stock_info.get("name") or q_data.get("name") or "",
            "quote": q_data,
            "volume_ratio": volume_ratio,
            "kline": rows,
            "tech": _kline_tech(rows),
            "stock": stock_info,
            "holding": holding,
            "alert_count": alert_count,
            "recent_trades": recent,
            "generated_at": api_mod.datetime.now().isoformat(timespec="seconds"),
        }

    return ok(await run_in_threadpool(collect))


@router.get("/api/stock/profile")
async def stock_profile(code: str = Query(..., min_length=4)) -> dict:
    """公司资料（按需加载，避免拖慢详情首屏）"""
    from app.models.stock import normalize_stock_code
    from app.services.market_service import MarketService

    try:
        norm_code = normalize_stock_code(code)
    except Exception:
        raise HTTPException(status_code=400, detail="无效的股票代码")

    def collect():
        try:
            data = MarketService().get_profile(norm_code)
        except Exception as e:
            logger.warning(f"公司资料获取失败 {norm_code}: {e}")
            return {"error": str(e)}
        if isinstance(data, dict):
            inner = data.get("data")
            if isinstance(inner, dict):
                return inner
            return data
        return {"raw": str(data)}

    return ok({"code": norm_code, "profile": await run_in_threadpool(collect)})


def _to_float(value) -> float | None:
    """资金流字段可能是字符串、带逗号或空值"""
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _extract_fund_rows(raw, limit: int = 10) -> list[dict]:
    """从 stock-data 的资金流原始结构中提取按日期的净流入记录"""
    if not isinstance(raw, dict):
        return []
    data = raw.get("data", raw)

    items = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        hist = data.get("historyFundFlow")
        if isinstance(hist, dict) and isinstance(hist.get("oneDayKlineList"), list):
            items = hist["oneDayKlineList"]
        else:
            def walk(node):
                if isinstance(node, list) and node and isinstance(node[0], dict) \
                        and ("date" in node[0] or "time" in node[0]):
                    return node
                if isinstance(node, dict):
                    for value in node.values():
                        found = walk(value)
                        if found:
                            return found
                return None

            items = walk(data) or []

    rows = []
    for item in items[:limit]:
        if not isinstance(item, dict):
            continue
        rows.append({
            "date": str(item.get("date") or item.get("time") or "")[:10],
            "price": _to_float(item.get("price")),
            "main_net_in": _to_float(
                item.get("mainNetIn") or item.get("main_flow") or item.get("main_net")
            ),
            "avg_in": _to_float(item.get("avgIn") or item.get("avg_flow")),
        })
    return rows


def _extract_news_rows(raw, limit: int = 15) -> tuple[list[dict], int | None]:
    """从新闻原始结构中提取标题 / 时间 / 来源 / 链接 / 摘要"""
    if not isinstance(raw, dict):
        return [], None
    data = raw.get("data", raw)
    items = data.get("data") if isinstance(data, dict) else data
    total = data.get("total_num") if isinstance(data, dict) else None

    rows = []
    for item in (items or [])[:limit]:
        if not isinstance(item, dict):
            continue
        rows.append({
            "time": str(item.get("time") or item.get("date") or ""),
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "source": str(item.get("src") or item.get("source") or "").strip(),
            "summary": str(item.get("summary") or "").strip()[:200],
        })
    return rows, total


@router.get("/api/stock/fund")
async def stock_fund(code: str = Query(..., min_length=4), days: int = Query(10, ge=1, le=60)) -> dict:
    """资金流向（按需加载，避免拖慢详情首屏）"""
    from app.models.stock import normalize_stock_code
    from app.services.market_service import MarketService

    try:
        norm_code = normalize_stock_code(code)
    except Exception:
        raise HTTPException(status_code=400, detail="无效的股票代码")

    def collect():
        try:
            raw = MarketService().get_fund_flow(norm_code, days=days)
        except Exception as e:
            logger.warning(f"资金流获取失败 {norm_code}: {e}")
            return {"rows": [], "error": str(e)}
        return {"rows": _extract_fund_rows(raw, limit=days), "days": days}

    return ok({"code": norm_code, **await run_in_threadpool(collect)})


@router.get("/api/stock/news")
async def stock_news(
    code: str = Query(..., min_length=4),
    size: int = Query(15, ge=1, le=50),
    page: int = Query(1, ge=1, le=20),
) -> dict:
    """个股新闻（按需加载）"""
    from app.models.stock import normalize_stock_code
    from app.services.market_service import MarketService

    try:
        norm_code = normalize_stock_code(code)
    except Exception:
        raise HTTPException(status_code=400, detail="无效的股票代码")

    def collect():
        try:
            raw = MarketService().get_news(norm_code, page=page, size=size)
        except Exception as e:
            logger.warning(f"新闻获取失败 {norm_code}: {e}")
            return {"rows": [], "total": None, "error": str(e)}
        rows, total = _extract_news_rows(raw, limit=size)
        return {"rows": rows, "total": total, "page": page}

    return ok({"code": norm_code, **await run_in_threadpool(collect)})


@router.post("/api/cache/clear-quotes")
async def clear_quotes_cache() -> dict:
    """清空服务端行情缓存，供手动「刷新」强制拉新行情

    只影响内存缓存，不改动任何业务数据；重复调用无副作用。
    """
    from app.data.stock_data_client import clear_quote_cache

    return ok({"cleared": clear_quote_cache()})
