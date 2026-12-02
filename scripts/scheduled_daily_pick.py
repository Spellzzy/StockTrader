#!/usr/bin/env python
"""每日全 A 摘选 Top5 + 上一期次日表现复盘

一次运行做两件事（顺序固定）：
    1. 复盘已到次日、仍未回填的历史摘选 → 汇总平均开盘/收盘涨跌与胜率
    2. 跑今日全 A 摘选（剔除科创板/创业板）→ 记录 Top5

使用方式:
    python scripts/scheduled_daily_pick.py                  # 交易日才跑，生成 + 推送
    python scripts/scheduled_daily_pick.py --no-push       # 仅生成并落盘
    python scripts/scheduled_daily_pick.py --dry-run       # 只打印正文，不落盘不推送不写业务记录
    python scripts/scheduled_daily_pick.py --review-only   # 只复盘，不跑今日摘选
    python scripts/scheduled_daily_pick.py --history       # 查看历史记录与复盘
    python scripts/scheduled_daily_pick.py --force         # 非交易日也跑，并强制重算

Windows 计划任务（收盘后跑一次，必须用绝对路径）:
    schtasks /create /tn "StockAI_DailyPick" /tr "\"C:\\...\\python.exe\" \"C:\\...\\scripts\\scheduled_daily_pick.py\"" /sc daily /st 15:30 /f

Linux crontab:
    30 15 * * 1-5 cd /path/to/stock-trader-ai && python scripts/scheduled_daily_pick.py >> logs/daily_pick.log 2>&1
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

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

DEFAULT_REPORT_DIR = os.path.join(project_root, "data", "reports")


def setup_logging():
    from app.logging_setup import setup_logging as _setup

    _setup(
        level="INFO",
        log_dir=os.path.join(project_root, "logs"),
        log_file=f"daily_pick_{datetime.now().strftime('%Y%m%d')}.log",
    )
    return logging.getLogger("scheduled_daily_pick")


def is_trading_day() -> bool:
    from app.domain.calendar import get_calendar

    return get_calendar().is_trading_day()


def build_message(reviews: list[dict], pick: dict) -> str:
    from app.services.daily_pick_service import build_pick_report, build_review_report

    parts = []
    if reviews:
        parts.append(build_review_report(reviews[0]))
        if len(reviews) > 1:
            parts.append(f"> 另补完 {len(reviews) - 1} 期历史复盘，详见 Web 回看。")
    if pick:
        parts.append(build_pick_report(pick))
    if not parts:
        return "今日无摘选/复盘结果。"
    parts.append("*技术面统计口径，不构成投资建议。*")
    return "\n\n".join(parts)


def persist(reviews: list[dict], pick: dict, message: str, output_dir: str = "") -> dict:
    """落盘 md 正文 + json 结构化快照（UTF-8 无 BOM）

    「只复盘」与「含今日摘选」用不同文件名，避免补算复盘时覆盖当天的摘选报告。
    """
    if not reviews and not pick:
        return {}
    out = Path(output_dir) if output_dir else Path(DEFAULT_REPORT_DIR)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    suffix = "" if pick else "_review"
    md_path = out / f"daily_pick_{stamp}{suffix}.md"
    json_path = out / f"daily_pick_{stamp}{suffix}.json"
    md_path.write_text(message, encoding="utf-8")
    json_path.write_text(
        json.dumps(
            {"generated_at": datetime.now().isoformat(timespec="seconds"),
             "reviews": reviews, "pick": pick},
            ensure_ascii=False, indent=2, default=str,
        ),
        encoding="utf-8",
    )
    return {"markdown": str(md_path), "json": str(json_path)}


def push(message: str) -> list:
    from app.services.notification import NotificationLevel, NotificationManager

    notifier = NotificationManager()
    if not notifier.is_enabled:
        return []
    return notifier.notify(
        title=f"🔎 每日摘选 {datetime.now().strftime('%m-%d')} · Top5 + 昨日复盘",
        content=message,
        level=NotificationLevel.INFO,
        raw_content=True,
    )


def print_history(limit: int) -> None:
    from app.services.daily_pick_service import DailyPickService

    rows = DailyPickService().list_records(limit=limit)
    if not rows:
        print("暂无每日摘选记录")
        return
    print(f"{'ID':>4} {'摘选日':<12} {'状态':<10} {'Top':>4} "
          f"{'平均开盘':>9} {'平均收盘':>9} {'上涨':>6} {'胜率':>7}")
    for r in rows:
        def shown(value, pattern):
            return pattern % value if value is not None else "-"
        print(f"{r['id']:>4} {r['pick_date']:<12} {r['status']:<10} "
              f"{len(r['picks']):>4} "
              f"{shown(r['avg_open_pct'], '%+9.2f'):>9} "
              f"{shown(r['avg_close_pct'], '%+9.2f'):>9} "
              f"{r['up_count'] if r['up_count'] is not None else '-':>6} "
              f"{shown(r['win_rate'], '%6.1f%%'):>7}")


def main():
    parser = argparse.ArgumentParser(description="每日全 A 摘选 Top5 + 次日表现复盘")
    parser.add_argument("--no-push", action="store_true", help="不推送（仅生成并落盘）")
    parser.add_argument("--dry-run", action="store_true", help="只打印正文，不落盘/推送/写业务记录")
    parser.add_argument("--force", action="store_true", help="非交易日也执行；并强制重算")
    parser.add_argument("--review-only", action="store_true", help="只复盘历史，不跑今日摘选")
    parser.add_argument("--pick-only", action="store_true", help="只跑今日摘选，不复盘")
    parser.add_argument("--history", action="store_true", help="只查看历史记录")
    parser.add_argument("--history-limit", type=int, default=20, help="历史记录条数")
    parser.add_argument("--report-dir", default="", help="报告输出目录")
    args = parser.parse_args()

    logger = setup_logging()

    if args.history:
        print_history(args.history_limit)
        return

    if not args.force and not is_trading_day():
        logger.info("今天不是交易日，跳过。使用 --force 强制执行")
        return

    from app.db.database import init_db
    from app.services.daily_pick_service import DailyPickService

    # dry-run 也需要表存在（只读预览），init_db 只是幂等建表，不写业务数据
    init_db()

    svc = DailyPickService()
    reviews = [] if args.pick_only else svc.review_pending(
        force=args.force, dry_run=args.dry_run
    )
    for r in reviews:
        summary = (r.get("review") or {}).get("summary") or {}
        logger.info(
            f"复盘 {r['pick_date']} → {r['review_date']}: "
            f"平均收盘 {summary.get('avg_close_pct', 0):+.2f}%，"
            f"上涨 {summary.get('up_count', 0)}/{summary.get('valid_count', 0)}"
        )

    pick = {}
    if not args.review_only:
        if args.dry_run:
            # dry-run 不重跑几十分钟的全市场扫描，只读最近一次记录预览格式
            pick = svc.latest() or {}
            logger.info("dry-run：复用最近一次摘选记录预览正文，未重跑扫描")
        else:
            result = svc.pick(force=args.force)
            pick = result
            logger.info(
                f"今日摘选 {result['pick_date']}: {result['universe_count']} → "
                f"{result['candidate_count']} 候选 → {result['hit_count']} 命中，"
                f"记录 Top {len(result['picks'])}"
                + ("（复用今日已有记录）" if result.get("cached") else "")
            )

    if not reviews and not pick:
        logger.info("本次无复盘也无摘选结果，跳过落盘与推送")
        print("今日无摘选/复盘结果。")
        return

    message = build_message(reviews, pick)
    print(message)

    if args.dry_run:
        logger.info("dry-run：未落盘、未推送、未写业务记录")
        return

    paths = persist(reviews, pick, message, output_dir=args.report_dir)
    logger.info(f"报告已落盘: {paths['markdown']} / {paths['json']}")

    if not args.no_push:
        try:
            for ch_name, success, err in push(message):
                logger.info(f"✅ {ch_name} 推送成功" if success else f"❌ {ch_name} 推送失败: {err}")
        except Exception as e:
            logger.warning(f"推送失败（不影响报告）: {e}")


if __name__ == "__main__":
    main()
