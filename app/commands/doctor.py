"""环境自检 — stock-ai doctor

一条命令回答两个问题：现在能不能跑、接下来该做什么。
"""

import json

import typer
from rich.markup import escape

from app.commands import console, Panel


def register_doctor_commands(app: typer.Typer):
    @app.command("doctor", help="环境自检：配置 / 数据源 / 数据库 / 迁移，并给出下一步建议")
    def doctor(
        as_json: bool = typer.Option(False, "--json", help="输出 JSON（供脚本使用）"),
    ):
        from app.services.doctor_service import run_checks

        result = run_checks()

        if as_json:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            console.print("[bold]🩺 环境自检[/bold]")
            for c in result["checks"]:
                console.print(
                    f"{c['icon']} [bold]{escape(c['name'])}[/bold]  {escape(c['message'])}"
                )
                if c["fix"]:
                    console.print(f"   [dim]↳ {escape(c['fix'])}[/dim]")

            state = result["data"]
            console.print(
                f"\n[dim]数据现状：自选 {state['watchlist']} · 交易 {state['trades']} · "
                f"预警 {state['alerts']} · 报告 {state['reports']} · ML 模型 {state['models']}[/dim]"
            )

            steps = result["steps"]
            if steps:
                lines = []
                for i, s in enumerate(steps, 1):
                    lines.append(f"  [bold]{i}. {escape(s['title'])}[/bold] — {escape(s['why'])}")
                    if s["cmd"]:
                        lines.append(f"     [cyan]{escape(s['cmd'])}[/cyan]")
                console.print(Panel(
                    "\n".join(lines),
                    title="👉 下一步建议（按这个顺序做就行）",
                    border_style="cyan",
                ))
            else:
                console.print(Panel(
                    "配置与数据都已就绪。日常入口：双击 start.command 打开 Web 界面，\n"
                    "或运行 [cyan]stock-ai commands[/cyan] 查命令索引。",
                    title="✅ 基础流程已跑通", border_style="green",
                ))

            verdict = "[green]环境可用[/green]" if result["ready"] else "[red]存在阻断问题[/red]"
            console.print(f"{verdict} · 详细检查项见上表；Web 总览也会显示同样的「下一步建议」。")

        if not result["ready"]:
            raise typer.Exit(code=1)
