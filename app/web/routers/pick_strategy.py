"""5/5 全命中 T+1/T+2 策略跟踪、多参数回测对比、排雷、实盘复盘与 9:00 草稿路由"""

from __future__ import annotations

import time
from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.web.common import WriteBase, ok, run_write

router = APIRouter(tags=["pick-strategy"])

_PULSE_REGIME_CACHE: dict = {"key": "", "ts": 0.0, "regime": None}
_PULSE_TTL_SECONDS = 600.0


class PickStrategyBacktestRequest(BaseModel):
    slot: str = Field("pm", pattern="^(am|pm)$")
    require_full_match: bool = True
    max_gap_pct: float | None = Field(3.0, ge=0.0, le=20.0)
    initial_cash: float = Field(100000.0, ge=1000.0, le=100_000_000.0)
    hold_days: int = Field(1, ge=1, le=20)
    stop_loss_pct: float | None = Field(None, ge=0.5, le=30.0)
    take_profit_pct: float | None = Field(None, ge=0.5, le=50.0)
    market_filter_ma: int | None = Field(None, ge=5, le=250)
    bear_position_scale: float = Field(0.0, ge=0.0, le=1.0)


class PickStrategyCompareRequest(BaseModel):
    slot: str = Field("pm", pattern="^(am|pm)$")
    initial_cash: float = Field(100000.0, ge=1000.0, le=100_000_000.0)
    profiles: list[dict] | None = None


class PickStrategyTrackWrite(WriteBase):
    slot: str = Field("pm", pattern="^(am|pm)$")
    require_full_match: bool = True
    max_gap_pct: float | None = Field(3.0, ge=0.0, le=20.0)
    initial_cash: float = Field(100000.0, ge=1000.0, le=100_000_000.0)
    hold_days: int = Field(1, ge=1, le=20)
    stop_loss_pct: float | None = Field(None, ge=0.5, le=30.0)
    take_profit_pct: float | None = Field(None, ge=0.5, le=50.0)
    market_filter_ma: int | None = Field(None, ge=5, le=250)
    bear_position_scale: float = Field(0.0, ge=0.0, le=1.0)
    profile: str = Field("default", max_length=32)
    reset: bool = False
    since: str = ""


class PickStrategyDraftsWrite(WriteBase):
    capital: float | None = Field(None, ge=1000.0, le=100_000_000.0)
    max_gap_pct: float | None = Field(None, ge=0.0, le=20.0)
    include_sell: bool = True


class PickStrategyRaceSettleWrite(WriteBase):
    reset: bool = False
    since: str = ""


@router.get("/api/pick-strategy/summary")
async def pick_strategy_summary(profile: str = Query("default", max_length=32)) -> dict:
    """只读返回当前策略模拟盘状态（不触发网络请求，页面切换秒开）"""
    from app.services.pick_strategy_service import PickStrategyService, list_profiles

    def collect() -> dict:
        svc = PickStrategyService(config={"profile": profile})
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
            "profile": svc.profile,
            "profiles": list_profiles(),
            "state_exists": exists,
            "state_path": str(svc.state_path),
            "updated_at": state.get("updated_at") or "",
            "config": {
                "slot": svc.slot,
                "require_full_match": svc.require_full_match,
                "max_gap_pct": svc.max_gap_pct,
                "initial_cash": svc.initial_cash,
                "lot_size": svc.lot_size,
                "hold_days": svc.hold_days,
                "stop_loss_pct": svc.stop_loss_pct,
                "take_profit_pct": svc.take_profit_pct,
                "market_filter_ma": svc.market_filter_ma,
                "bear_position_scale": svc.bear_position_scale,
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
    attach_high: bool = Query(False),
    enrich: bool = Query(False),
) -> dict:
    """生成今日 9:00 策略买卖操作清单（enrich=true 开启大盘MA20灯+候选排雷+目标高点/止损参考）"""
    from app.services.strategy_alert_service import (
        StrategyAlertService,
        build_alert_message,
        build_alert_title,
    )

    def collect() -> dict:
        cfg = {}
        if capital is not None:
            cfg["initial_cash"] = capital
        if max_gap is not None:
            cfg["max_gap_pct"] = max_gap
        svc = StrategyAlertService(config=cfg)
        if enrich:
            alert = svc.build(enrich=True)
        elif attach_high:
            alert = svc.build(attach_high_forecast=True)
        else:
            alert = svc.build()
        return {
            **alert,
            "title": build_alert_title(alert),
            "markdown": build_alert_message(alert),
        }

    return ok(await run_in_threadpool(collect))


