"""5/5 全命中 T+1/T+2 策略与排雷命令

stock-ai pick-bt / pick-track / pick-alert / pick-reconcile / risk-check
"""

from __future__ import annotations

import json
from typing import Optional

import typer

from app.commands import Table, box, console


def register_pick_strategy_commands(app: typer.Typer):
    """注册 5/5 摘选策略与候选排雷相关顶层命令"""

    @app.command("pick-bt", help="5/5 全命中策略组合回测（支持多日持仓/止盈止损/大盘过滤/多方案对比）")
    def pick_bt(
        slot: str = typer.Option("pm", "--slot", help="摘选时段：pm(收盘) / am(午盘)"),
        all_matches: bool = typer.Option(False, "--all-matches", help="取消 5/5 全命中限制（对比用）"),
        max_gap: float = typer.Option(3.0, "--max-gap", help="T+1 开盘高开上限 (%)"),
        no_gap_filter: bool = typer.Option(False, "--no-gap-filter", help="关闭高开过滤"),
        hold_days: int = typer.Option(1, "--hold-days", help="持仓交易日数：1=T+2卖，2=T+3卖"),
        stop_loss: Optional[float] = typer.Option(None, "--stop-loss", help="止损比例 (%)，自 T+2 起生效"),
        take_profit: Optional[float] = typer.Option(None, "--take-profit", help="止盈比例 (%)，自 T+2 起生效"),
        market_ma: Optional[int] = typer.Option(None, "--market-ma", help="大盘 MA 过滤周期（如 20）"),
        bear_scale: float = typer.Option(0.0, "--bear-scale", help="大盘弱市仓位系数 (0~1)"),
        compare: bool = typer.Option(False, "--compare", help="一键对比 4 套默认策略方案"),
        initial_cash: float = typer.Option(100000.0, "--initial-cash", help="初始资金（元）"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.db.database import init_db
        from app.services.pick_strategy_service import PickStrategyService, format_backtest_report

        init_db()
        svc = PickStrategyService(config={
            "slot": slot,
            "require_full_match": not all_matches,
            "max_gap_pct": None if no_gap_filter else max_gap,
            "hold_days": hold_days,
            "stop_loss_pct": stop_loss,
            "take_profit_pct": take_profit,
            "market_filter_ma": market_ma,
            "bear_position_scale": bear_scale,
            "initial_cash": initial_cash,
        })
        if compare:
            comp = svc.compare_profiles()
            if as_json:
                typer.echo(json.dumps(comp, ensure_ascii=False, indent=2, default=str))
                return
            table = Table(title="5/5 策略多方案对比", box=box.ROUNDED, header_style="bold cyan")
            for col in ("方案", "累计收益", "最大回撤", "成交", "胜率", "盈亏比", "弱市跳过"):
                table.add_column(col)
            for p in comp["profiles"]:
                table.add_row(
                    p["name"],
                    f"{p['total_return_pct']:+.2f}%",
                    f"{p['max_drawdown_pct']:.2f}%",
                    str(p["trade_count"]),
                    f"{p['win_rate']:.1f}%",
                    f"{p['profit_loss_ratio']:.2f}",
                    str(p["skipped_market"]),
                )
            console.print(table)
            return

        result = svc.backtest()
        if as_json:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            console.print(format_backtest_report(result))

    @app.command("pick-track", help="5/5 全命中策略模拟盘跟踪结算（幂等，支持多配置档）")
    def pick_track(
        slot: str = typer.Option("pm", "--slot", help="摘选时段：pm / am"),
        all_matches: bool = typer.Option(False, "--all-matches", help="取消 5/5 全命中限制"),
        max_gap: float = typer.Option(3.0, "--max-gap", help="T+1 开盘高开上限 (%)"),
        no_gap_filter: bool = typer.Option(False, "--no-gap-filter", help="关闭高开过滤"),
        hold_days: int = typer.Option(1, "--hold-days", help="持仓交易日数"),
        stop_loss: Optional[float] = typer.Option(None, "--stop-loss", help="止损比例 (%)"),
        take_profit: Optional[float] = typer.Option(None, "--take-profit", help="止盈比例 (%)"),
        market_ma: Optional[int] = typer.Option(None, "--market-ma", help="大盘 MA 过滤周期"),
        profile: str = typer.Option("default", "--profile", help="配置档名（多策略并行隔离）"),
        initial_cash: float = typer.Option(100000.0, "--initial-cash", help="初始资金（元）"),
        dry_run: bool = typer.Option(False, "--dry-run", help="只预览，不写状态文件"),
        reset: bool = typer.Option(False, "--reset", help="重置模拟盘重新跟踪"),
        since: str = typer.Option("", "--since", help="只登记该日期及之后的记录（YYYY-MM-DD）"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.db.database import init_db
        from app.services.pick_strategy_service import PickStrategyService, format_track_report

        init_db()
        svc = PickStrategyService(config={
            "slot": slot,
            "require_full_match": not all_matches,
            "max_gap_pct": None if no_gap_filter else max_gap,
            "hold_days": hold_days,
            "stop_loss_pct": stop_loss,
            "take_profit_pct": take_profit,
            "market_filter_ma": market_ma,
            "profile": profile,
            "initial_cash": initial_cash,
        })
        result = svc.track(reset=reset, dry_run=dry_run, since=since)
        if as_json:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            console.print(format_track_report(result))

    @app.command("pick-alert", help="生成今日 9:00 策略决策清单（大盘MA20灯 + 排雷 + 目标高点/止损）")
    def pick_alert(
        capital: Optional[float] = typer.Option(None, "--capital", help="参考资金（默认用配置）"),
        basic: bool = typer.Option(False, "--basic", help="基础模式：跳过大盘灯/排雷/目标高点增强"),
        drafts: bool = typer.Option(False, "--drafts", help="同时生成 ManualBroker 人工挂单草稿（dry-run）"),
        push: bool = typer.Option(False, "--push", help="生成后同时通过已启用渠道推送"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.db.database import init_db
        from app.services.strategy_alert_service import (
            StrategyAlertService,
            build_alert_message,
            build_alert_title,
        )

        init_db()
        cfg = {}
        if capital is not None:
            cfg["initial_cash"] = capital
        svc = StrategyAlertService(config=cfg)
        alert = svc.build(enrich=not basic)
        msg = build_alert_message(alert)
        draft_res = svc.create_drafts_from_alert(alert) if drafts else None

        if as_json:
            typer.echo(json.dumps(
                {**alert, "title": build_alert_title(alert), "markdown": msg, "drafts": draft_res},
                ensure_ascii=False, indent=2, default=str,
            ))
        else:
            console.print(msg)
            if draft_res:
                console.print(
                    f"\n[cyan]📝 已生成人工挂单草稿（dry_run=True）："
                    f"新建 {draft_res['created']} / 已有 {draft_res['duplicated']}[/cyan]"
                )

        if push:
            from app.services.notification import NotificationLevel, NotificationManager

            notifier = NotificationManager()
            if not notifier.is_enabled:
                console.print("[yellow]推送未启用或没有可用渠道[/yellow]")
                return
            title = build_alert_title(alert)
            for ch_name, success, err in notifier.notify(
                title=title, content=msg, level=NotificationLevel.INFO, raw_content=True
            ) or []:
                if success:
                    console.print(f"[green]✅ {ch_name} 推送成功[/green]")
                else:
                    console.print(f"[red]❌ {ch_name} 推送失败: {err}[/red]")

    @app.command("pick-race", help="5/5 策略多档 A/B 赛马排行与一键日结（default / ma20 / t3_sl5）")
    def pick_race(
        settle: bool = typer.Option(False, "--settle", help="立即执行全部赛马档位的登记与结算"),
        reset: bool = typer.Option(False, "--reset", help="重置全部赛马档位重新跟踪"),
        dry_run: bool = typer.Option(False, "--dry-run", help="只预览结算结果，不写状态文件"),
        since: str = typer.Option("", "--since", help="只登记该日期及之后的记录（YYYY-MM-DD）"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.db.database import init_db
        from app.services.pick_strategy_service import (
            format_race_report,
            load_race_summary,
            track_race_profiles,
        )

        init_db()
        race = (
            track_race_profiles(dry_run=dry_run, reset=reset, since=since)
            if (settle or reset or dry_run)
            else load_race_summary()
        )
        if as_json:
            typer.echo(json.dumps(race, ensure_ascii=False, indent=2, default=str))
        else:
            console.print(format_race_report(race))

    @app.command("pick-reconcile", help="实盘 vs 模拟盘执行偏差复盘（捕获率与滑点）")
    def pick_reconcile(
        profile: str = typer.Option("default", "--profile", help="策略模拟盘档位"),
        window_days: int = typer.Option(1, "--window", help="成交日期匹配容差（天）"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.db.database import init_db
        from app.services.pick_strategy_service import PickStrategyService

        init_db()
        res = PickStrategyService(config={"profile": profile}).reconcile_real_trades(
            window_days=window_days
        )
        if as_json:
            typer.echo(json.dumps(res, ensure_ascii=False, indent=2, default=str))
            return
        console.print(
            f"[bold]实盘 vs 模拟盘复盘（档位 {res['profile']}）[/bold] · "
            f"模拟 {res['sim_count']} 笔 · 实盘买入匹配 {res['matched_buy_count']} 笔"
            f"（捕获率 {res['capture_rate_pct']:.1f}%）"
        )
        if res["rows"]:
            t = Table(box=box.ROUNDED, header_style="bold cyan")
            for col in ("信号日", "代码", "名称", "模拟买", "实盘买", "买滑点", "模拟收益", "实盘收益", "状态"):
                t.add_column(col)
            for r in res["rows"][:25]:
                t.add_row(
                    r["pick_date"],
                    r["code"],
                    r["name"],
                    f"{r['sim_entry']:.2f}",
                    f"{r['real_entry']:.2f}" if r["real_entry"] is not None else "-",
                    f"{r['entry_slippage_pct']:+.2f}%" if r["entry_slippage_pct"] is not None else "-",
                    f"{r['sim_return_pct']:+.2f}%",
                    f"{r['real_return_pct']:+.2f}%" if r["real_return_pct"] is not None else "-",
                    r["status"],
                )
            console.print(t)

    @app.command("risk-check", help="候选股一键排雷（ST/公告负面词/高换手/短期暴涨 + 可选 LLM）")
    def risk_check(
        codes: list[str] = typer.Argument(None, help="股票代码列表；留空时自动扫描今日 9:00 买入候选"),
        use_llm: bool = typer.Option(False, "--llm", help="若已配置 LLM 则附带深度语义复核"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.db.database import init_db
        from app.services.risk_screen_service import RiskScreenService
        from app.services.strategy_alert_service import StrategyAlertService

        init_db()
        target_codes = [c.strip() for item in (codes or []) for c in item.replace("，", ",").split(",") if c.strip()]
        names: dict[str, str] = {}
        if not target_codes:
            alert = StrategyAlertService().build()
            for item in alert.get("buy") or []:
                if item.get("code"):
                    target_codes.append(item["code"])
                    names[item["code"]] = item.get("name", "")
        if not target_codes:
            console.print("[yellow]未指定代码，且今日 9:00 无买入候选。[/yellow]")
            return

        res = RiskScreenService().screen_many(target_codes, names=names, use_llm=use_llm)
        if as_json:
            typer.echo(json.dumps(res, ensure_ascii=False, indent=2, default=str))
            return

        table = Table(
            title=f"候选股排雷（高危 {res['high_count']} / 中危 {res['medium_count']} / 低危 {res['low_count']}）",
            box=box.ROUNDED,
            header_style="bold cyan",
        )
        for col in ("代码", "名称", "风险等级", "风险分", "结论", "风险提示"):
            table.add_column(col)
        for it in res["items"]:
            color = {"high": "red", "medium": "yellow", "low": "green"}.get(it["risk_level"], "white")
            reasons = "；".join(f["message"] for f in it["flags"][:3]) or "无异常命中"
            table.add_row(
                it["code"],
                it["name"],
                f"[{color}]{it['risk_level'].upper()}[/{color}]",
                str(it["risk_score"]),
                it["verdict"],
                reasons,
            )
        console.print(table)
