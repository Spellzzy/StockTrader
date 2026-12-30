"""存储巡检与垃圾清理命令 — stock-ai gc

默认以安全预览模式运行（不删任何文件），显式加 --apply 才执行删除。
"""

from __future__ import annotations

import json

import typer
from rich.markup import escape

from app.commands import Panel, Table, box, console


def _fmt_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def register_gc_commands(app: typer.Typer):
    @app.command("gc", help="巡检并清理孤儿/旧版模型、过期K线缓存、历史日志与旧幂等记录（默认仅预览）")
    def gc(
        apply: bool = typer.Option(False, "--apply", help="实际执行删除（默认只预览不删文件）"),
        expired_models: bool = typer.Option(False, "--expired-models", help="同时删除在用但已超期的模型"),
        cache_days: int = typer.Option(14, "--cache-days", help="清理超过 N 天的 K 线缓存（0=不清理）"),
        log_days: int = typer.Option(30, "--log-days", help="清理超过 N 天的按日日志（0=不清理）"),
        web_writes_days: int = typer.Option(30, "--web-writes-days", help="清理超过 N 天的已完成写审计（0=不清理）"),
        report_days: int = typer.Option(0, "--report-days", help="清理超过 N 天的历史报告（默认 0 不删）"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.services.maintenance_service import MaintenanceService

        res = MaintenanceService().run(
            apply=apply,
            include_expired_models=expired_models,
            cache_days=cache_days,
            log_days=log_days,
            web_writes_days=web_writes_days,
            report_days=report_days,
        )

        if as_json:
            typer.echo(json.dumps(res, ensure_ascii=False, indent=2))
            return

        mode = "[green]已执行清理[/green]" if not res["dry_run"] else "[yellow]预览模式（未删任何文件）[/yellow]"
        table = Table(title=f"🧹 本地存储巡检 · {mode}", box=box.ROUNDED, header_style="bold cyan")
        table.add_column("类别", style="cyan")
        table.add_column("条目数", justify="right")
        table.add_column("空间", justify="right")
        table.add_column("说明", style="dim")

        cats = res["categories"]
        m = cats["models"]
        table.add_row(
            "模型文件",
            str(m["count"]),
            _fmt_size(m["bytes"]),
            f"孤儿 {m['orphan_count']} · 旧版 {m['superseded_count']} · 超期 {m['expired_deleted_count']}",
        )
        table.add_row("K线缓存", str(cats["cache"]["count"]), _fmt_size(cats["cache"]["bytes"]), f">{cache_days} 天")
        table.add_row("按日日志", str(cats["logs"]["count"]), _fmt_size(cats["logs"]["bytes"]), f">{log_days} 天（保留 stock-ai.log）")
        table.add_row(
            "历史报告",
            str(cats["reports"]["count"]),
            _fmt_size(cats["reports"]["bytes"]),
            f">{report_days} 天" if report_days > 0 else "默认保留（--report-days 开启）",
        )
        table.add_row("写审计记录", str(res["web_writes_rows"]), "-", f"web_writes 已完成 >{web_writes_days} 天")
        console.print(table)

        hints = []
        if res["missing_watched_models"]:
            codes = " ".join(res["missing_watched_models"][:8])
            more = f" 等 {len(res['missing_watched_models'])} 只" if len(res["missing_watched_models"]) > 8 else ""
            hints.append(f"• 自选缺模型：{escape(codes)}{more} → 可执行 [cyan]stock-ai train-ai <代码>[/cyan]")
        if res["expired_active_models"]:
            hints.append(
                f"• 在用模型有 {len(res['expired_active_models'])} 只已超期（保留未删，建议定期重训，或加 --expired-models 清理）"
            )
        if res["dry_run"] and (res["total_files"] > 0 or res["web_writes_rows"] > 0):
            hints.append(
                f"• 预计释放 [bold]{_fmt_size(res['total_bytes'])}[/bold]（{res['total_files']} 个文件 + "
                f"{res['web_writes_rows']} 条审计），确认清理请运行：[cyan]stock-ai gc --apply[/cyan]"
            )
        elif not res["dry_run"]:
            hints.append(
                f"• 本次共删除 [bold]{res['deleted_files']}[/bold] 个文件（释放 {_fmt_size(res['deleted_bytes'])}）"
                f"与 {res['web_writes_rows']} 条旧审计记录"
            )

        if hints:
            console.print(Panel("\n".join(hints), title="巡检建议", border_style="cyan"))

    @app.command("model-sync", help="巡检并增量补训自选/持仓缺失与超期的 ML 模型（默认仅预览）")
    def model_sync(
        apply: bool = typer.Option(False, "--apply", help="实际执行训练（默认只预览队列）"),
        missing_only: bool = typer.Option(False, "--missing-only", help="只补缺失模型，不重训超期模型"),
        max_count: int = typer.Option(0, "--max-count", help="单次最多训练只数（0=不限）"),
        no_gc: bool = typer.Option(False, "--no-gc", help="训练完成后不自动清理旧版模型"),
        as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    ):
        from app.db.database import init_db
        from app.services.model_sync_service import ModelSyncService

        init_db()
        res = ModelSyncService().sync(
            apply=apply,
            include_expired=not missing_only,
            max_count=max_count,
            run_gc=not no_gc,
        )

        if as_json:
            typer.echo(json.dumps(res, ensure_ascii=False, indent=2))
            return

        mode = "[green]已执行补训[/green]" if not res["dry_run"] else "[yellow]预览模式[/yellow]"
        lines = [
            f"活跃非指数标的：[bold]{res['active_count']}[/bold] 只"
            f"（缺失 {len(res['missing'])} · 超期 {len(res['expired'])} · 有效 {len(res['up_to_date'])}）",
            f"本次待处理队列（{len(res['queue'])} 只）：{escape(' '.join(res['queue'][:12]) or '无')}",
        ]
        if not res["dry_run"]:
            lines.append(
                f"结果：成功 [green]{len(res['trained'])}[/green] 只 · 失败 [red]{len(res['failed'])}[/red] 只"
            )
            if res.get("gc"):
                gc_info = res["gc"]
                lines.append(
                    f"自动清理：{gc_info['deleted_files']} 个旧文件（{_fmt_size(gc_info['deleted_bytes'])}）"
                )
        elif res["queue"]:
            lines.append("确认开始补训请运行：[cyan]stock-ai model-sync --apply[/cyan]")
        console.print(Panel("\n".join(lines), title=f"🧠 AI 模型巡检 · {mode}", border_style="cyan"))