@router.get("/api/pick-strategy/race")
async def pick_strategy_race() -> dict:
    """只读返回全部 A/B 赛马档位的模拟盘排行榜与叠加净值曲线（零网络请求，秒开）"""
    from app.services.pick_strategy_service import load_race_summary

    return ok(await run_in_threadpool(load_race_summary))


@router.get("/api/pick-strategy/pulse")
async def pick_strategy_pulse() -> dict:
    """总览页轻量快览：大盘 MA20 风控灯（10 分钟内存缓存）+ A/B 赛马领跑档位 + 今日 5/5 信号数"""
    from datetime import datetime, timedelta

    from app.services.pick_strategy_service import load_race_summary
    from app.services.strategy_alert_service import StrategyAlertService

    def collect() -> dict:
        race = load_race_summary()
        board = race.get("leaderboard") or []
        leader = board[0] if board else None

        svc = StrategyAlertService()
        today = datetime.now().date()
        is_trading = svc.calendar.is_trading_day(today)
        prev_day = svc.calendar.previous_trading_day(today - timedelta(days=1)).isoformat()

        rec = svc._get_record(prev_day)
        buy_count = len(svc.strategy.eligible_picks((rec or {}).get("picks") or [])) if rec else 0

        cache_key = f"{prev_day}:{svc.benchmark_code}:{svc.market_filter_ma}"
        now_ts = time.monotonic()
        if (
            _PULSE_REGIME_CACHE["key"] == cache_key
            and (now_ts - _PULSE_REGIME_CACHE["ts"]) < _PULSE_TTL_SECONDS
            and _PULSE_REGIME_CACHE["regime"] is not None
        ):
            regime = _PULSE_REGIME_CACHE["regime"]
        else:
            tmp = {"buy": [], "notes": [], "market_regime": None}
            svc._attach_market_regime(prev_day, tmp)
            regime = tmp.get("market_regime")
            if regime and regime.get("regime") != "unknown":
                _PULSE_REGIME_CACHE.update({"key": cache_key, "ts": now_ts, "regime": regime})

        return {
            "date": today.isoformat(),
            "is_trading_day": is_trading,
            "buy_signal_date": prev_day,
            "buy_count": buy_count,
            "market_regime": regime,
            "race_leader": leader,
            "race_count": len(board),
        }

    return ok(await run_in_threadpool(collect))


@router.post("/api/pick-strategy/backtest")
async def pick_strategy_backtest(req: PickStrategyBacktestRequest) -> dict:
    """基于 daily_picks 历史数据重放组合回测（支持持仓天数/止盈止损/大盘均线过滤）"""
    from app.services.pick_strategy_service import PickStrategyService

    def collect() -> dict:
        svc = PickStrategyService(config={
            "slot": req.slot,
            "require_full_match": req.require_full_match,
            "max_gap_pct": req.max_gap_pct,
            "initial_cash": req.initial_cash,
            "hold_days": req.hold_days,
            "stop_loss_pct": req.stop_loss_pct,
            "take_profit_pct": req.take_profit_pct,
            "market_filter_ma": req.market_filter_ma,
            "bear_position_scale": req.bear_position_scale,
        })
        return svc.backtest()

    return ok(await run_in_threadpool(collect))


