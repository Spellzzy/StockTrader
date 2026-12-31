#!/usr/bin/env python
"""每日摘选策略：5/5 全命中组合回测 / 模拟盘跟踪（A 股 T+1）

策略口径：
    信号：收盘版（pm 15:30）摘选里 matched_count == total_rules 的股票（默认 5/5）
    买入：信号日下一个交易日（T+1）开盘，等权分配；高开 > max_gap_pct 放弃
    卖出：T+2 开盘全部卖出（A 股 T+1 制度：T+1 买入最早 T+2 才能卖）
    费用：共用 FeeModel（佣金最低 5 元 + 卖出印花税），按 100 股整手撮合

使用方式:
    python scripts/pick_strategy.py backtest              # 用 daily_picks 历史数据重放回测
    python scripts/pick_strategy.py backtest --all-matches  # 不限 5/5（对比用）
    python scripts/pick_strategy.py track                 # 模拟盘跟踪（幂等，可每日重复运行）
    python scripts/pick_strategy.py track --dry-run       # 只预览，不写状态文件
    python scripts/pick_strategy.py track --reset         # 重置模拟盘重新跟踪
    python scripts/pick_strategy.py track --since 2026-12-04  # 忽略更早的登记（首次初始化用）

模拟盘建议每天 15:40 左右（daily_pick 收盘版跑完并落盘后）执行一次：
    15:30 摘选记录写入 daily_picks；T+2 日收盘后 K 线就绪，track 会自动结算到期信号。
可把本脚本挂到 Windows 计划任务：
    schtasks /create /tn "StockAI_PickStrategy_Track" /tr "\\"C:\\\\...\\\\python.exe\\" \\"C:\\\\...\\\\scripts\\\\pick_strategy.py\\" track" /sc daily /st 15:40 /f
"""

import argparse
import json
import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
os.chdir(project_root)

if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def build_service(args):
    from app.services.pick_strategy_service import PickStrategyService

    config = {
        "slot": args.slot,
        "require_full_match": not args.all_matches,
        "max_gap_pct": None if args.no_gap_filter else args.max_gap,
        "initial_cash": args.initial_cash,
    }
    return PickStrategyService(config=config, state_path=getattr(args, "state", "") or None)


def main():
    parser = argparse.ArgumentParser(description="每日摘选 5/5 全命中策略回测 / 模拟盘跟踪")
    sub = parser.add_subparsers(dest="mode", required=True)

    def common(p):
        p.add_argument("--slot", choices=["am", "pm"], default="pm",
                       help="摘选时段（默认 pm 收盘版）")
        p.add_argument("--all-matches", action="store_true",
                       help="取消 5/5 全命中限制（默认只做全命中）")
        p.add_argument("--max-gap", type=float, default=3.0,
                       help="T+1 开盘相对信号日收盘的高开上限 %%（默认 3.0）")
        p.add_argument("--no-gap-filter", action="store_true", help="关闭高开过滤")
        p.add_argument("--initial-cash", type=float, default=100000.0,
                       help="初始资金（默认 100000）")
        p.add_argument("--json", action="store_true", help="输出 JSON 而不是 Markdown")

    p_bt = sub.add_parser("backtest", help="历史组合回测")
    common(p_bt)

    p_tr = sub.add_parser("track", help="模拟盘跟踪（幂等）")
    common(p_tr)
    p_tr.add_argument("--state", default="", help="状态文件路径（默认 data/pick_strategy_account.json）")
    p_tr.add_argument("--reset", action="store_true", help="重置模拟盘状态")
    p_tr.add_argument("--dry-run", action="store_true", help="只预览，不写状态文件")
    p_tr.add_argument("--since", default="", help="只登记该日期及之后的摘选记录")

    p_race = sub.add_parser("race", help="多档策略 A/B 赛马排行与一键日结")
    p_race.add_argument("--settle", action="store_true", help="执行全部赛马档位的登记与到期结算")
    p_race.add_argument("--reset", action="store_true", help="重置全部赛马档位重新跟踪")
    p_race.add_argument("--dry-run", action="store_true", help="预览结算结果，不写文件")
    p_race.add_argument("--since", default="", help="只登记该日期及之后的摘选记录")
    p_race.add_argument("--json", action="store_true", help="输出 JSON")

    args = parser.parse_args()
    if args.mode == "race":
        from app.services.pick_strategy_service import (
            format_race_report,
            load_race_summary,
            track_race_profiles,
        )

        race = (
            track_race_profiles(dry_run=args.dry_run, reset=args.reset, since=args.since)
            if (args.settle or args.reset or args.dry_run)
            else load_race_summary()
        )
        print(json.dumps(race, ensure_ascii=False, indent=2, default=str)
              if args.json else format_race_report(race))
        return

    svc = build_service(args)

    if args.mode == "backtest":
        from app.services.pick_strategy_service import format_backtest_report

        result = svc.backtest()
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str)
              if args.json else format_backtest_report(result))
        return

    from app.services.pick_strategy_service import format_track_report

    result = svc.track(reset=args.reset, dry_run=args.dry_run, since=args.since)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str)
          if args.json else format_track_report(result))


if __name__ == "__main__":
    main()
