"""5/5 全命中 T+1/T+2 策略命令 — stock-ai pick-bt / pick-track / pick-alert

与 scripts/pick_strategy.py、scripts/scheduled_strategy_alert.py 共用服务层，
把日常策略回测、模拟盘结算与 9:00 操作清单收口到统一 CLI 入口。
"""

from __future__ import annotations

import json
from typing import Optional

import typer

from app.commands import console


def register_pick_strategy_commands(app: typer.Typer):
    """注册 5/5 摘选策略相关顶层命令"""

    @app.command("pick-bt", help="5/5 全命中策略组合回测（T+1 开盘买 / T+2 开盘卖）")
    def pick_bt(
        slot: str = typer.Option("pm", "--slot", help="摘选时段：pm(收盘) / am(午盘)"),
        all_matches: bool = typer.Option(False, "--all-matches", help="取消 5/5 全命中限制（对比用）"),
        max_gap: float = typer.Option(3.0, "--max-gap", help="T+1 开盘高开上限 (%)"),
        no_gap_filter: bool = typer.Option(False, "--no-gap-filter", help="关闭高开过滤"),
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
            "initial_cash": initial_cash,
        })
        result = svc.backtest()
        if as_json:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            console.print(format_backtest_report(result))

    @app.command("pick-track", help="5/5 全命中策略模拟盘跟踪结算（幂等，可每日重复运行）")
    def pick_track(
        slot: str = typer.Option("pm", "--slot", help="摘选时段：pm / am"),
        all_matches: bool = typer.Option(False, "--all-matches", help="取消 5/5 全命中限制"),
        max_gap: float = typer.Option(3.0, "--max-gap", help="T+1 开盘高开上限 (%)"),
        no_gap_filter: bool = typer.Option(False, "--no-gap-filter", help="关闭高开过滤"),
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
            "initial_cash": initial_cash,
        })
        result = svc.track(reset=reset, dry_run=dry_run, since=since)
        if as_json:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            console.print(format_track_report(result))

    @app.command("pick-alert", help="生成今日 9:00 策略买卖操作清单（可选推送）")
    def pick_alert(
        capital: Optional[float] = typer.Option(None, "--capital", help="参考资金（默认用配置）"),
        push: bool = typer.Option(False, "--push", help="生成后同时通过已启用渠道推送"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from datetime import datetime

        from app.db.database import init_db
        from app.services.strategy_alert_service import StrategyAlertService, build_alert_message

        init_db()
        cfg = {}
        if capital is not None:
            cfg["initial_cash"] = capital
        svc = StrategyAlertService(config=cfg)
        alert = svc.build()
        msg = build_alert_message(alert)

        if as_json:
            typer.echo(json.dumps({**alert, "markdown": msg}, ensure_ascii=False, indent=2, default=str))
        else:
            console.print(msg)

        if push:
            from app.services.notification import NotificationLevel, NotificationManager

            notifier = NotificationManager()
            if not notifier.is_enabled:
                console.print("[yellow]推送未启用或没有可用渠道[/yellow]")
                return
            day = datetime.strptime(alert["date"], "%Y-%m-%d").strftime("%m-%d")
            title = f"📈 策略操作提醒 {day} · 买{len(alert['buy'])}/卖{len(alert['sell'])}"
            for ch_name, success, err in notifier.notify(
                title=title, content=msg, level=NotificationLevel.INFO, raw_content=True
            ) or []:
                if success:
                    console.print(f"[green]✅ {ch_name} 推送成功[/green]")
                else:
                    console.print(f"[red]❌ {ch_name} 推送失败: {err}[/red]")