@router.post("/api/pick-strategy/compare")
async def pick_strategy_compare(req: PickStrategyCompareRequest) -> dict:
    """一键对比多组策略参数并输出叠加净值曲线数据"""
    from app.services.pick_strategy_service import PickStrategyService

    def collect() -> dict:
        svc = PickStrategyService(config={
            "slot": req.slot,
            "initial_cash": req.initial_cash,
        })
        return svc.compare_profiles(profiles=req.profiles)

    return ok(await run_in_threadpool(collect))


@router.get("/api/pick-strategy/reconcile")
async def pick_strategy_reconcile(
    profile: str = Query("default", max_length=32),
    window_days: int = Query(1, ge=0, le=5),
) -> dict:
    """实盘 vs 模拟盘执行偏差复盘（捕获率 + 买入/卖出滑点）"""
    from app.services.pick_strategy_service import PickStrategyService

    def collect() -> dict:
        svc = PickStrategyService(config={"profile": profile})
        return svc.reconcile_real_trades(window_days=window_days)

    return ok(await run_in_threadpool(collect))


@router.get("/api/pick-strategy/risk-check")
async def pick_strategy_risk_check(
    codes: str = Query("", description="逗号分隔代码；留空时自动取今日 9:00 买入候选"),
    use_llm: bool = Query(False),
) -> dict:
    """候选股一键排雷（规则基线零 LLM 可用，可选开启 LLM 复核）"""
    from app.services.risk_screen_service import RiskScreenService
    from app.services.strategy_alert_service import StrategyAlertService

    def collect() -> dict:
        code_list = [c.strip() for c in (codes or "").replace("，", ",").split(",") if c.strip()]
        names: dict[str, str] = {}
        if not code_list:
            alert = StrategyAlertService().build()
            for item in alert.get("buy") or []:
                c = item.get("code", "")
                if c:
                    code_list.append(c)
                    names[c] = item.get("name", "")
        if not code_list:
            return {
                "checked_at": "",
                "total": 0,
                "high_count": 0,
                "medium_count": 0,
                "low_count": 0,
                "use_llm": use_llm,
                "items": [],
                "note": "未指定代码，且今日 9:00 无买入候选",
            }
        if len(code_list) > 20:
            raise HTTPException(status_code=400, detail="单次排雷最多支持 20 只股票")
        return RiskScreenService().screen_many(code_list, names=names, use_llm=use_llm)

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
            "hold_days": req.hold_days,
            "stop_loss_pct": req.stop_loss_pct,
            "take_profit_pct": req.take_profit_pct,
            "market_filter_ma": req.market_filter_ma,
            "bear_position_scale": req.bear_position_scale,
            "profile": req.profile,
        })
        return svc.track(reset=req.reset, dry_run=False, since=req.since)

    return await run_write(req, "pick-strategy-track", execute)


@router.post("/api/write/pick-strategy/drafts")
async def pick_strategy_drafts(req: PickStrategyDraftsWrite) -> dict:
    """把今日 9:00 策略清单生成人工核对挂单草稿（强制 dry_run=True，confirm + 幂等）"""
    from app.services.strategy_alert_service import StrategyAlertService

    def execute() -> dict:
        cfg = {}
        if req.capital is not None:
            cfg["initial_cash"] = req.capital
        if req.max_gap_pct is not None:
            cfg["max_gap_pct"] = req.max_gap_pct
        svc = StrategyAlertService(config=cfg)
        alert = svc.build()
        return svc.create_drafts_from_alert(alert, include_sell=req.include_sell)

    return await run_write(req, "pick-strategy-drafts", execute)


@router.post("/api/write/pick-strategy/race-settle")
async def pick_strategy_race_settle(req: PickStrategyRaceSettleWrite) -> dict:
    """一键并行结算全部 A/B 赛马档位（confirm + 幂等）"""
    from app.services.pick_strategy_service import track_race_profiles

    def execute() -> dict:
        return track_race_profiles(dry_run=False, reset=req.reset, since=req.since)

    return await run_write(req, "pick-strategy-race-settle", execute)
